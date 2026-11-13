"""Import a folder of Markdown notes and attachments (an old Obsidian vault,
say) as one person's files. One way and additive: it only reads the folder,
and it never changes or deletes anything already in vJournal.

For every file in the folder:

- nothing like it in vJournal: a new note (.md) or attachment (anything
  else), revision 1, with the folder's modified time as its updated_at;
- the same bytes already brought in, by name: left alone, so running it
  twice is safe;
- a list already at that path: skipped and reported.

A list comes in as a list: a .list file, or a .md file whose frontmatter
says `type: list` and whose text is a valid list (apps.files.listfmt), which
is how apps.files.exporting writes lists out. Lists go to the top level,
named after the file ("Groceries.md" -> "Groceries.list"); items keep their
ids. A .md that says it's a list but isn't one comes in as a note.

Folders are only for sharing, so what came in inside folders then moves to
the top level, tagged with the folder's path (apps.files.flatten): a note
gets a second revision adding the tag, and revision 1 stays the bytes from
the folder.

Files are copied byte for byte, except where a name has to change. Names
are unique per owner (apps.files.names), so an imported file whose name the
owner already uses gets a number ("Plan 2.md"), and a daily note in the old
layout (Daily/2026/11/10.md) is named by its date (2026-11-10.md).
Links in the imported notes that meant a renamed file are rewritten to its
new name, so they keep working.

A name with characters vJournal doesn't allow (Obsidian allows ? and ")
loses them: "What is the open web?.md" comes in as "What is the open
web.md", and links to it are rewritten.

Left alone: .obsidian/, .trash/, and anything else starting with a dot;
symlinks; and names vJournal can't store even cleaned up (see models.validate_name).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from django.core.exceptions import ValidationError

from . import flatten, listfmt, names, notefmt, notes
from .models import File, Folder, Revision, validate_name
from .normalize import RELINK_OP, clean_name, retarget
from .services import LIST_SUFFIX, sha256
from .storage import get_store, revision_key
from .syncjournal import sync_atomic

IMPORT_OP = {"op": "import"}
# Where daily notes were kept before folders went away.
OLD_DAILY_FOLDER = "Daily"
_DATE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_OLD_DAILY = re.compile(r"^(\d{4})/(\d{2})/(\d{2})\.md$")


class CantImport(Exception):
    """The import can't run."""


@dataclass
class Report:
    created: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, why)
    unchanged: int = 0
    renamed: list[str] = field(default_factory=list)  # "old -> new", to follow the name rules

    def summary(self) -> str:
        return (
            f"created {len(self.created)}, unchanged {self.unchanged}, skipped {len(self.skipped)}, "
            f"renamed {len(self.renamed)}"
        )


@sync_atomic()
def import_folder(root, owner, *, dry_run: bool = False) -> Report:
    root = Path(root).expanduser()
    if not root.is_dir():
        raise CantImport(f"{root} isn't a folder")
    files, skipped = _scan(root)
    report = Report(skipped=skipped)

    folders = list(Folder.objects.filter(owner=owner))
    paths = notes.folder_paths(folders)
    live = {notes.file_path(f, paths): f for f in File.objects.filter(owner=owner, deleted_at__isnull=True)}
    folder_for = _FolderMaker(owner, folders, paths)

    imported: dict[str, File] = {}  # path in the folder -> the file made from it
    mtimes: dict = {}
    daily_root = OLD_DAILY_FOLDER
    # A daily note keeps its date: the dates of daily notes in vJournal or
    # coming in with this import, which no other file takes.
    dates = {names.key(f.name) for f in live.values() if _DATE_NAME.fullmatch(f.name)}
    dates |= {names.key(_target(p)[1]) for p in files if _target(p)[0] == daily_root}
    for path, full in sorted(files.items()):
        try:
            data = full.read_bytes()
        except OSError as exc:
            report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            continue
        if (as_list := _as_list(path, data)) is not None:
            _import_list(owner, path, as_list, full, live, report, imported, mtimes, dry_run=dry_run)
            continue
        folder_path, name = _target(path)
        if folder_path != daily_root and folder_path and names.key(name) in dates:
            name = f"{folder_path.rsplit('/', 1)[-1]} {name}"  # Dreams/2026-11-10 -> "Dreams 2026-11-10"
        if (existing := live.get(path)) is not None and existing.kind not in notes.KINDS:
            report.skipped.append((path, f"a {existing.kind} in vJournal already has this path"))
            continue
        if _already_there(live, name, data, kinds=notes.KINDS):
            report.unchanged += 1
            continue
        if not dry_run:
            # A name the owner already uses gets a number (apps.files.names).
            created = notes.create_file(
                owner, folder_for(folder_path), name, data, author=owner, ops=[IMPORT_OP]
            )
            mtime = datetime.fromtimestamp(full.stat().st_mtime, tz=UTC)
            File.objects.filter(pk=created.pk).update(updated_at=mtime)
            created.refresh_from_db()
            imported[path] = created
            mtimes[created.pk] = mtime
            if (final := f"{folder_path}/{created.name}" if folder_path else created.name) != path:
                report.renamed.append(f"{path} -> {final}")
        report.created.append(path)

    if imported:
        _relink(owner, live, imported)
        notes.resolve_links(owner)
        # Folders are only for sharing: what came in inside folders moves to
        # the top level, tagged with the folder's path (apps.files.flatten).
        flatten.apply(flatten.plan(owner), author=owner)
        for pk, mtime in mtimes.items():
            File.objects.filter(pk=pk).update(updated_at=mtime)
    return report


