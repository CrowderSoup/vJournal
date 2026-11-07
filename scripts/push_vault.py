#!/usr/bin/env python3
"""Sync a vault folder with vJournal: push what changed here, and write back
what changed there.

    VJOURNAL_TOKEN=vj_... scripts/push_vault.py ~/Notes
    scripts/push_vault.py ~/Notes --dry-run

Walks the folder the way manage.py import_notes does (no dot files or
folders, no symlinks, no .list files), sends a manifest of every file's
sha256 and modified time, then uploads only the files vJournal asks for.
Files gone from the folder are soft-deleted in vJournal (restorable);
anything this couldn't read is reported, and never deleted.

vJournal answers with what changed on its side since the last sync: notes
to write here (edited, created, or moved in vJournal, and "(conflict ...)"
copies when both sides changed a file), and notes to move to .trash/
(deleted in vJournal). Each says what the file here should be first. If it
changed since the scan, that one is skipped and the next run sorts it out.
What was done is confirmed back to vJournal.

Settings: VJOURNAL_URL (default https://vjournal.crowdersoup.com) and
VJOURNAL_TOKEN (from manage.py create_api_token). Standard library only,
so it runs anywhere with Python 3.11+. Exits non-zero if the push fails.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://vjournal.crowdersoup.com"


def scan(root: Path) -> dict:
    files, skipped, protected = {}, [], []

    def unreadable(exc: OSError):
        rel = Path(exc.filename).relative_to(root).as_posix() if exc.filename else ""
        protected.append("" if rel == "." else rel)
        skipped.append([rel or ".", f"can't list it: {exc.strerror or exc}"])

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        keep = []
        for name in dirnames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name.startswith("."):
                continue
            if (here / name).is_symlink():
                skipped.append([rel, "a symlink"])
                protected.append(rel)
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            full = here / name
            if name.startswith(".") or name.endswith(".list"):
                continue
            if full.is_symlink() or not full.is_file():
                skipped.append([rel, "not a regular file"])
                continue
            try:
                digest = hashlib.sha256(full.read_bytes()).hexdigest()
                mtime = full.stat().st_mtime
            except OSError as exc:
                skipped.append([rel, f"can't read it: {exc.strerror or exc}"])
                continue
            files[rel] = {"sha256": digest, "mtime": mtime}
    return {"files": files, "skipped": skipped, "protected_dirs": protected}


def archive(root: Path, manifest: dict, needed: list[str]) -> bytes:
    """manifest.json, and the needed files under files/."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for path in needed:
            tar.add(root / path, arcname=f"files/{path}", recursive=False)
    return out.getvalue()


def apply_actions(root: Path, actions: list[dict], *, max_trash: int) -> tuple[list[dict], list[str]]:
    """Carry out vJournal's actions. Returns (done, problems)."""
    done, problems = [], []
    trash = [a for a in actions if a["op"] == "trash"]
    if len(trash) > max_trash:
        problems.append(
            f"vJournal asked to move {len(trash)} files to .trash, more than --max-trash {max_trash}; skipped them all"
        )
        actions = [a for a in actions if a["op"] != "trash"]
    for action in actions:
        try:
            if action["op"] == "write":
                result = _write(root, action)
            elif action["op"] == "trash":
                result = _trash(root, action)
            else:
                result = f"unknown action {action['op']!r}"
        except (OSError, ValueError, KeyError) as exc:
            result = f"failed: {exc}"
        if isinstance(result, dict):
            done.append(result)
        else:
            problems.append(f"{action.get('path')}: {result}")
    return done, problems


