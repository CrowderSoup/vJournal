"""Emptying folders nobody shares.

Folders are only for sharing. A folder nobody shares (one from before
folders went away, or one whose last share was just removed) is emptied:
its files move to the owner's top level (Notes/ and Lists/ in the native
app), and each note or attachment gets the folder's path as a nested tag so
the grouping isn't lost. A note in `Blog Posts/Drafts` gets
#blog-posts/drafts in its frontmatter, in one new revision, and an image
gets the same tag stored in vJournal (apps.files.tags). Lists move
untagged, since they don't hold tags yet. Some folders mean something else:

- a list's old item-notes folder (Folder.notes_for): its notes name the
  list in their frontmatter instead (`list: "[[Camping trip]]"`), which
  keeps them shared with it (apps.files.item_notes). These are converted
  even inside a shared folder;
- `_Templates`: its notes get #template (apps.files.daily);
- `Daily` and the year/month folders under it: no tag, since daily notes
  are named by their date.

A shared folder stays, with everything in it and the folders above it.
Folders left empty are deleted, and so are unshared folders above that held
nothing else. Names don't change: they're already unique per owner, and
links that named the old folders still find their notes by name
(apps.files.notes.LinkResolver).

plan() works out what would happen without writing; apply() does it.
`manage.py flatten_folders` runs both for everyone, and sharing.unshare
runs them for a folder whose last share goes.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import re
from collections import Counter
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model

from . import notefmt, notes, tags
from .models import File, Folder, Share
from .paths import folder_tag
from .storage import get_store

FLATTEN_OP = "flatten"
TEMPLATES_FOLDER = "_Templates"
DAILY_FOLDER = "Daily"
TEMPLATE_TAG = "template"


@dataclass
class Move:
    file: File
    old_path: str
    tags: list[str] = field(default_factory=list)  # added to a note's text, or stored on an attachment
    item_list: File | None = None  # the list a note's new `list:` line names

    def describe(self) -> str:
        what = [f"#{t}" for t in self.tags]
        if self.item_list is not None:
            what.append(f"list: {self.item_list.name.removesuffix('.list')}")
        return f"{self.old_path} -> {self.file.name}" + (f" ({', '.join(what)})" if what else "")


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
        listed = sum(1 for m in self.moves if m.item_list is not None)
        return (
            f"{len(self.moves)} files out of {len(self.emptied)} folders "
            f"({notes_} notes, {listed} of them item notes), "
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
    if start is None:
        # An item-notes folder inside a shared one is converted too.
        frontier += [
            f
            for f in everything.values()
            if f.notes_for_id is not None and _under_share(f, everything, shared)
        ]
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

    lists = {
        f.pk: f
        for f in File.objects.filter(pk__in=[f.notes_for_id for f in visited if f.notes_for_id], owner=owner)
    }
    files = File.objects.filter(folder__in=visited).select_related("folder").order_by("name")
    by_folder: dict = {}
    for file in files:
        by_folder.setdefault(file.folder_id, []).append(file)
    for current in sorted(visited, key=lambda f: paths[f.pk].lower()):
        names = paths[current.pk].split("/")
        item_list = lists.get(current.notes_for_id)
        tag = None if item_list is not None or current.notes_for_id else _tag(names)
        for file in by_folder.get(current.pk, []):
            move = Move(file=file, old_path=f"{paths[current.pk]}/{file.name}")
            if file.deleted_at is None and file.kind == File.Kind.NOTE:
                move.tags = [tag] if tag else []
                move.item_list = item_list
            elif file.deleted_at is None and file.kind == File.Kind.ATTACHMENT and tag and tag != TEMPLATE_TAG:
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
            if move.tags or move.item_list is not None:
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


def _tag(names: list[str]) -> str | None:
    if names[0] == DAILY_FOLDER:
        return None
    if names == [TEMPLATES_FOLDER]:
        return TEMPLATE_TAG
    return folder_tag(names)


def _under_share(folder: Folder, everything: dict, shared: set) -> bool:
    current = folder
    while current is not None:
        if current.pk in shared:
            return True
        current = everything.get(current.parent_id)
    return False


def _rewrite(file: File, move: Move, author) -> None:
    if file.kind == File.Kind.ATTACHMENT:
        tags.add(file, move.tags)
        return
    try:
        text = get_store().get(file.storage_key).decode("utf-8")
    except UnicodeDecodeError:
        return  # not text we can rewrite safely
    new = tags.retag(text, add=move.tags) if move.tags else text
    if move.item_list is not None:
        new = with_list_line(new, move.item_list)
    if new != text:
        op = {"op": FLATTEN_OP}
        if move.tags:
            op["tags"] = move.tags
        if move.item_list is not None:
            op["list"] = move.item_list.name
        notes.write_file(file.id, new.encode(), author=author, ops=[op])


_LIST_LINE = re.compile(rf"(?m)^{notes.LIST_KEY}\s*:.*$")


def with_list_line(text: str, lst: File) -> str:
    """The note with `list: "[[<list>]]"` in its frontmatter, replacing any
    `list:` line it has."""
    from .item_notes import list_link_name

    line = f'{notes.LIST_KEY}: "[[{list_link_name(lst)}]]"'
    block, _ = notefmt.split_frontmatter(text)
    if block is None:
        return f"---\n{line}\n---\n{text}"
    start = text.index("\n") + 1
    new_block, n = _LIST_LINE.subn(line, block, count=1)
    if not n:
        new_block = block + ("" if not block or block.endswith("\n") else "\n") + line + "\n"
    return text[:start] + new_block + text[start + len(block) :]
