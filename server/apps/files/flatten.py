"""Emptying folders nobody shares.

Folders are only for sharing. When the last share on a folder goes (or a
vault import brings folders in), the folder is emptied: its files move to
the owner's top level (Notes/ and Lists/ in the native app), and each note
or attachment gets the folder's path as a nested tag so the grouping isn't
lost. A note in `Blog Posts/Drafts` gets #blog-posts/drafts in its
frontmatter, in one new revision, and an image gets the same tag stored in
vJournal (apps.files.tags). Lists move untagged, since they don't hold tags
yet.

A shared folder stays, with everything in it and the folders above it.
Folders left empty are deleted, and so are unshared folders above that held
nothing else. Names don't change: they're already unique per owner, and
links that named the old folders still find their notes by name
(apps.files.notes.LinkResolver).

plan() works out what would happen without writing; apply() does it.
`manage.py flatten_folders` runs both for everyone, as a repair.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

from collections import Counter
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model

from . import notes, tags
from .models import File, Folder, Share
from .paths import folder_tag
from .storage import get_store

FLATTEN_OP = "flatten"


@dataclass
class Move:
    file: File
    old_path: str
    tags: list[str] = field(default_factory=list)  # added to a note's text, or stored on an attachment

    def describe(self) -> str:
        what = ", ".join(f"#{t}" for t in self.tags)
        return f"{self.old_path} -> {self.file.name}" + (f" ({what})" if what else "")


@dataclass
class Report:
    moves: list[Move] = field(default_factory=list)
    emptied: list[Folder] = field(default_factory=list)  # visited folders, children first
    above: list[Folder] = field(default_factory=list)  # unshared folders above the start, nearest first
    kept: list[str] = field(default_factory=list)  # shared folders left as they are

    def tag_counts(self) -> Counter:
        return Counter(t for m in self.moves for t in m.tags)

    def summary(self) -> str:
        if not self.moves and not self.emptied:
            return "Nothing to flatten."
        notes_ = sum(1 for m in self.moves if m.file.kind == File.Kind.NOTE)
        return (
            f"{len(self.moves)} files out of {len(self.emptied)} folders ({notes_} notes), "
            f"{len(self.tag_counts())} tags, {len(self.kept)} shared folders kept."
        )


def plan(owner, *, start: Folder | None = None) -> Report:
    """What emptying `start` (and its unshared subfolders) would do, or, with
    no `start`, every folder of the owner's that nobody shares."""
    everything = {f.pk: f for f in Folder.objects.filter(owner=owner)}
    paths = notes.folder_paths(everything.values())
    shared = set(Share.objects.filter(folder_id__in=everything.keys()).values_list("folder_id", flat=True))
    children: dict = {}
    for f in everything.values():
        children.setdefault(f.parent_id, []).append(f)

    report = Report()
    roots = [start] if start is not None else children.get(None, [])
    frontier = sorted(roots, key=lambda f: paths[f.pk].lower(), reverse=True)
    visited = []
    while frontier:
        current = frontier.pop()
        if current.pk in shared and current is not start:
            report.kept.append(paths[current.pk])
            continue
        visited.append(current)
        frontier += sorted(children.get(current.pk, []), key=lambda f: paths[f.pk].lower(), reverse=True)
    # Children before parents, so a parent is empty by the time it's checked.
    report.emptied = sorted(visited, key=lambda f: paths[f.pk].count("/"), reverse=True)

    if start is not None:
        parent = everything.get(start.parent_id)
        while parent is not None and parent.pk not in shared:
            report.above.append(parent)
            parent = everything.get(parent.parent_id)

    files = File.objects.filter(folder__in=visited).select_related("folder").order_by("name")
    by_folder: dict = {}
    for file in files:
        by_folder.setdefault(file.folder_id, []).append(file)
    for current in sorted(visited, key=lambda f: paths[f.pk].lower()):
        tag = folder_tag(paths[current.pk].split("/"))
        for file in by_folder.get(current.pk, []):
            move = Move(file=file, old_path=f"{paths[current.pk]}/{file.name}")
            if tag and file.deleted_at is None and file.kind in (File.Kind.NOTE, File.Kind.ATTACHMENT):
                move.tags = [tag]
            report.moves.append(move)
    return report


def apply(report: Report, *, author) -> None:
    """Do what plan() worked out."""
    if not report.moves and not report.emptied:
        return
    with sync_atomic():
        owners = set()
        for move in report.moves:
            file = move.file
            owners.add(file.owner_id)
            if move.tags:
                _rewrite(file, move, author)
                file.refresh_from_db()
            file.folder = None
            file.save(update_fields=["folder", "updated_at"])
        for current in report.emptied:
            if not current.files.exists() and not current.children.exists():
                current.delete()
        for current in report.above:
            if current.files.exists() or current.children.exists():
                break
            current.delete()
        for owner in get_user_model().objects.filter(pk__in=owners):
            notes.resolve_links(owner)


def flatten(folder: Folder, *, author) -> list[File]:
    """Empty `folder`, whose last share just went. Returns the files that moved."""
    report = plan(folder.owner, start=folder)
    apply(report, author=author)
    return [m.file for m in report.moves]


def _rewrite(file: File, move: Move, author) -> None:
    if file.kind == File.Kind.ATTACHMENT:
        tags.add(file, move.tags)
        return
    try:
        text = get_store().get(file.storage_key).decode("utf-8")
    except UnicodeDecodeError:
        return  # not text we can rewrite safely
    new = tags.retag(text, add=move.tags)
    if new != text:
        notes.write_file(file.id, new.encode(), author=author, ops=[{"op": FLATTEN_OP, "tags": move.tags}])
