#!/usr/bin/env python3
"""Sync a vault folder with vJournal: push what changed here, and write back
what changed there.

    VJOURNAL_TOKEN=vj_... scripts/push_vault.py ~/Notes
    scripts/push_vault.py ~/Notes --dry-run
    scripts/push_vault.py ~/Notes --watch     # keep running; sync within seconds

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

--watch keeps it running (as a systemd service): it syncs when the folder
has changed and then been quiet for a few seconds, when vJournal says
something changed there (a long poll on /api/vault/wait), and every 15
minutes regardless. Errors are logged and retried with a backoff; it never
exits on its own.

Settings: VJOURNAL_URL (default https://vjournal.crowdersoup.com) and
VJOURNAL_TOKEN (from manage.py create_api_token). Standard library only,
so it runs anywhere with Python 3.11+. Exits non-zero if the push fails.
"""

from __future__ import annotations

import argparse
import base64
import enum
import hashlib
import io
import json
import os
import sys
import tarfile
import threading
import time
import urllib.parse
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


class ServerError(Exception):
    """vJournal answered with an error."""


def post(url: str, token: str, body: bytes, content_type: str) -> dict:
    request = urllib.request.Request(
        url, data=body, method="POST", headers={"Authorization": f"Bearer {token}", "Content-Type": content_type}
    )
    return _send(request, timeout=600)


def get(url: str, token: str, *, timeout: float) -> dict:
    return _send(urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=timeout)


def _send(request, *, timeout: float) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise ServerError(f"vJournal said {exc.code}: {detail}") from None


def sync(root: Path, url: str, token: str, *, dry_run=False, verbose=False, max_trash=25, quiet=False) -> dict:
    """One run: push, carry out vJournal's actions, confirm them. Returns
    the push's report. quiet: say nothing unless something happened."""
    manifest = scan(root)
    needed = post(f"{url}/api/vault/plan", token, json.dumps(manifest).encode(), "application/json")["needed"]

    # A dry run reads no file contents, so it needs only the manifest.
    body = archive(root, manifest, [] if dry_run else needed)
    query = "?dry_run=1" if dry_run else ""
    report = post(f"{url}/api/vault/push{query}", token, body, "application/gzip")

    busy = any(report[k] for k in ("created", "updated", "restored", "deleted", "conflicts", "actions", "skipped"))
    say = (lambda *a, **k: None) if quiet and not busy else _log
    sent = 0 if dry_run else len(needed)
    say(f"{len(needed)} of {len(manifest['files'])} files changed, sent {sent} ({len(body) // 1024} KiB)")
    prefix = "would be " if report["dry_run"] else ""
    lists = ["restored", "deleted", "conflicts"] + (["created", "updated"] if verbose or quiet else [])
    for label in lists:
        for path in report[label]:
            say(f"{prefix}{label}: {path}")
    for path, why in report["skipped"]:
        say(f"skipped: {path} ({why})", file=sys.stderr)

    if report["dry_run"]:
        for action in report["actions"]:
            say(f"would {action['op']} here: {action['path']}")
        say("Dry run, nothing written. " + report["summary"])
        return report

    done, problems = apply_actions(root, report["actions"], max_trash=max_trash)
    for action in report["actions"]:
        if verbose or quiet or action["op"] == "trash":
            say(f"{action['op']}: {action['path']}")
    for problem in problems:
        say(f"not applied: {problem}", file=sys.stderr)
    if done:
        post(f"{url}/api/vault/ack", token, json.dumps({"done": done}).encode(), "application/json")
    say(f"{report['summary']}; applied {len(done)} of {len(report['actions'])} here")
    return report


def snapshot(root: Path) -> dict:
    """Every file scan() would send, by its size and modified time: cheap
    enough to take every couple of seconds."""
    seen = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and not (here / d).is_symlink()]
        for name in filenames:
            if name.startswith(".") or name.endswith(".list"):
                continue
            try:
                info = (here / name).lstat()
            except OSError:
                continue
            seen[str((here / name).relative_to(root))] = (info.st_mtime_ns, info.st_size)
    return seen


class Here(enum.Enum):
    """The folder, as --watch sees it between syncs.

        UNSYNCED --sync--> CLEAN --edited--> CHANGING --quiet for quiet_for--> SETTLED
        CHANGING or SETTLED --edited again--> CHANGING (the quiet timer restarts)
        CHANGING or SETTLED --edited back to how the last sync left it--> CLEAN
        any --sync--> CLEAN
    """

    UNSYNCED = "unsynced"
    CLEAN = "clean"
    CHANGING = "changing"
    SETTLED = "settled"


