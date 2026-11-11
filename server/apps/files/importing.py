"""Import a folder of Markdown notes and attachments (an old Obsidian vault,
say) as one person's files. One way and additive: it only reads the folder,
and it never changes or deletes anything already in vJournal.

For every file in the folder:

- nothing like it in vJournal: a new note (.md) or attachment (anything
  else), revision 1, with the folder's modified time as its updated_at;
- the same bytes already brought in, by name: left alone, so running it
  twice is safe;
- a list already at that path: skipped and reported.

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

Left alone: .obsidian/, .trash/, and anything else starting with a dot;
symlinks; .list files (lists live in vJournal); and names vJournal can't
store (see models.validate_name).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from django.core.exceptions import ValidationError

from . import flatten, names, notefmt, notes
from .models import File, Folder, validate_name
from .normalize import RELINK_OP, retarget
from .services import LIST_SUFFIX, sha256
from .storage import get_store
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
        folder_path, name = _target(path)
        if folder_path != daily_root and folder_path and names.key(name) in dates:
            name = f"{folder_path.rsplit('/', 1)[-1]} {name}"  # Dreams/2026-11-10 -> "Dreams 2026-11-10"
        if (existing := live.get(path)) is not None and existing.kind not in notes.KINDS:
            report.skipped.append((path, f"a {existing.kind} in vJournal already has this path"))
            continue
        if _already_there(live, name, data):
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
    return folder_path, name


def _already_there(live: dict, name: str, data: bytes) -> bool:
    """Whether an earlier import brought these bytes in already, under this
    name or a numbered version of it (Plan.md, Plan 2.md). An imported file
    is the bytes of its first revision: moving it out of its folder may have
    added a tag since."""
    stem, suffix = names.split(name)
    numbered = re.compile(re.escape(stem) + r"( \d+)?" + re.escape(suffix), re.IGNORECASE)
    digest = sha256(data)
    return any(
        numbered.fullmatch(f.name)
        and f.kind in notes.KINDS
        and (notes.current_sha256(f) == digest or f.revisions.filter(number=1, sha256=digest).exists())
        for f in live.values()
    )


def _relink(owner, live: dict, imported: dict) -> None:
    """Links in the imported notes were written against the folder's paths.
    Where the file a link meant got a different name or place, point the
    link at its new name."""
    moved = {
        f.pk: f
        for path, f in imported.items()
        if (f"{f.folder.path}/{f.name}" if f.folder_id else f.name) != path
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
            (link, moved[target.pk].name)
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
            if why := ("a symlink" if (here / name).is_symlink() else _bad_name(name)):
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
            elif name.endswith(LIST_SUFFIX):
                skipped.append((rel, "a .list file (lists live in vJournal)"))
            elif why := _bad_name(name):
                skipped.append((rel, why))
            else:
                files[rel] = full
    return files, skipped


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