def _target(path: str) -> tuple[str, str]:
    """(folder path, name) a file in the folder gets: its own, except that a
    daily note in the old layout (Daily/2026/11/10.md) is named by its date
    (Daily/2026-11-10.md), as daily notes are now."""
    root = OLD_DAILY_FOLDER
    if root and (m := _OLD_DAILY.match(path.removeprefix(root + "/"))) and path.startswith(root + "/"):
        return root, f"{m[1]}-{m[2]}-{m[3]}.md"
    folder_path, _, name = path.rpartition("/")
    folder_path = "/".join(_usable_name(part) or part for part in folder_path.split("/")) if folder_path else ""
    return folder_path, _usable_name(name) or name


def _usable_name(name: str) -> str | None:
    """`name`, or a version vJournal can store when other apps allow what
    vJournal doesn't ("What is the open web?.md" -> "What is the open
    web.md"), or None if there's none."""
    if not _bad_name(name):
        return name
    cleaned = clean_name("".join(c for c in name if ord(c) >= 32))
    return cleaned if not _bad_name(cleaned) else None


def _as_list(path: str, data: bytes) -> bytes | None:
    """The bytes to store if this file is a list, else None. A list
    written by vJournal is stored as it is; one written by hand is stored
    as vJournal writes it, with ids for items that had none."""
    lower = path.lower()
    if not lower.endswith((LIST_SUFFIX, notes.NOTE_SUFFIX)):
        return None
    try:
        text = data.decode("utf-8")
        doc = listfmt.parse(text)
    except (UnicodeDecodeError, listfmt.ListFormatError):
        return None
    clean = listfmt.serialize(doc)
    return data if clean == text.replace("\r\n", "\n") and b"\r" not in data else clean.encode()


def _import_list(owner, path, data, full, live, report, imported, mtimes, *, dry_run) -> None:
    """Bring in a list at the top level, named after its file. `data` is
    what _as_list made of the file; the file's own bytes are kept in the
    first revision's ops (source_sha256) so a second import of a list
    written by hand finds it."""
    source = sha256(full.read_bytes())
    stem, _ = names.split(path.rsplit("/", 1)[-1])
    name = _usable_name(stem + LIST_SUFFIX) or stem + LIST_SUFFIX
    if _already_there(live, name, data, kinds=(File.Kind.LIST,), source=source):
        report.unchanged += 1
        return
    if _bad_name(name):
        report.skipped.append((path, _bad_name(name)))
        return
    if not dry_run:
        ops = [IMPORT_OP] if sha256(data) == source else [{**IMPORT_OP, "source_sha256": source}]
        name = names.free_name(owner, name)
        file = File.objects.create(owner=owner, folder=None, name=name, kind=File.Kind.LIST, revision=1)
        get_store().put(revision_key(file.id, 1), data)
        Revision.objects.create(file=file, number=1, author=owner, ops=ops, size=len(data), sha256=sha256(data))
        mtime = datetime.fromtimestamp(full.stat().st_mtime, tz=UTC)
        File.objects.filter(pk=file.pk).update(updated_at=mtime)
        file.refresh_from_db()
        imported[path] = file
        mtimes[file.pk] = mtime
        if names.split(path)[0] != names.split(file.name)[0]:  # not "Groceries.md -> Groceries.list"
            report.renamed.append(f"{path} -> {file.name}")
    report.created.append(path)


