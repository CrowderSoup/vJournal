"""Import an Obsidian vault (a folder of Markdown and attachments).

Repeatable: run it as often as you like against the same folder. Files are
matched to the owner's files by path from the vault root:

- new path: a new note (.md) or attachment (anything else), revision 1;
- same path, different bytes: a new revision;
- same path, same bytes: nothing is written;
- path gone from the folder: soft-deleted, like a deleted list. The row,
  revisions, and objects stay, and if the path comes back the file is
  restored with its history and gets a new revision only if it changed.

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

import os
import re
from datetime import UTC, datetime
from dataclasses import dataclass, field
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import F

from . import notefmt, notes
from .models import File, Folder, NoteMeta, Revision, validate_name
from .services import LIST_SUFFIX, sha256
from .storage import get_store

IMPORT_OP = {"op": "import"}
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

    def summary(self) -> str:
        return (
            f"created {len(self.created)}, updated {len(self.updated)}, restored {len(self.restored)}, "
            f"unchanged {self.unchanged}, reindexed {self.reindexed}, deleted {len(self.deleted)}, "
            f"skipped {len(self.skipped)}, links re-resolved {self.links_changed}"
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
    """The owner's files as the import sees them."""

    folders: list
    paths: dict
    live: dict  # path -> File
    deleted: dict  # path -> the newest deleted note or attachment there
    digests: dict  # file id -> sha256 of its current revision

    @classmethod
    def load(cls, owner) -> _State:
        folders = list(Folder.objects.filter(owner=owner))
        paths = notes.folder_paths(folders)
        live: dict[str, File] = {}
        deleted: dict[str, File] = {}
        # Oldest deletion first, so the newest deleted file at a path wins.
        for file in File.objects.filter(owner=owner).order_by(F("deleted_at").asc(nulls_first=True), "created_at"):
            path = notes.file_path(file, paths)
            if file.deleted_at is None:
                live[path] = file
            elif file.kind in notes.KINDS:
                deleted[path] = file
        digests = dict(
            Revision.objects.filter(file__owner=owner, number=F("file__revision")).values_list("file_id", "sha256")
        )
        return cls(folders, paths, live, deleted, digests)

    def needs(self, path: str, digest: str) -> bool:
        """Whether importing `path` with these bytes would need the bytes."""
        existing = self.live.get(path)
        if existing is None:
            return True  # new, or restoring a deleted one
        return existing.kind in notes.KINDS and self.digests.get(existing.id) != digest


def import_vault(root, owner, *, dry_run: bool = False, allow_empty: bool = False) -> Report:
    root = Path(root).expanduser()
    if not root.is_dir():
        raise VaultError(f"{root} isn't a folder")
    scan = _scan(root)
    scan.where = str(root)
    return _apply(scan, owner, dry_run=dry_run, allow_empty=allow_empty)


def plan_push(manifest: dict, owner) -> list[str]:
    """The paths in a pushed manifest whose bytes the server needs."""
    source = _pushed(manifest, None)
    state = _State.load(owner)
    return [path for path in sorted(source.files) if state.needs(path, source.digest(path))]


def import_pushed(manifest: dict, upload_dir: Path | None, owner, *, dry_run: bool = False) -> Report:
    """Import a pushed manifest. Files it lists but that weren't uploaded
    are fine when unchanged; a changed one that wasn't uploaded is skipped
    (and so not deleted) until the next push."""
    return _apply(_pushed(manifest, upload_dir), owner, dry_run=dry_run, allow_empty=bool(manifest.get("allow_empty")))


def _apply(source: _Source, owner, *, dry_run: bool, allow_empty: bool) -> Report:
    report = Report(skipped=list(source.skipped))
    state = _State.load(owner)
    live, deleted = state.live, state.deleted

    imported = [p for p, f in live.items() if f.kind in notes.KINDS]
    if not source.files and imported and not allow_empty:
        raise VaultError(
            f"found no files in {source.where}, which would mark {len(imported)} files deleted. "
            "Check the path, or pass --allow-empty if the vault really is empty."
        )

    indexed = {
        file_id: (revision, version)
        for file_id, revision, version in NoteMeta.objects.filter(file__owner=owner).values_list(
            "file_id", "revision", "parser_version"
        )
    }
    folder_for = _FolderMaker(owner, state.folders, state.paths)

    def read(path) -> bytes | None:
        try:
            return source.read(path)
        except OSError as exc:
            report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            return None

    for path in sorted(source.files):
        existing = live.get(path)

        if existing is not None and existing.kind not in notes.KINDS:
            report.skipped.append((path, f"a {existing.kind} in vJournal already has this path"))
            continue

        try:
            digest = source.digest(path)
        except OSError as exc:
            report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            continue

        if existing is not None:
            if not dry_run:
                _keep_mtime(existing.id, source.mtime(path), only_earlier=True)
            if state.digests.get(existing.id) == digest:
                if existing.kind == File.Kind.NOTE and indexed.get(existing.id) != (
                    existing.revision,
                    notefmt.PARSER_VERSION,
                ):
                    if not dry_run:
                        # Same bytes as the store, which a push didn't send.
                        notes.index_note(existing, get_store().get(existing.storage_key))
                    report.reindexed += 1
                else:
                    report.unchanged += 1
                continue
            if dry_run:
                report.updated.append(path)
                continue
            if (data := read(path)) is None:
                continue
            result = notes.write_file(existing.id, data, author=owner, ops=[IMPORT_OP])
            _keep_mtime(existing.id, source.mtime(path))
            if result.changed:
                report.updated.append(path)
            else:  # an old revision with no recorded hash, same bytes
                report.unchanged += 1
            continue

        if (previous := deleted.get(path)) is not None:
            if not dry_run:
                if (data := read(path)) is None:
                    continue
                try:
                    notes.write_file(previous.id, data, author=owner, ops=[IMPORT_OP], restore=True)
                    _keep_mtime(previous.id, source.mtime(path))
                except IntegrityError:
                    report.skipped.append((path, "couldn't restore it: something else took the path"))
                    continue
            report.restored.append(path)
            continue

        if not dry_run:
            if (data := read(path)) is None:
                continue
            folder_path, _, name = path.rpartition("/")
            created = notes.create_file(owner, folder_for(folder_path), name, data, author=owner, ops=[IMPORT_OP])
            _keep_mtime(created.id, source.mtime(path))
        report.created.append(path)

    # Only what is really gone: not skipped, not unreadable, not under a
    # folder that wasn't walked.
    keep = set(source.files) | {path for path, _ in report.skipped}
    for path in sorted(imported):
        if path in keep or any(not d or path.startswith(d + "/") for d in source.protected_dirs):
            continue
        if not dry_run:
            notes.mark_deleted(live[path])
        report.deleted.append(path)

    if not dry_run:
        report.links_changed = notes.resolve_links(owner)
    return report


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
