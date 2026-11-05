"""Reading and writing lists. The only code that writes to the file store.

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

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction

from . import events, listfmt
from .models import File, Folder, Revision, validate_name
from .permissions import can_add_to_folder, can_edit, can_read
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
    owner = folder.owner if folder is not None else user
    doc = listfmt.new_list(title)
    name = name or default_list_name(doc.title)
    if not name.endswith(LIST_SUFFIX):
        name += LIST_SUFFIX
    validate_name(name)
    data = listfmt.serialize(doc).encode()

    with transaction.atomic():
        file = File.objects.create(owner=owner, folder=folder, name=name, kind=File.Kind.LIST, revision=1)
        get_store().put(revision_key(file.id, 1), data)
        Revision.objects.create(file=file, number=1, author=user, ops=[{"op": "create"}], size=len(data))
    return ListState(file=file, doc=doc)


def get_list(user, file_id) -> ListState:
    file = _get_list_file(file_id)
    if not can_read(user, file):
        raise File.DoesNotExist  # don't reveal that it exists
    return ListState(file=file, doc=_load(file))


def delete_list(user, file_id) -> dict:
    """Remove a list from the index. Only the owner can.

    Shares go with it, so anyone it was shared with loses access. The
    revision objects stay in the store: this drops the database rows, not
    the history written for each revision.
    """
    with transaction.atomic():
        file = _get_list_file(file_id, lock=True)
        if not can_read(user, file):
            raise File.DoesNotExist
        if file.owner_id != user.pk:
            raise PermissionDenied("only the owner can delete a list")
        result = {"id": str(file.id), "path": file.path, "revision": file.revision}
        file_id = file.id
        revision = file.revision
        file.delete()
        # Open pages re-check access and end. robust: a failed announcement
        # is logged and never fails the delete.
        transaction.on_commit(lambda: events.publish(file_id, revision), robust=True)
    return result


def edit_list(user, file_id, ops: list[dict], *, base_revision: int | None = None) -> EditResult:
    """Apply a batch of item edits atomically: all of them or none."""
    if not isinstance(ops, list) or not ops:
        raise listfmt.ListFormatError("send at least one edit")
    if len(ops) > MAX_OPS_PER_EDIT:
        raise listfmt.ListFormatError(f"send at most {MAX_OPS_PER_EDIT} edits at once")

    with transaction.atomic():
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

        number = file.revision + 1
        get_store().put(revision_key(file.id, number), after)
        Revision.objects.create(file=file, number=number, author=user, ops=ops, size=len(after))
        file.revision = number
        file.save(update_fields=["revision", "updated_at"])
        # Tell open pages once it's committed. robust: a failed announcement
        # is logged and never fails the edit.
        file_id = file.id
        transaction.on_commit(lambda: events.publish(file_id, number), robust=True)
    return EditResult(file=file, doc=doc, results=results, changed=True)


def _get_list_file(file_id, *, lock: bool = False) -> File:
    qs = File.objects.select_related("folder").filter(kind=File.Kind.LIST)
    if lock:
        # Lock only the file row: FOR UPDATE on a join would also lock folders.
        qs = qs.select_for_update(of=("self",))
    return qs.get(pk=file_id)


def _load(file: File) -> listfmt.ListDoc:
    return listfmt.parse(get_store().get(file.storage_key).decode())