def _already_there(live: dict, name: str, data: bytes, *, kinds, source: str | None = None) -> bool:
    """Whether an earlier import brought these bytes in already, under this
    name or a numbered version of it (Plan.md, Plan 2.md). An imported file
    is the bytes of its first revision: moving it out of its folder may have
    added a tag since."""
    stem, suffix = names.split(name)
    numbered = re.compile(re.escape(stem) + r"( \d+)?" + re.escape(suffix), re.IGNORECASE)
    digest = sha256(data)
    return any(
        numbered.fullmatch(f.name)
        and f.kind in kinds
        and (
            notes.current_sha256(f) == digest
            or f.revisions.filter(number=1, sha256=digest).exists()
            or (source is not None and _imported_from(f, source))
        )
        for f in live.values()
    )


def _imported_from(file: File, source: str) -> bool:
    first = file.revisions.filter(number=1).first()
    return first is not None and any(op.get("source_sha256") == source for op in first.ops or [])


def _new_link_name(file: File) -> str:
    """What a link to the file says now: a list by its name without .list,
    the way links name lists."""
    if file.kind == File.Kind.LIST:
        return names.split(file.name)[0]
    return file.name


def _relink(owner, live: dict, imported: dict) -> None:
    """Links in the imported notes were written against the folder's paths.
    Where the file a link meant got a different name or place, point the
    link at its new name."""
    moved = {
        f.pk: f
        for path, f in imported.items()
        if (
            names.split(path)[0] != names.split(f.name)[0]  # a list from "Groceries.md" is still "Groceries"
            if f.kind == File.Kind.LIST
            else (f"{f.folder.path}/{f.name}" if f.folder_id else f.name) != path
        )
    }
    if not moved:
        return
    # Resolve the way the folder would have: imported files at their old
    # paths, alongside what was already in vJournal.
    resolver = notes.LinkResolver([(f, p) for p, f in live.items()] + [(f, p) for p, f in imported.items()])
    for path, file in imported.items():
        if file.kind != File.Kind.NOTE:
            continue
        text = get_store().get(file.storage_key).decode("utf-8", errors="replace")
        found = [
            (link, _new_link_name(moved[target.pk]))
            for link in notefmt.parse(text).links
            if (target := resolver.resolve(link.target, path)) is not None and target.pk in moved
        ]
        if found:
            updated_at = file.updated_at
            notes.write_file(file.id, retarget(text, found).encode(), author=owner, ops=[RELINK_OP])
            File.objects.filter(pk=file.pk).update(updated_at=updated_at)


