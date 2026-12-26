"""Reading and writing lists. With apps.files.notes (notes and attachments),
the only code that writes to the file store.

Every write runs the same way:

1. Lock the file's row (SELECT ... FOR UPDATE), so two edits to the same
   list queue up instead of racing.
2. If the caller sent a base revision and the file has moved past it, stop
   with Conflict. An AI edit made against what it read a second ago can't
   silently undo a human edit made in between.
3. Read the current revision, apply the edits, and write the result as a new
   object in the store.
4. Bump the revision and commit. The new object only becomes current at the
   commit; see apps.files.storage.

Edits are per item (check, rename, move, ...), never whole-file rewrites, so
two people editing different items of a list both win.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import hashlib
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from . import events, listfmt, names
from .models import File, Folder, Revision, validate_name
from .paths import in_share
from .permissions import can_add_to_folder, can_edit, can_read, grant_role
from .storage import get_store, revision_key

LIST_SUFFIX = ".list"
MAX_OPS_PER_EDIT = 200


class Conflict(Exception):
    """The file changed since the caller's base revision."""

    def __init__(self, current_revision: int):
        super().__init__(f"the file is at revision {current_revision}")
        self.current_revision = current_revision


@dataclass
class ListState:
    file: File
    doc: listfmt.ListDoc

    @property
    def revision(self) -> int:
        return self.file.revision

    def as_dict(self) -> dict:
        return {
            "id": str(self.file.id),
            "path": self.file.path,
            "title": self.doc.title,
            "revision": self.file.revision,
            "items": [item.as_dict() for item in self.doc.items],
            "sections": self.doc.sections(),
        }


@dataclass
class EditResult(ListState):
    results: list[dict]
    changed: bool


def default_list_name(title: str) -> str:
    cleaned = "".join("-" if c in "/\\" or ord(c) < 32 else c for c in title).strip(" .")
    return (cleaned or "Untitled")[:200] + LIST_SUFFIX


def create_list(user, title: str, *, folder: Folder | None = None, name: str | None = None) -> ListState:
    """Create a list. In a folder shared with you for editing, the new list
    belongs to the folder's owner, like everything else in it; you show up as
    the author of its first revision."""
    if folder is not None and not can_add_to_folder(user, folder):
        raise PermissionDenied("you can't add files to that folder")
    if folder is not None and not in_share(folder):
        raise ValidationError("Folders are only for sharing, and that folder isn't shared.")
    owner = folder.owner if folder is not None else user
    doc = listfmt.new_list(title)
    name = name or default_list_name(doc.title)
    if not name.endswith(LIST_SUFFIX):
        name += LIST_SUFFIX
    validate_name(name)
    data = listfmt.serialize(doc).encode()

    with sync_atomic():
        name = names.free_name(owner, name)
        file = File.objects.create(owner=owner, folder=folder, name=name, kind=File.Kind.LIST, revision=1)
        get_store().put(revision_key(file.id, 1), data)
        Revision.objects.create(
            file=file, number=1, author=user, ops=[{"op": "create"}], size=len(data), sha256=sha256(data)
        )
    return ListState(file=file, doc=doc)


def get_list(user, file_id) -> ListState:
    file = _get_list_file(file_id)
    if not can_read(user, file):
        raise File.DoesNotExist  # don't reveal that it exists
    return ListState(file=file, doc=_load(file))


def delete_list(user, file_id) -> dict:
    """Hide a list. Only the owner can.

    The file, its shares, and its revision rows stay, so the owner can
    restore it with its history. Until then it is missing from every index
    and direct links, for the owner and for anyone it was shared with.
    Revision objects stay in the store. Nothing is purged.
    """
    with sync_atomic():
        file = _get_list_file(file_id, lock=True)
        if not can_read(user, file):
            raise File.DoesNotExist
        if file.owner_id != user.pk:
            raise PermissionDenied("only the owner can delete a list")
        result = {"id": str(file.id), "path": file.path, "revision": file.revision}
        file.soft_delete()
        file.save(update_fields=["deleted_at", "updated_at"])
        file_id = file.id
        revision = file.revision
        # Open pages re-check access and end. robust: a failed announcement
        # is logged and never fails the delete.
        transaction.on_commit(lambda: events.publish(file_id, revision), robust=True)
    return result


def deleted_lists(user) -> list[File]:
    """Lists this person deleted, newest first. Only their own."""
    return list(
        File.objects.filter(owner=user, kind=File.Kind.LIST, deleted_at__isnull=False)
        .select_related("folder")
        .order_by("-deleted_at", "name")
    )


