"""Keep an Obsidian vault (a folder of Markdown and attachments) and
vJournal's copy of it in step, in both directions.

Repeatable: run it as often as you like against the same folder. Each run
compares three things for every file: what the vault has now, what
vJournal has now, and what the vault had the last time they agreed (the
file's vault_path and vault_sha256, its baseline). Whichever side moved
past the baseline wins; when both did, nothing is lost.

From the vault into vJournal:

- a new path: a new note (.md) or attachment (anything else), revision 1;
- changed bytes: a new revision;
- a path gone from the vault: soft-deleted, like a deleted list. The row,
  revisions, and objects stay, and if the path comes back the file is
  restored with its history.

From vJournal back to the vault, as actions the caller carries out
(scripts/push_vault.py) and then confirms (acknowledge), which moves the
baseline:

- a note edited, created, or moved in vJournal: write it to the vault
  (and, for a move, remove the old path);
- a note deleted in vJournal: move the vault's copy to .trash/.

Every action names what the vault should hold at that path ("expect"). If
the file changed there since the manifest was made, the caller skips the
action and the next run sorts it out.

When both sides changed a file, vJournal's version stays and goes to the
vault, and the vault's version is kept next to it as
"<name> (conflict YYYY-MM-DD).<ext>", in both places. A file deleted on one
side and edited on the other is kept with the edit.

Files are copied byte for byte. Nothing is normalized or rewritten. A
file's updated_at is its modified time in the vault when its contents
were imported, not the time of the import, so "recently changed" means
changed in the vault. An unchanged file's time only ever moves earlier:
touching a file doesn't make it recent, but files imported before this
rule get their vault time back. Setting it is not a revision.

Left alone: .obsidian/, .trash/, and anything else starting with a dot;
symlinks; and names vJournal can't store (see models.validate_name). Lists
are never touched: a vault path that is already a list's path is skipped,
and .list files are skipped (lists live in vJournal).

It never deletes on doubt. Paths it skipped or couldn't read, and
everything under a folder it couldn't list, are never marked deleted. A
folder with no files at all is refused unless allow_empty, so a missing or
unmounted vault doesn't delete everything.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import base64
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import F, Max
from django.utils import timezone

from . import notefmt, notes
from .models import File, Folder, NoteMeta, Revision, validate_name
from .services import LIST_SUFFIX, Conflict, sha256
from .storage import get_store

IMPORT_OP = {"op": "import"}
_LEFT_FOR_PUSH = "changed in vJournal; scripts/push_vault.py writes it to the vault"
_SHA256 = re.compile(r"[0-9a-f]{64}")


class VaultError(Exception):
    """The import can't run (or would be unsafe to)."""


@dataclass
class Report:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, why)
    unchanged: int = 0
    reindexed: int = 0
    links_changed: int = 0
    # Going the other way: vault paths to write, and to move to .trash/.
    sent_back: list[str] = field(default_factory=list)
    trashed: list[str] = field(default_factory=list)
    # The "(conflict ...)" copies made of vault versions.
    conflicts: list[str] = field(default_factory=list)
    # What the caller should do to the vault; see the module docstring.
    actions: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"created {len(self.created)}, updated {len(self.updated)}, restored {len(self.restored)}, "
            f"unchanged {self.unchanged}, reindexed {self.reindexed}, deleted {len(self.deleted)}, "
            f"skipped {len(self.skipped)}, links re-resolved {self.links_changed}; "
            f"to the vault: {len(self.sent_back)} written, {len(self.trashed)} to .trash, "
            f"{len(self.conflicts)} conflict copies"
        )


class _Source:
    """Where a vault's files come from: a folder on disk (_Scan), or a
    manifest pushed over the API with the files the server asked for
    (_Pushed). Either way the same rules apply."""

    files: dict  # vault path -> whatever the source needs to read it
    skipped: list[tuple[str, str]]  # (path, why)
    protected_dirs: list[str]  # folders not walked: nothing under them is deleted
    where: str  # for messages

    def digest(self, path: str) -> str:
        raise NotImplementedError

    def read(self, path: str) -> bytes:
        raise NotImplementedError

    def mtime(self, path: str) -> datetime:
        raise NotImplementedError


