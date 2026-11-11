"""Notes on list items.

An item links to a note with a [[wikilink]] at the end of its line
(apps.files.listfmt). The note is an ordinary note: search finds it, it syncs
like any other, and it can be opened on its own.

A note made from an item names its list in its frontmatter:

    ---
    list: "[[Camping trip]]"
    ---

and lives with the owner's other notes. When the list it names is its
owner's own, the note goes where the list goes: whoever the list is shared
with can open it too (File.item_list, apps.files.permissions). Renaming the
list rewrites that line, so the note stays with it.

Linking an item to a note gives nobody access to it. A list's editors can
link any note, but only notes that name the list, and belong to its owner,
follow it. Notes made before this (in a folder beside the list,
Folder.notes_for) keep following it until flatten_folders converts them.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import re
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from . import listfmt, notefmt, notes, permissions, services
from .editing import CREATE_OP, _relink, note_name
from .models import File
from .storage import get_store

LIST_SUFFIX = ".list"
MAX_NAME = 80
SNIPPET_LENGTH = 140
RELABEL_OP = {"op": "relabel"}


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

        text = f'---\n{notes.LIST_KEY}: "[[{list_link_name(lst)}]]"\n---\n'
        name = note_name(_safe_name(item.text))
        note = notes.create_file(lst.owner, None, name, text.encode(), author=user, ops=[CREATE_OP])
        services.edit_list(user, lst.id, [{"op": "set_note", "id": item.id, "note": note.name.removesuffix(".md")}])
        _relink(lst.owner)
        note.refresh_from_db()
    return note


def list_link_name(lst: File) -> str:
    """How an item note's `list:` names the list: its name without .list,
    unless that would find a note of the same name first."""
    short = lst.name.removesuffix(LIST_SUFFIX)
    found = _resolver(lst).resolve(short, "")
    return short if found is not None and found.pk == lst.pk else lst.name


def relabel(lst: File, old_name: str, *, author) -> int:
    """After a list is renamed: point the `list:` line of each note on its
    items at the new name. Returns how many notes changed."""
    old = {old_name.lower(), old_name.removesuffix(LIST_SUFFIX).lower()}
    candidates = File.objects.filter(owner=lst.owner, kind=File.Kind.NOTE, deleted_at__isnull=True)
    candidates = candidates.filter(Q(item_list=lst) | Q(note_meta__frontmatter__has_key=notes.LIST_KEY))
    line = f'{notes.LIST_KEY}: "[[{list_link_name(lst)}]]"'
    changed = 0
    for note in candidates.distinct().select_related("note_meta"):
        meta = getattr(note, "note_meta", None)
        target = notes.list_link(meta.frontmatter if meta else {})
        if note.item_list_id != lst.pk and (target or "").lower() not in old:
            continue
        text = get_store().get(note.storage_key).decode("utf-8", errors="replace")
        block, _ = notefmt.split_frontmatter(text)
        if block is None:
            continue
        start = text.index("\n") + 1
        new_block, n = _LIST_LINE.subn(line, block, count=1)
        if n and new_block != block:
            data = (text[:start] + new_block + text[start + len(block) :]).encode()
            notes.write_file(note.id, data, author=author, ops=[RELABEL_OP])
            changed += 1
    return changed


_LIST_LINE = re.compile(rf"(?m)^{notes.LIST_KEY}\s*:.*$")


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
    """The list this note is on an item of, and the item that links to it,
    if this person can open that list."""
    lst = None
    if note.item_list_id is not None:
        lst = File.objects.filter(pk=note.item_list_id, owner=note.owner_id, deleted_at__isnull=True).first()
    if lst is None:
        # A note from before, in the list's old notes folder.
        folder = note.folder
        while folder is not None and folder.notes_for_id is None:
            folder = folder.parent
        if folder is not None:
            lst = File.objects.filter(pk=folder.notes_for_id, deleted_at__isnull=True).first()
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


def _safe_name(text: str) -> str:
    # A file name from the item: no slashes or link syntax, not too long.
    name = "".join(" " if c in '/\\[]|#^:*?"<>' or ord(c) < 32 else c for c in text)
    name = " ".join(name.split()).strip(" .")
    if len(name) > MAX_NAME:
        name = name[:MAX_NAME].rsplit(" ", 1)[0].strip(" .") or name[:MAX_NAME]
    return name or "Note"


def _resolver(lst: File) -> notes.LinkResolver:
    return notes.LinkResolver.for_owner(lst.owner)
