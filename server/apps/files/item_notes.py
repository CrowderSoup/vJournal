"""Notes on list items.

An item links to a note with a [[wikilink]] at the end of its line
(apps.files.listfmt). The note is an ordinary note: search finds it, it syncs
like any other, and it can be opened on its own.

A note made from an item goes in the list's notes folder, beside the list:
Trips/Camping trip.list keeps its notes in Trips/Camping trip/. vJournal
makes that folder and marks it as the list's (Folder.notes_for), and from
then on it is shared with whoever the list is shared with
(apps.files.permissions). The mark is only ever set on a new folder, so a
list never pulls an existing folder into a share.

Linking an item to a note gives nobody access to it. A list's editors can
link any path, but only notes in the list's notes folder follow the list.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from . import listfmt, notefmt, notes, permissions, services
from .editing import CREATE_OP, _relink, note_name
from .models import File, Folder
from .storage import get_store

LIST_SUFFIX = ".list"
MAX_NAME = 80
SNIPPET_LENGTH = 140


@dataclass
class ItemNote:
    file: File
    snippet: str


def note_for_item(user, list_id, item_id) -> File:
    """The item's note, made now if it has none. Needs edit access to the
    list. The new note belongs to the list's owner, like anything added to
    a shared folder."""
    with sync_atomic():
        state = services.get_list(user, list_id)
        lst = state.file
        if not permissions.can_edit(user, lst):
            raise PermissionDenied("you can read this list but not edit it")
        item = state.doc.find(item_id)
        if item.note:
            existing = _resolver(lst).resolve(item.note, lst.path)
            if existing is not None and existing.kind == File.Kind.NOTE and permissions.can_read(user, existing):
                return existing

        folder = notes_folder(lst)
        note = _create(lst.owner, folder, item.text, author=user)
        services.edit_list(user, lst.id, [{"op": "set_note", "id": item.id, "note": note.path.removesuffix(".md")}])
        _relink(lst.owner)
    return note


def notes_folder(lst: File) -> Folder:
    """The list's notes folder, made the first time it's needed."""
    existing = Folder.objects.filter(notes_for=lst, owner=lst.owner_id).first()
    if existing is not None:
        return existing
    base = lst.name.removesuffix(LIST_SUFFIX).strip() or "Notes"
    # Never adopt a folder that's already there: its contents would follow
    # the list's shares. Pick a name nothing has.
    for n in range(1, 100):
        name = base if n == 1 else f"{base} notes" if n == 2 else f"{base} notes {n - 1}"
        if Folder.objects.filter(owner=lst.owner_id, parent=lst.folder_id, name=name).exists():
            continue
        try:
            with sync_atomic():
                return Folder.objects.create(owner=lst.owner, parent=lst.folder, name=name, notes_for=lst)
        except IntegrityError:
            continue
    raise listfmt.ListFormatError("couldn't find a free folder name for this list's notes")


def notes_for_items(user, lst: File, doc: listfmt.ListDoc) -> dict[str, ItemNote]:
    """Item id to its note, for the items whose note exists and this person
    can open. A link to anything else shows as no note at all."""
    linked = [item for item in doc.items if item.note]
    if not linked:
        return {}
    resolver = _resolver(lst)
    found: dict[str, File] = {}
    for item in linked:
        target = resolver.resolve(item.note, lst.path)
        if target is not None and target.kind == File.Kind.NOTE:
            found[item.id] = target
    readable = [f for f in {f.id: f for f in found.values()}.values() if permissions.can_read(user, f)]
    if not readable:
        return {}
    by_id = {f.id: f for f in File.objects.filter(pk__in=[f.id for f in readable]).select_related("folder", "owner")}
    found = {item_id: f for item_id, f in found.items() if f.id in by_id}
    texts = dict(zip(by_id, get_store().get_many([f.storage_key for f in by_id.values()])))
    return {
        item_id: ItemNote(file=by_id[f.id], snippet=snippet(texts[f.id].decode("utf-8", errors="replace")))
        for item_id, f in found.items()
    }


def list_for_note(user, note: File) -> tuple[File, listfmt.Item | None] | None:
    """The list whose notes folder holds this note, and the item that links
    to it, if this person can open that list."""
    folder = note.folder
    while folder is not None and folder.notes_for_id is None:
        folder = folder.parent
    if folder is None:
        return None
    lst = File.objects.filter(pk=folder.notes_for_id, deleted_at__isnull=True).select_related("folder", "owner").first()
    if lst is None or not permissions.can_read(user, lst):
        return None
    state = services.get_list(user, lst.id)
    resolver = _resolver(lst)
    for item in state.doc.items:
        if item.note and (target := resolver.resolve(item.note, lst.path)) is not None and target.id == note.id:
            return lst, item
    return lst, None


def snippet(text: str) -> str:
    """The note's first words, past its frontmatter and a title heading."""
    _, start = notefmt.split_frontmatter(text)
    lines = [line.strip() for line in text[start:].splitlines()]
    body = [line for line in lines if line and not line.startswith("# ")]
    words = " ".join(" ".join(body).split())
    return words if len(words) <= SNIPPET_LENGTH else words[: SNIPPET_LENGTH - 1].rstrip() + "…"


def _create(owner, folder: Folder, text: str, *, author) -> File:
    base = _safe_name(text)
    for n in range(1, 100):
        name = note_name(base if n == 1 else f"{base} {n}")
        if File.objects.filter(owner=owner, folder=folder, name=name, deleted_at__isnull=True).exists():
            continue
        try:
            with sync_atomic():
                return notes.create_file(owner, folder, name, b"", author=author, ops=[CREATE_OP])
        except IntegrityError:
            continue
    raise listfmt.ListFormatError("couldn't find a free name for the note")


def _safe_name(text: str) -> str:
    # A file name from the item: no slashes or link syntax, not too long.
    name = "".join(" " if c in '/\\[]|#^:*?"<>' or ord(c) < 32 else c for c in text)
    name = " ".join(name.split()).strip(" .")
    if len(name) > MAX_NAME:
        name = name[:MAX_NAME].rsplit(" ", 1)[0].strip(" .") or name[:MAX_NAME]
    return name or "Note"


def _resolver(lst: File) -> notes.LinkResolver:
    return notes.LinkResolver.for_owner(lst.owner)