@dataclass
class _Scan(_Source):
    files: dict[str, Path] = field(default_factory=dict)  # vault path -> file on disk
    skipped: list[tuple[str, str]] = field(default_factory=list)
    protected_dirs: list[str] = field(default_factory=list)
    where: str = ""

    def digest(self, path: str) -> str:
        return sha256(self.read(path))

    def read(self, path: str) -> bytes:
        return self.files[path].read_bytes()

    def mtime(self, path: str) -> datetime:
        return datetime.fromtimestamp(self.files[path].stat().st_mtime, tz=UTC)


@dataclass
class _Pushed(_Source):
    """A pushed manifest. files maps path -> (sha256, mtime); the bytes of
    the files the server asked for are in upload_dir under the same paths.
    One that wasn't uploaded, or doesn't match its hash, can't be read."""

    files: dict[str, tuple[str, float]]
    upload_dir: Path | None
    skipped: list[tuple[str, str]] = field(default_factory=list)
    protected_dirs: list[str] = field(default_factory=list)
    where: str = "the pushed manifest"

    def digest(self, path: str) -> str:
        return self.files[path][0]

    def read(self, path: str) -> bytes:
        if self.upload_dir is None:
            raise OSError("not uploaded")
        data = (self.upload_dir / path).read_bytes()  # OSError if it wasn't sent
        if sha256(data) != self.files[path][0]:
            raise OSError("upload doesn't match the manifest")
        return data

    def mtime(self, path: str) -> datetime:
        return datetime.fromtimestamp(self.files[path][1], tz=UTC)


@dataclass
class _State:
    """The owner's files as the sync sees them."""

    folders: list
    paths: dict  # folder id -> path
    files: list  # every file of theirs, deleted ones too
    path_of: dict  # file id -> path in vJournal
    live: dict  # path -> File
    deleted: dict  # path -> the newest deleted note or attachment there
    digests: dict  # file id -> sha256 of its current revision ("" if not recorded)
    claims: dict  # vault path -> the File whose baseline it is

    @classmethod
    def load(cls, owner) -> _State:
        folders = list(Folder.objects.filter(owner=owner))
        paths = notes.folder_paths(folders)
        files, path_of, live, deleted, claims = [], {}, {}, {}, {}
        # Oldest deletion first, so the newest deleted file at a path wins.
        for file in File.objects.filter(owner=owner).order_by(F("deleted_at").asc(nulls_first=True), "created_at"):
            path = notes.file_path(file, paths)
            files.append(file)
            path_of[file.id] = path
            if file.deleted_at is None:
                live[path] = file
            elif file.kind in notes.KINDS:
                deleted[path] = file
            # A live file's claim wins over a deleted one's.
            if file.kind in notes.KINDS and file.vault_path is not None:
                claims.setdefault(file.vault_path, file)
        digests = dict(
            Revision.objects.filter(file__owner=owner, number=F("file__revision")).values_list("file_id", "sha256")
        )
        return cls(folders, paths, files, path_of, live, deleted, digests, claims)

    def current(self, file: File) -> str:
        return self.digests.get(file.id) or notes.current_sha256(file) or ""

    def baseline(self, file: File) -> str:
        return file.vault_sha256 or self.current(file)

    def needs(self, path: str, digest: str) -> bool:
        """Whether syncing `path` with these bytes would need the bytes:
        anything vJournal doesn't already hold, at that path or as its
        baseline."""
        known = set()
        if (claimant := self.claims.get(path)) is not None:
            known.add(self.baseline(claimant))
            if claimant.deleted_at is None:
                known.add(self.current(claimant))
        if (existing := self.live.get(path)) is not None:
            if existing.kind not in notes.KINDS:
                return False  # a list's path: skipped
            known.add(self.current(existing))
        return digest not in known


@sync_atomic()
def import_vault(root, owner, *, dry_run: bool = False, allow_empty: bool = False) -> Report:
    """Sync from a folder on disk, one way. Files changed in vJournal are
    left alone (and reported as skipped) for the push, which can write them
    to the vault and confirm it."""
    root = Path(root).expanduser()
    if not root.is_dir():
        raise VaultError(f"{root} isn't a folder")
    scan = _scan(root)
    scan.where = str(root)
    return _Sync(scan, owner, dry_run=dry_run, write_back=False).run(allow_empty=allow_empty)


def plan_push(manifest: dict, owner) -> list[str]:
    """The paths in a pushed manifest whose bytes the server needs."""
    source = _pushed(manifest, None)
    state = _State.load(owner)
    return [path for path in sorted(source.files) if state.needs(path, source.digest(path))]


