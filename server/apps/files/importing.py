"""Import a folder of Markdown notes and attachments (an old Obsidian vault,
say) as one person's files. One way and additive: it only reads the folder,
and it never changes or deletes anything already in vJournal.

For every file in the folder:

- nothing at that path in vJournal: a new note (.md) or attachment
  (anything else), revision 1, with the folder's modified time as its
  updated_at;
- the same bytes already there: left alone, so running it twice is safe;
- something else already there (different bytes, or a list): skipped and
  reported.

Files are copied byte for byte. Afterwards the owner's names are brought in
line with the name rules (apps.files.normalize): an imported file whose name
the owner already uses gets a number, and old-style daily notes are named by
date, with links to them rewritten.

Left alone: .obsidian/, .trash/, and anything else starting with a dot;
symlinks; .list files (lists live in vJournal); and names vJournal can't
store (see models.validate_name).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import IntegrityError

from . import notes
from .models import File, Folder, validate_name
from .normalize import normalize
from .services import LIST_SUFFIX, sha256
from .syncjournal import sync_atomic

IMPORT_OP = {"op": "import"}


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

    for path, full in sorted(files.items()):
        try:
            data = full.read_bytes()
        except OSError as exc:
            report.skipped.append((path, f"can't read it: {exc.strerror or exc}"))
            continue
        if (existing := live.get(path)) is not None:
            if existing.kind in notes.KINDS and notes.current_sha256(existing) == sha256(data):
                report.unchanged += 1
            else:
                report.skipped.append((path, f"a different {existing.kind} in vJournal already has this path"))
            continue
        if not dry_run:
            folder_path, _, name = path.rpartition("/")
            try:
                created = notes.create_file(
                    owner, folder_for(folder_path), name, data, author=owner, ops=[IMPORT_OP], number=False
                )
            except IntegrityError:
                report.skipped.append((path, "something else took the path"))
                continue
            mtime = datetime.fromtimestamp(full.stat().st_mtime, tz=UTC)
            File.objects.filter(pk=created.pk).update(updated_at=mtime)
        report.created.append(path)

    if not dry_run and report.created:
        notes.resolve_links(owner)
        # Names that clash, old daily notes and the like get renamed, and
        # the imported notes' links follow them.
        report.renamed = [f"{r.old_path} -> {r.new_path}" for r in normalize(owner).renames]
    return report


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
