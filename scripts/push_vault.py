#!/usr/bin/env python3
"""Push a vault folder to vJournal: only what changed, as one import.

    VJOURNAL_TOKEN=vj_... scripts/push_vault.py ~/Notes
    scripts/push_vault.py ~/Notes --dry-run

Walks the folder the way manage.py import_notes does (no dot files or
folders, no symlinks, no .list files), sends a manifest of every file's
sha256 and modified time, then uploads only the files vJournal asks for.
Files gone from the folder are soft-deleted in vJournal (restorable);
anything this couldn't read is reported, and never deleted.

Settings: VJOURNAL_URL (default https://vjournal.crowdersoup.com) and
VJOURNAL_TOKEN (from manage.py create_api_token). Standard library only,
so it runs anywhere with Python 3.11+. Exits non-zero if the push fails.
"""

from __future__ import annotations

import argparse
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
    lists = ["restored", "deleted"] + (["created", "updated"] if args.verbose else [])
    for label in lists:
        for path in report[label]:
            print(f"{prefix}{label}: {path}")
    for path, why in report["skipped"]:
        print(f"skipped: {path} ({why})", file=sys.stderr)
    print(("Dry run, nothing written. " if report["dry_run"] else "") + report["summary"])


if __name__ == "__main__":
    main()