@sync_atomic()
def import_pushed(manifest: dict, upload_dir: Path | None, owner, *, dry_run: bool = False) -> Report:
    """Sync a pushed manifest. Files it lists but that weren't uploaded
    are fine when vJournal has their bytes; one it needed but didn't get is
    skipped (and so not deleted) until the next push."""
    source = _pushed(manifest, upload_dir)
    return _Sync(source, owner, dry_run=dry_run).run(allow_empty=bool(manifest.get("allow_empty")))


def change_cursor(owner) -> str:
    """Where the owner's notes are: the latest time any of them changed
    (edited, created, moved, deleted), as a sortable string. The vault sync
    keeps the cursor from its last run and waits until this passes it."""
    latest = File.objects.filter(owner=owner, kind__in=notes.KINDS).aggregate(latest=Max("updated_at"))["latest"]
    return f"{latest.timestamp():.6f}" if latest else "0"


def cursor_after(cursor: str, current: str) -> bool:
    try:
        return float(current) > float(cursor or 0)
    except ValueError:
        return True  # a cursor we didn't make: sync, to be safe


@sync_atomic()
def acknowledge(owner, done: list) -> int:
    """Record what the caller did with the actions: [{"file_id", "path",
    "sha256"}] for a write, {"file_id", "path": null} for a move to .trash.
    The vault now holds that, so it's the file's new baseline. Returns how
    many were recorded; anything malformed or not the owner's is ignored."""
    if not isinstance(done, list):
        raise VaultError("done must be a list")
    recorded = 0
    for item in done:
        if not isinstance(item, dict):
            continue
        try:
            file_id = uuid.UUID(str(item.get("file_id")))
        except ValueError:
            continue
        path, digest = item.get("path"), str(item.get("sha256") or "").lower()
        if path is None:
            fields = {"vault_path": None, "vault_sha256": ""}
        elif isinstance(path, str) and not _bad_path(path) and _SHA256.fullmatch(digest):
            fields = {"vault_path": path, "vault_sha256": digest}
        else:
            continue
        recorded += File.objects.filter(owner=owner, pk=file_id, kind__in=notes.KINDS).update(**fields)
    return recorded