def restore_list(user, file_id) -> ListState:
    """Bring back a list the owner deleted, with its shares and revisions.

    Editors and other people it was shared with are refused. Everyone else
    gets not-found, the same as a list that isn't there.
    """
    with sync_atomic():
        file = (
            File.objects.select_for_update(of=("self",))
            .select_related("folder", "owner")
            .get(pk=file_id, kind=File.Kind.LIST)
        )
        if file.owner_id != user.pk:
            if grant_role(user, file) is not None:
                raise PermissionDenied("only the owner can restore a list")
            raise File.DoesNotExist
        if not file.restore():
            raise ValidationError("that list isn't deleted")
        old_name = file.name
        renamed = names.restore_name(file)
        file.save(update_fields=["deleted_at", "updated_at"] + (["name"] if renamed else []))
        # Notes on its items name it in their frontmatter: follow a new name,
        # and pick the list up again (apps.files.item_notes).
        from . import item_notes, notes

        if renamed:
            item_notes.relabel(file, old_name, author=user)
        notes.resolve_links(file.owner)
    return ListState(file=file, doc=_load(file))


def edit_list(user, file_id, ops: list[dict], *, base_revision: int | None = None) -> EditResult:
    """Apply a batch of item edits atomically: all of them or none."""
    if not isinstance(ops, list) or not ops:
        raise listfmt.ListFormatError("send at least one edit")
    if len(ops) > MAX_OPS_PER_EDIT:
        raise listfmt.ListFormatError(f"send at most {MAX_OPS_PER_EDIT} edits at once")

    with sync_atomic():
        file = _get_list_file(file_id, lock=True)
        if not can_read(user, file):
            raise File.DoesNotExist
        if not can_edit(user, file):
            raise PermissionDenied("you can read this list but not edit it")
        if base_revision is not None and base_revision != file.revision:
            raise Conflict(file.revision)

        before = get_store().get(file.storage_key)
        doc = listfmt.parse(before.decode())
        results = [listfmt.apply_op(doc, op) for op in ops]
        after = listfmt.serialize(doc).encode()

        # Checking an item that's already checked changes nothing. Don't make
        # a revision for it, or every retry would look like a conflict.
        if after == listfmt.serialize(listfmt.parse(before.decode())).encode():
            return EditResult(file=file, doc=doc, results=results, changed=False)
        _put(file, after, author=user, ops=ops)
    return EditResult(file=file, doc=doc, results=results, changed=True)


def write_list(user, file_id, text: str, *, base_revision: int) -> ListState:
    """Replace a list with its whole text, edited as Markdown. Raises
    Conflict if it moved past base_revision, ListFormatError if the text
    isn't a list."""
    with sync_atomic():
        file = _get_list_file(file_id, lock=True)
        if not can_read(user, file):
            raise File.DoesNotExist
        if not can_edit(user, file):
            raise PermissionDenied("you can read this list but not edit it")
        if base_revision != file.revision:
            raise Conflict(file.revision)
        before = get_store().get(file.storage_key)
        doc = listfmt.parse_edited(text, listfmt.parse(before.decode()))
        doc.normalize()
        after = listfmt.serialize(doc).encode()
        if after != before:
            _put(file, after, author=user, ops=[{"op": "write"}])
    return ListState(file=file, doc=doc)


def _put(file: File, data: bytes, *, author, ops: list[dict]) -> None:
    """The list's next revision. Call it holding the file's lock."""
    number = file.revision + 1
    get_store().put(revision_key(file.id, number), data)
    Revision.objects.create(file=file, number=number, author=author, ops=ops, size=len(data), sha256=sha256(data))
    file.revision = number
    file.save(update_fields=["revision", "updated_at"])
    # Tell open pages once it's committed. robust: a failed announcement
    # is logged and never fails the edit.
    file_id = file.id
    transaction.on_commit(lambda: events.publish(file_id, number), robust=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _get_list_file(file_id, *, lock: bool = False) -> File:
    qs = File.objects.select_related("folder").filter(kind=File.Kind.LIST, deleted_at__isnull=True)
    if lock:
        # Lock only the file row: FOR UPDATE on a join would also lock folders.
        qs = qs.select_for_update(of=("self",))
    return qs.get(pk=file_id)


def _load(file: File) -> listfmt.ListDoc:
    return listfmt.parse(get_store().get(file.storage_key).decode())