def _scan(root: Path) -> tuple[dict[str, Path], list[tuple[str, str]]]:
    files: dict[str, Path] = {}
    skipped: list[tuple[str, str]] = []

    def relative(path) -> str:
        rel = Path(path).relative_to(root).as_posix()
        return "" if rel == "." else rel

    def unreadable(exc: OSError):
        rel = relative(exc.filename) if exc.filename else ""
        skipped.append((rel or ".", f"can't list it: {exc.strerror or exc}"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable, followlinks=False):
        here = Path(dirpath)
        rel_dir = relative(here)

        keep = []
        for name in sorted(dirnames):
            if name.startswith("."):
                continue  # .obsidian, .trash, .git, ...
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if why := ("a symlink" if (here / name).is_symlink() else _unusable(name)):
                skipped.append((rel, why))
                continue
            keep.append(name)
        dirnames[:] = keep

        for name in sorted(filenames):
            if name.startswith("."):
                continue
            rel = f"{rel_dir}/{name}" if rel_dir else name
            full = here / name
            if full.is_symlink():
                skipped.append((rel, "a symlink"))
            elif not full.is_file():
                skipped.append((rel, "not a regular file"))
            elif why := _unusable(name):
                skipped.append((rel, why))
            else:
                files[rel] = full
    return files, skipped


def _unusable(name: str) -> str | None:
    """Why a file or folder can't come in under any name, or None."""
    return _bad_name(name) if _usable_name(name) is None else None


def _bad_name(name: str) -> str | None:
    try:
        validate_name(name)
    except ValidationError as exc:
        return "name not allowed: " + " ".join(exc.messages)
    if len(name) > File._meta.get_field("name").max_length:
        return "name longer than 255 characters"
    return None


class _FolderMaker:
    """The owner's folder at a path, made if it doesn't exist yet."""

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


# --- zips --------------------------------------------------------------------
#
# What people upload: a vJournal export (apps.files.exporting), or an
# Obsidian vault zipped up. The zip is unpacked into a temporary folder and
# imported from there, by the rules above.

# The most a zip may hold, unpacked. Checked from the zip's own listing
# before anything is written, and again while unpacking, so a zip that
# lies about its sizes stops there.
MAX_ZIP_FILES = 20_000
MAX_ZIP_BYTES = 1024 * 1024 * 1024
# One file, as for native sync (apps.files.syncapi).
MAX_FILE_BYTES = 25 * 1024 * 1024
# Made by macOS's Archive Utility beside the real files.
_MAC_JUNK = "__MACOSX"


def import_zip(source, owner, *, dry_run: bool = False) -> Report:
    """Import a zip (a path or a binary file object). A zip whose files
    are all inside one folder, as a zipped vault is ("My Vault/..."), is
    imported from inside that folder."""
    import tempfile
    import zipfile

    try:
        zf = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as exc:
        raise CantImport("That isn't a zip file.") from exc
    with zf, tempfile.TemporaryDirectory(prefix="vjournal-import-") as tmp:
        root = Path(tmp)
        skipped = _unpack(zf, root)
        report = import_folder(_single_folder(root), owner, dry_run=dry_run)
    report.skipped[:0] = skipped
    return report


def _unpack(zf, root: Path) -> list[tuple[str, str]]:
    import calendar
    import shutil

    members = [m for m in zf.infolist() if not m.is_dir()]
    if len(members) > MAX_ZIP_FILES:
        raise CantImport(f"That zip holds {len(members)} files; the most is {MAX_ZIP_FILES}.")
    if sum(m.file_size for m in members) > MAX_ZIP_BYTES:
        raise CantImport(f"That zip unpacks to more than {MAX_ZIP_BYTES // 1024 // 1024} MB.")
    skipped = []
    total = 0
    for member in members:
        parts = member.filename.replace("\\", "/").split("/")
        if member.filename.startswith("/") or any(p in ("", "..") for p in parts) or ":" in parts[0]:
            skipped.append((member.filename, "a path outside the zip"))
            continue
        if parts[0] == _MAC_JUNK or any(p.startswith(".") for p in parts):
            continue  # .obsidian, .trash, ._ files and the like
        if member.file_size > MAX_FILE_BYTES:
            skipped.append((member.filename, f"bigger than {MAX_FILE_BYTES // 1024 // 1024} MB"))
            continue
        if (member.external_attr >> 16) & 0o170000 == 0o120000:
            skipped.append((member.filename, "a symlink"))
            continue
        target = root.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(member) as src, open(target, "wb") as dst:
            # Copy at most what the listing promised (plus one byte to
            # notice a lie), never what the compressed data unpacks to.
            shutil.copyfileobj(_Limited(src, member.file_size + 1), dst)
            written = dst.tell()
        if written > member.file_size:
            raise CantImport(f"{member.filename} in that zip is damaged.")
        total += written
        if total > MAX_ZIP_BYTES:
            raise CantImport(f"That zip unpacks to more than {MAX_ZIP_BYTES // 1024 // 1024} MB.")
        # Zip times have no zone; vJournal's exports write them in UTC.
        mtime = calendar.timegm((*member.date_time, 0, 0, 0))
        os.utime(target, (mtime, mtime))
    return skipped


class _Limited:
    def __init__(self, src, limit: int):
        self.src, self.left = src, limit

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n < 0 else min(n, self.left)
        data = self.src.read(n)
        self.left -= len(data)
        return data


def _single_folder(root: Path) -> Path:
    """The folder to import from: inside the one folder that holds
    everything, if there is one."""
    entries = [p for p in root.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink():
        return entries[0]
    return root