class _Sync:
    """One run. Three passes over the files:

    1. Files the vault has seen (they have a baseline): compare all three.
    2. Vault paths no file claims: new in the vault, or a note created in
       vJournal that the vault also has.
    3. Files the vault hasn't seen and nothing in it matched: send them.
    """

    def __init__(self, source: _Source, owner, *, dry_run: bool, write_back: bool = True):
        self.source, self.owner, self.dry_run, self.write_back = source, owner, dry_run, write_back
        self.state = _State.load(owner)
        self.report = Report(skipped=list(source.skipped))
        self.folder_for = _FolderMaker(owner, self.state.folders, self.state.paths)
        self.indexed = {
            file_id: (revision, version)
            for file_id, revision, version in NoteMeta.objects.filter(file__owner=owner).values_list(
                "file_id", "revision", "parser_version"
            )
        }
        # Vault paths decided this run, so no pass handles one twice.
        self.handled: set[str] = set()
        # Paths a conflict copy mustn't take, folded: some vaults live on
        # case-insensitive disks.
        self.taken = {p.lower() for p in [*source.files, *self.state.live]}

    def run(self, *, allow_empty: bool) -> Report:
        state, source = self.state, self.source
        known = [f for f in state.files if f.vault_path is not None and f.deleted_at is None]
        if not source.files and known and not allow_empty:
            raise VaultError(
                f"found no files in {source.where}, which would mark {len(known)} files deleted. "
                "Check the path, or pass --allow-empty if the vault really is empty."
            )

        for path, file in sorted(state.claims.items()):
            self._seen(file, path)
        for path in sorted(source.files):
            if path not in self.handled:
                self._unclaimed(path)
        for file in state.files:
            path = state.path_of[file.id]
            if file.kind in notes.KINDS and file.deleted_at is None and file.vault_path is None:
                if path not in self.handled:
                    self.handled.add(path)
                    self._send(file, path)

        # Trash first: a new note can be headed for a path being cleared.
        self.report.actions.sort(key=lambda a: a["op"] != "trash")
        if not self.dry_run:
            self.report.links_changed = notes.resolve_links(self.owner)
        return self.report

    # --- pass 1 ---------------------------------------------------------------------

    def _seen(self, file: File, vault_path: str) -> None:
        state, source = self.state, self.source
        live = file.deleted_at is None
        path = state.path_of[file.id]
        base = state.baseline(file)
        self.handled.add(vault_path)
        if vault_path not in source.files and self._protected(vault_path):
            self.handled.add(path)
            return
        try:
            vault = source.digest(vault_path) if vault_path in source.files else None
        except OSError as exc:
            self.report.skipped.append((vault_path, f"can't read it: {exc.strerror or exc}"))
            self.handled.add(path)
            return

        vault_changed = vault != base
        mine_changed = not live or state.current(file) != base or path != vault_path

        if not vault_changed and not mine_changed:
            self._unchanged(file, vault_path)
        elif not live:
            if vault is None:  # gone from both
                self._baseline(file, None)
            elif not vault_changed:
                if not self.write_back:
                    self.report.skipped.append((vault_path, _LEFT_FOR_PUSH))
                    return
                self._action({"op": "trash", "file_id": str(file.id), "path": vault_path, "expect": vault})
                self.report.trashed.append(vault_path)
            else:
                # Edited in the vault after vJournal deleted it: the edit
                # wins, as a new or restored file at that path (pass 2).
                self._baseline(file, None)
                self.handled.discard(vault_path)
        elif not mine_changed:
            if vault is None:
                if not self.dry_run:
                    notes.mark_deleted(file)
                self._baseline(file, None)
                self.report.deleted.append(vault_path)
            else:
                self._import(file, vault_path)
        else:
            self.handled.add(path)
            remove = None
            # Moved in vJournal. If the vault changed the old path too, it
            # stays, and comes back as a file of its own once this lands.
            if path != vault_path and vault is not None and vault == base:
                remove = (vault_path, vault)
            self._send(file, path, remove=remove, safe=base if path == vault_path else None)

    # --- pass 2 ---------------------------------------------------------------------

    def _unclaimed(self, path: str) -> None:
        state, source = self.state, self.source
        existing = state.live.get(path)
        self.handled.add(path)
        if existing is not None and existing.kind not in notes.KINDS:
            self.report.skipped.append((path, f"a {existing.kind} in vJournal already has this path"))
            return
        try:
            digest = source.digest(path)
        except OSError as exc:
            self.report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            return

        if existing is not None:
            # In vJournal but new to the vault's baseline: made in vJournal
            # (or imported before baselines). Same bytes means they agree.
            if state.current(existing) == digest:
                self._baseline(existing, path, digest)
                self._unchanged(existing, path)
            else:
                self._send(existing, path)
            return

        if (previous := state.deleted.get(path)) is not None:
            if not self.dry_run:
                if (data := self._read(path)) is None:
                    return
                try:
                    notes.write_file(previous.id, data, author=self.owner, ops=[IMPORT_OP], restore=True)
                except IntegrityError:
                    self.report.skipped.append((path, "couldn't restore it: something else took the path"))
                    return
                self._baseline(previous, path, digest)
                _keep_mtime(previous.id, source.mtime(path))
            self.report.restored.append(path)
            return

        if not self.dry_run:
            if (data := self._read(path)) is None:
                return
            folder_path, _, name = path.rpartition("/")
            created = notes.create_file(
                self.owner, self.folder_for(folder_path), name, data, author=self.owner, ops=[IMPORT_OP]
            )
            self._baseline(created, path, digest)
            _keep_mtime(created.id, source.mtime(path))
        self.report.created.append(path)

    # --- steps ----------------------------------------------------------------------

    def _unchanged(self, file: File, path: str) -> None:
        if not self.dry_run:
            _keep_mtime(file.id, self.source.mtime(path), only_earlier=True)
        if file.kind == File.Kind.NOTE and self.indexed.get(file.id) != (file.revision, notefmt.PARSER_VERSION):
            if not self.dry_run:
                notes.index_note(file, get_store().get(file.storage_key))
            self.report.reindexed += 1
        else:
            self.report.unchanged += 1

    def _import(self, file: File, path: str) -> None:
        """The vault's bytes become a new revision of `file`."""
        if self.dry_run:
            self.report.updated.append(path)
            return
        if (data := self._read(path)) is None:
            return
        try:
            result = notes.write_file(file.id, data, author=self.owner, ops=[IMPORT_OP], base_revision=file.revision)
        except Conflict:
            self.report.skipped.append((path, "edited in vJournal during the push; the next push sorts it out"))
            return
        self._baseline(file, path, sha256(data))
        _keep_mtime(file.id, self.source.mtime(path))
        if result.changed:
            self.report.updated.append(path)
        else:  # an old revision with no recorded hash, same bytes
            self.report.unchanged += 1

    def _send(self, file: File, path: str, *, remove: tuple | None = None, safe: str | None = None) -> None:
        """Write vJournal's `file` to the vault at `path`. If the vault has
        something else there that it may not overwrite (anything but
        `safe`, the bytes the vault last agreed on), that is kept first as a
        conflict copy."""
        current = self.state.current(file)
        there = self.source.digest(path) if path in self.source.files else None
        if there == current and remove is None:
            self._baseline(file, path, current)
            self._unchanged(file, path)
            return
        if not self.write_back:
            self.report.skipped.append((path, _LEFT_FOR_PUSH))
            return
        if there is not None and there not in (current, safe):
            if not self._conflict_copy(path, there):
                return
        action = {"op": "write", "file_id": str(file.id), "path": path, "sha256": current, "expect": there}
        if remove is not None:
            action["remove"], action["remove_expect"] = remove
        if not self.dry_run:
            action["content"] = _b64(get_store().get(file.storage_key))
        self._action(action)
        self.report.sent_back.append(path)

    def _conflict_copy(self, path: str, digest: str) -> bool:
        """Keep the vault's version of `path` as "<name> (conflict <date>)",
        in vJournal and (as an action) in the vault. False if its bytes
        weren't uploaded; the file waits for the next push."""
        folder_path, _, name = path.rpartition("/")
        if self._unsent_copy(folder_path, digest):
            return True  # made by an earlier run whose writes never landed; pass 3 sends it
        stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
        day = timezone.localdate().isoformat()
        for n in range(1, 1000):
            label = f"conflict {day}" + (f" {n}" if n > 1 else "")
            copy_name = f"{stem} ({label}){dot}{ext}"
            copy_path = f"{folder_path}/{copy_name}" if folder_path else copy_name
            if copy_path.lower() not in self.taken:
                break
        if self.dry_run:
            self.taken.add(copy_path.lower())
            self.report.conflicts.append(copy_path)
            return True
        if (data := self._read(path)) is None:
            return False
        self.taken.add(copy_path.lower())
        copy = notes.create_file(
            self.owner,
            self.folder_for(folder_path),
            copy_name,
            data,
            author=self.owner,
            ops=[{"op": "conflict", "of": path}],
        )
        self.report.conflicts.append(copy_path)
        self._action(
            {
                "op": "write",
                "file_id": str(copy.id),
                "path": copy_path,
                "sha256": sha256(data),
                "expect": None,
                "content": _b64(data),
            }
        )
        return True

    def _unsent_copy(self, folder_path: str, digest: str) -> bool:
        state = self.state
        return any(
            f.deleted_at is None
            and f.vault_path is None
            and state.digests.get(f.id) == digest
            and state.path_of[f.id].rpartition("/")[0] == folder_path
            and "(conflict " in f.name
            for f in state.files
        )

    def _action(self, action: dict) -> None:
        self.report.actions.append(action)

    def _baseline(self, file: File, path: str | None, digest: str = "") -> None:
        file.vault_path, file.vault_sha256 = path, (digest if path is not None else "")
        if not self.dry_run:
            File.objects.filter(pk=file.pk).update(vault_path=file.vault_path, vault_sha256=file.vault_sha256)

    def _read(self, path: str) -> bytes | None:
        try:
            return self.source.read(path)
        except OSError as exc:
            self.report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            return None

    def _protected(self, path: str) -> bool:
        """Skipped, unreadable, or under a folder that wasn't walked."""
        if any(path == skipped for skipped, _ in self.source.skipped):
            return True
        return any(not d or path.startswith(d + "/") for d in self.source.protected_dirs)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _keep_mtime(file_id, mtime: datetime, *, only_earlier: bool = False) -> None:
    """updated_at = the file's modified time in the vault. A no-op once set."""
    files = File.objects.filter(pk=file_id)
    files = files.filter(updated_at__gt=mtime) if only_earlier else files.exclude(updated_at=mtime)
    files.update(updated_at=mtime)