def _write(root: Path, action: dict):
    target = _inside(root, action["path"])
    data = base64.b64decode(action["content"])
    if hashlib.sha256(data).hexdigest() != action["sha256"]:
        return "the content doesn't match its sha256"
    old = _inside(root, action["remove"]) if action.get("remove") else None
    if old is not None and _digest(old) not in (action.get("remove_expect"), None):
        return f"{action['remove']} changed here since the scan; skipped"
    now = _digest(target)
    if now != action["sha256"]:
        if now != action["expect"]:
            return "changed here since the scan; skipped"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.vjournal-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
    if old is not None and old.exists():
        old.unlink()
        _prune(root, old.parent)
    return {"file_id": action["file_id"], "path": action["path"], "sha256": action["sha256"]}


def _trash(root: Path, action: dict):
    target = _inside(root, action["path"])
    now = _digest(target)
    if now is not None:
        if now != action["expect"]:
            return "changed here since the scan; not moved to .trash"
        bin_dir = root / ".trash"
        bin_dir.mkdir(exist_ok=True)
        stem, suffix = target.stem, target.suffix
        dest, n = bin_dir / target.name, 1
        while dest.exists():
            n += 1
            dest = bin_dir / f"{stem} {n}{suffix}"
        os.replace(target, dest)
        _prune(root, target.parent)
    return {"file_id": action["file_id"], "path": None}


def _inside(root: Path, rel: str) -> Path:
    parts = rel.split("/")
    if not rel or rel.startswith("/") or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise ValueError(f"refusing path {rel!r}")
    return root.joinpath(*parts)


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _prune(root: Path, folder: Path) -> None:
    """Remove folders a move or trash left empty, up to the vault."""
    while folder != root and folder.is_relative_to(root):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def post(url: str, token: str, body: bytes, content_type: str) -> dict:
    request = urllib.request.Request(
        url, data=body, method="POST", headers={"Authorization": f"Bearer {token}", "Content-Type": content_type}
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        sys.exit(f"vJournal said {exc.code}: {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("vault", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Report what would change; change nothing.")
    parser.add_argument(
        "--max-trash",
        type=int,
        default=25,
        help="Move at most this many files to .trash in one run (default 25); more and none are moved.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="List every created and updated path.")
    args = parser.parse_args()

    url = os.environ.get("VJOURNAL_URL", DEFAULT_URL).rstrip("/")
    token = os.environ.get("VJOURNAL_TOKEN") or sys.exit("set VJOURNAL_TOKEN")
    root = args.vault.expanduser()
    if not root.is_dir():
        sys.exit(f"{root} isn't a folder")

    manifest = scan(root)
    needed = post(f"{url}/api/vault/plan", token, json.dumps(manifest).encode(), "application/json")["needed"]

    # A dry run reads no file contents, so it needs only the manifest.
    body = archive(root, manifest, [] if args.dry_run else needed)
    query = "?dry_run=1" if args.dry_run else ""
    report = post(f"{url}/api/vault/push{query}", token, body, "application/gzip")

    sent = 0 if args.dry_run else len(needed)
    print(f"{len(needed)} of {len(manifest['files'])} files changed, sent {sent} ({len(body) // 1024} KiB)")
    prefix = "would be " if report["dry_run"] else ""
    lists = ["restored", "deleted", "conflicts"] + (["created", "updated"] if args.verbose else [])
    for label in lists:
        for path in report[label]:
            print(f"{prefix}{label}: {path}")
    for path, why in report["skipped"]:
        print(f"skipped: {path} ({why})", file=sys.stderr)

    if report["dry_run"]:
        for action in report["actions"]:
            print(f"would {action['op']} here: {action['path']}")
        print("Dry run, nothing written. " + report["summary"])
        return

    done, problems = apply_actions(root, report["actions"], max_trash=args.max_trash)
    for action in report["actions"]:
        if args.verbose or action["op"] == "trash":
            print(f"{action['op']}: {action['path']}")
    for problem in problems:
        print(f"not applied: {problem}", file=sys.stderr)
    if done:
        post(f"{url}/api/vault/ack", token, json.dumps({"done": done}).encode(), "application/json")
    print(f"{report['summary']}; applied {len(done)} of {len(report['actions'])} here")

if __name__ == "__main__":
    main()
