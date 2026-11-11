"""Emptying a folder nobody shares any more.

Folders are only for sharing. When the last share on a folder goes, its
files move to the owner's top level (Notes/ and Lists/ in the native app),
and each gets the folder's path as a nested tag so the grouping isn't lost:
a note in `Blog Posts/Drafts` gets #blog-posts/drafts in its frontmatter,
in one new revision, and an image gets the same tag stored in vJournal
(apps.files.tags). Lists move untagged, since they don't hold tags yet.

Subfolders go the same way, except one that's still shared (it stays,
with the folders above it) and a list's item-notes folder (its notes stay
with the list until item notes become ordinary notes). Folders left empty
are deleted, and so are unshared folders above that held nothing else.
Names don't change: they're already unique per owner.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

from . import notes, tags
from .models import File, Folder, Share
from .paths import folder_tag
from .storage import get_store

TAG_OP = "tag"


def flatten(folder: Folder, *, author) -> list[File]:
    """Move the files out of `folder` and its unshared subfolders. Returns
    the files that moved."""
    with sync_atomic():
        everything = {f.pk: f for f in Folder.objects.filter(owner_id=folder.owner_id)}
        paths = notes.folder_paths(everything.values())
        shared = set(Share.objects.filter(folder_id__in=everything.keys()).values_list("folder_id", flat=True))
        children: dict = {}
        for f in everything.values():
            children.setdefault(f.parent_id, []).append(f)

        emptied, frontier = [], [folder]
        while frontier:
            current = frontier.pop()
            emptied.append(current)
            frontier += [c for c in children.get(current.pk, []) if c.pk not in shared and c.notes_for_id is None]

        moved = []
        for current in emptied:
            tag = folder_tag(paths[current.pk].split("/"))
            for file in File.objects.filter(folder=current):
                if tag and file.deleted_at is None:
                    _tag(file, tag, author)
                    file.refresh_from_db()
                file.folder = None
                file.save(update_fields=["folder", "updated_at"])
                moved.append(file)

        # Children first, so a parent is empty by the time it's checked,
        # then the unshared folders above, which held only this one.
        parent = everything.get(folder.parent_id)
        above = []
        while parent is not None and parent.pk not in shared:
            above.append(parent)
            parent = everything.get(parent.parent_id)
        for current in reversed(emptied):
            if not current.files.exists() and not current.children.exists():
                current.delete()
        for current in above:
            if current.files.exists() or current.children.exists():
                break
            current.delete()
    return moved


def _tag(file: File, tag: str, author) -> None:
    if file.kind == File.Kind.ATTACHMENT:
        tags.add(file, [tag])
    elif file.kind == File.Kind.NOTE:
        try:
            text = get_store().get(file.storage_key).decode("utf-8")
        except UnicodeDecodeError:
            return  # not text we can rewrite safely
        retagged = tags.retag(text, add=[tag])
        if retagged != text:
            notes.write_file(file.id, retagged.encode(), author=author, ops=[{"op": TAG_OP, "tags": [tag]}])