def _pushed(manifest: dict, upload_dir: Path | None) -> _Pushed:
    """Check a pushed manifest and apply the folder scan's rules to it.

    {"files": {"Projects/Plan.md": {"sha256": "...", "mtime": 1700000000.0}, ...},
     "skipped": [["path", "why"], ...],      # what the client couldn't read
     "protected_dirs": ["path", ...],         # folders it couldn't list
     "allow_empty": false}
    """
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise VaultError("the manifest needs a files object")
    source = _Pushed(files={}, upload_dir=upload_dir)
    for path, why in manifest.get("skipped") or []:
        source.skipped.append((str(path), str(why)))
    source.protected_dirs = [str(d).strip("/") for d in manifest.get("protected_dirs") or []]
    for path, info in manifest["files"].items():
        try:
            digest, mtime = str(info["sha256"]).lower(), float(info["mtime"])
        except (KeyError, TypeError, ValueError):
            raise VaultError(f"{path!r} in the manifest needs sha256 and mtime") from None
        if not _SHA256.fullmatch(digest):
            raise VaultError(f"{path!r} in the manifest has a bad sha256")
        if why := _bad_path(path):
            source.skipped.append((path, why))
        else:
            source.files[path] = (digest, mtime)
    return source


def _bad_path(path: str) -> str | None:
    """The folder scan's rules, for a path a client sent."""
    parts = path.split("/")
    if not path or path.startswith("/") or any(p in ("", ".", "..") for p in parts):
        return "not a relative path"
    if any(p.startswith(".") for p in parts):
        return "a dotfile or inside a dot folder"
    if path.endswith(LIST_SUFFIX):
        return "a .list file (lists live in vJournal)"
    for part in parts:
        if why := _bad_name(part):
            return why
    return None