class FolderWatch:
    """Tracks Here from snapshots taken every poll."""

    def __init__(self, root: Path, quiet_for: float):
        self.root, self.quiet_for = root, quiet_for
        self.synced_snap = None  # the folder as of the last sync
        self.seen = None  # the folder as of the last look
        self.changed_at = None  # when it last moved away from synced_snap

    def look(self, now: float) -> Here:
        if self.synced_snap is None:
            return Here.UNSYNCED
        current = snapshot(self.root)
        if current != self.seen:  # moved since the last look: (re)start the quiet timer
            self.changed_at = now if current != self.synced_snap else None
            self.seen = current
        if self.changed_at is None:
            return Here.CLEAN
        return Here.SETTLED if now - self.changed_at >= self.quiet_for else Here.CHANGING

    def synced(self) -> None:
        # Taken after the sync, so its own writes don't look like edits here.
        self.synced_snap = self.seen = snapshot(self.root)
        self.changed_at = None


class Watcher:
    """--watch: sync when the folder settles after a change, when vJournal
    says something changed, and every `every` seconds anyway."""

    def __init__(self, root: Path, url: str, token: str, *, max_trash: int, verbose: bool,
                 poll=2.0, quiet_for=4.0, every=900.0, wait_timeout=55):
        self.root, self.url, self.token = root, url, token
        self.max_trash, self.verbose = max_trash, verbose
        self.poll, self.quiet_for, self.every, self.wait_timeout = poll, quiet_for, every, wait_timeout
        self.cursor = None
        self.remote = threading.Event()  # vJournal said something changed
        self.synced = threading.Event()  # a sync finished: wait again from its cursor
        self.stop = threading.Event()

    def run(self) -> None:
        threading.Thread(target=self._listen, daemon=True).start()
        folder = FolderWatch(self.root, self.quiet_for)
        last_sync = retry_at = 0.0
        failures = 0
        while not self.stop.is_set():
            now = time.monotonic()
            here = folder.look(now)
            if here is Here.UNSYNCED:
                reason = "start"
            elif self.remote.is_set():
                reason = "vJournal"
            elif here is Here.SETTLED:
                reason = "here"
            elif now - last_sync >= self.every:
                reason = "timer"
            else:
                reason = None
            if reason and now >= retry_at:
                asked = self.remote.is_set()
                self.remote.clear()
                try:
                    report = sync(self.root, self.url, self.token, max_trash=self.max_trash,
                                  verbose=self.verbose, quiet=reason != "start")
                except (ServerError, OSError, ValueError, urllib.error.URLError) as exc:
                    failures += 1
                    retry_at = now + min(10 * 2 ** failures, 600)
                    if asked:
                        self.remote.set()  # still owed
                    _log(f"sync failed ({reason}): {exc}; retrying in {int(retry_at - now)}s", file=sys.stderr)
                else:
                    failures, retry_at = 0, 0.0
                    self.cursor = report.get("cursor")
                    folder.synced()
                    last_sync = time.monotonic()
                    self.synced.set()
            self.stop.wait(self.poll)

    def _listen(self) -> None:
        """Long-poll vJournal for changes. After each one, wait for the sync
        it triggers before asking again, from the new cursor."""
        failures = 0
        while not self.stop.is_set():
            if self.cursor is None:
                self.synced.wait(5)
                continue
            query = urllib.parse.urlencode({"cursor": self.cursor, "timeout": self.wait_timeout})
            try:
                answer = get(f"{self.url}/api/vault/wait?{query}", self.token, timeout=self.wait_timeout + 30)
            except (ServerError, OSError, ValueError, urllib.error.URLError) as exc:
                failures += 1
                delay = min(5 * 2 ** failures, 300)
                _log(f"waiting on vJournal failed: {exc}; trying again in {delay}s", file=sys.stderr)
                self.stop.wait(delay)
                continue
            failures = 0
            if answer.get("changed"):
                self.synced.clear()
                self.remote.set()
                self.synced.wait(self.wait_timeout)


def _log(message: str, file=None) -> None:
    print(message, file=file or sys.stdout, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("vault", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Report what would change; change nothing.")
    parser.add_argument("--watch", action="store_true", help="Keep running and sync within seconds of a change.")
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

    if args.watch:
        if args.dry_run:
            sys.exit("--watch and --dry-run don't go together")
        _log(f"watching {root}, syncing with {url}")
        try:
            Watcher(root, url, token, max_trash=args.max_trash, verbose=args.verbose).run()
        except KeyboardInterrupt:
            pass
        return
    try:
        sync(root, url, token, dry_run=args.dry_run, verbose=args.verbose, max_trash=args.max_trash)
    except ServerError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