def _scan(root: Path) -> _Scan:
    scan = _Scan()

    def relative(path) -> str:
        rel = Path(path).relative_to(root).as_posix()
        return "" if rel == "." else rel

    def unreadable(exc: OSError):
        # "" (the vault itself) protects everything from deletion.
        rel = relative(exc.filename) if exc.filename else ""
        scan.protected_dirs.append(rel)
        scan.skipped.append((rel or ".", f"can't list it: {exc.strerror or exc}"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable, followlinks=False):
        here = Path(dirpath)
        rel_dir = relative(here)

        keep = []
        for name in sorted(dirnames):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name.startswith("."):
                continue  # .obsidian, .trash, .git, ...
            why = "a symlink" if (here / name).is_symlink() else _bad_name(name)
            if why:
                # Not walked, so protect whatever was imported under it.
                scan.skipped.append((rel, why))
                scan.protected_dirs.append(rel)
                continue
            keep.append(name)
        dirnames[:] = keep

        for name in sorted(filenames):
            if name.startswith("."):
                continue
            rel = f"{rel_dir}/{name}" if rel_dir else name
            full = here / name
            if full.is_symlink():
                scan.skipped.append((rel, "a symlink"))
            elif not full.is_file():
                scan.skipped.append((rel, "not a regular file"))
            elif name.endswith(LIST_SUFFIX):
                scan.skipped.append((rel, "a .list file (lists live in vJournal)"))
            elif why := _bad_name(name):
                scan.skipped.append((rel, why))
            else:
                scan.files[rel] = full
    return scan


def _bad_name(name: str) -> str | None:
    try:
        validate_name(name)
    except ValidationError as exc:
        return "name not allowed: " + " ".join(exc.messages)
    if len(name) > File._meta.get_field("name").max_length:
        return "name longer than 255 characters"
    return None


class _FolderMaker:
    """The owner's folder at a vault path, made if it doesn't exist yet."""

    def __init__(self, owner, folders: list[Folder], paths: dict):
        self.owner = owner
        self.by_path = {paths[f.pk]: f for f in folders}

    def __call__(self, path: str) -> Folder | None:
        if not path:
            return None
        if path in self.by_path:
            return self.by_path[path]
        parent_path, _, name = path.rpartition("/")
        parent = self(parent_path)
        folder, _ = Folder.objects.get_or_create(owner=self.owner, parent=parent, name=name)
        self.by_path[path] = folder
        return folder
