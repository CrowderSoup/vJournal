"""Writing notes on someone's behalf: the web editor and the MCP tools.

apps.files.notes stores bytes and keeps the index current. This module adds
what a person (or an agent acting for one) is allowed to do:

- Create a note at a path as they see it. Missing folders are made. Inside
  a folder shared with them for editing, the note belongs to the folder's
  owner, like everything else in it, and they are the revision's author.
- Update a note. The caller sends the revision it started from, and if
  someone saved in between the write stops with services.Conflict, so an AI
  edit can't silently undo a human edit made a second earlier.
- Append to a note. No base revision: appending is applied to whatever is
  current, under the row lock, so two appends both land.
- Move or rename, delete, and restore. Only the owner can, the same as for
  lists, so Shared/<owner>/ stays laid out by the owner.

Moves don't rewrite links in other notes. Links re-resolve the way Obsidian
resolves them, so [[Plan]] still finds Plan.md wherever it went; a link
that spelled out the old folder stops resolving.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import events, notes, permissions
from .models import File, Folder, validate_name
from .paths import display_path
from .services import Conflict
from .sharing import SHARED_ROOT, UnknownUser, find_user
from .storage import get_store

# Far bigger than any note. Only guards against a pasted dump.
MAX_NOTE_BYTES = 2_000_000

CREATE_OP = {"op": "create"}
UPDATE_OP = {"op": "update"}
APPEND_OP = {"op": "append"}


@dataclass
class NoteState:
    file: File
    path: str  # as the person who asked sees it
    text: str
    changed: bool = True

    @property
    def revision(self) -> int:
        return self.file.revision

    def as_dict(self) -> dict:
        return {"id": str(self.file.id), "path": self.path, "revision": self.file.revision, "changed": self.changed}


def create_note(user, path: str, text: str = "") -> NoteState:
    """A new note at `path` ("Projects/Idea", "Shared/avery/Trips/Plan.md").
    .md is added if it's missing."""
    data = _encode(text)
    owner, folder_names, name = _split(user, path)
    with transaction.atomic():
        folder = _make_folders(user, owner, folder_names)
        if owner.pk != user.pk:
            role = permissions.folder_role(user, folder)
            if role is None:
                raise File.DoesNotExist
            if role == permissions.READ:
                raise PermissionDenied("you can't add notes there")
        _require_free(owner, folder, name)
        try:
            with transaction.atomic():
                file = notes.create_file(owner, folder, name, data, author=user, ops=[CREATE_OP])
        except IntegrityError:
            raise ValidationError("There's already a file with that name there.") from None
        _relink(owner)
    file = _get(file.id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode())


def update_note(user, file_id, text: str, *, base_revision: int) -> NoteState:
    """Replace the note's text. Raises Conflict if it moved past base_revision."""
    data = _encode(text)
    with transaction.atomic():
        file = _get(file_id, lock=True)
        _require_edit(user, file)
        if base_revision != file.revision:
            raise Conflict(file.revision)
        result = notes.write_file(file.id, data, author=user, ops=[UPDATE_OP])
        if result.changed:
            _relink(file.owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode(), changed=result.changed)


def append_to_note(user, file_id, text: str, *, heading: str | None = None) -> NoteState:
    """Add `text` on its own line(s): at the end, or with `heading` ("Notes"
    or "## Notes"), at the end of that section. A missing heading is added
    at the end of the note, as a level-2 heading unless `heading` gives one."""
    if not text.strip():
        raise ValidationError("There's nothing to add.")
    with transaction.atomic():
        file = _get(file_id, lock=True)
        _require_edit(user, file)
        current = get_store().get(file.storage_key).decode("utf-8", errors="replace")
        updated = _under_heading(current, heading, text) if heading and heading.strip("# ") else _joined(current, text)
        data = _encode(updated)
        notes.write_file(file.id, data, author=user, ops=[APPEND_OP])
        _relink(file.owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode())


def move_note(user, file_id, new_path: str) -> NoteState:
    """Rename a note or move it to another of the owner's folders."""
    owner, folder_names, name = _split(user, new_path)
    with transaction.atomic():
        file = _get(file_id, lock=True)
        _require_owner(user, file, "move")
        if owner.pk != user.pk:
            raise ValidationError(f"Move it within your own notes, not into {SHARED_ROOT}/.")
        folder = _make_folders(user, owner, folder_names)
        if (file.folder_id, file.name) != (folder.pk if folder else None, name):
            _require_free(owner, folder, name, exclude=file)
            file.folder, file.name = folder, name
            try:
                with transaction.atomic():
                    file.save(update_fields=["folder", "name", "updated_at"])
            except IntegrityError:
                raise ValidationError("There's already a file with that name there.") from None
            _relink(owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=_read(file))


def delete_note(user, file_id) -> dict:
    """Hide a note, like a deleted list: the row, revisions, and objects stay."""
    with transaction.atomic():
        file = _get(file_id, lock=True)
        _require_owner(user, file, "delete")
        result = {"id": str(file.id), "path": display_path(user, file), "revision": file.revision}
        file.deleted_at = timezone.now()
        file.save(update_fields=["deleted_at", "updated_at"])
        _relink(file.owner)
    return result


def restore_note(user, file_id) -> NoteState:
    """Bring back a note its owner deleted. Others get not-found."""
    with transaction.atomic():
        file = _get(file_id, lock=True, deleted=True)
        if file.owner_id != user.pk:
            if permissions.grant_role(user, file) is not None:
                raise PermissionDenied("only the owner can restore a note")
            raise File.DoesNotExist
        file.deleted_at = None
        try:
            with transaction.atomic():
                file.save(update_fields=["deleted_at", "updated_at"])
        except IntegrityError:
            raise ValidationError("There's already a file with that name there.") from None
        _relink(file.owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=_read(file))


def note_name(name: str) -> str:
    name = name.strip()
    return name if name.lower().endswith(notes.NOTE_SUFFIX) else name + notes.NOTE_SUFFIX


# --- helpers ---------------------------------------------------------------------


def _encode(text: str) -> bytes:
    if not isinstance(text, str):
        raise ValidationError("A note's text must be a string.")
    # Browsers send textarea contents with CRLF line endings.
    data = text.replace("\r\n", "\n").encode()
    if len(data) > MAX_NOTE_BYTES:
        raise ValidationError(f"A note can be at most {MAX_NOTE_BYTES // 1_000_000} MB.")
    return data


def _joined(current: str, text: str) -> str:
    text = text.replace("\r\n", "\n").strip("\n")
    if not current.strip():
        return text + "\n"
    return current.rstrip("\n") + "\n" + text + "\n"


_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _under_heading(current: str, heading: str, text: str) -> str:
    wanted = heading.strip()
    level = len(wanted) - len(wanted.lstrip("#")) or None
    name = wanted.lstrip("#").strip().lower()
    lines = current.replace("\r\n", "\n").split("\n")
    start = end = None
    fence = None
    for i, line in enumerate(lines):
        if fence is not None:
            if line.strip().startswith(fence):
                fence = None
            continue
        if match := _FENCE.match(line):
            fence = match.group(1)[:3]
            continue
        match = _HEADING.match(line)
        if not match:
            continue
        found_level, found_name = len(match.group(1)), match.group(2).strip().lower()
        if start is None:
            if found_name == name and level in (None, found_level):
                start, level = i, found_level
        elif found_level <= level:
            end = i
            break
    if start is None:
        prefix = "#" * (level or 2)
        section = f"{prefix} {wanted.lstrip('#').strip()}\n{text.replace(chr(13), '').strip(chr(10))}\n"
        return current.rstrip("\n") + "\n\n" + section if current.strip() else section
    end = len(lines) if end is None else end
    # After the section's last non-blank line, keeping the blank lines that
    # separate it from what follows.
    insert = end
    while insert > start + 1 and not lines[insert - 1].strip():
        insert -= 1
    added = text.replace("\r\n", "\n").strip("\n").split("\n")
    return "\n".join(lines[:insert] + added + lines[insert:]).rstrip("\n") + "\n"


def _split(user, path: str):
    """(owner, folder names, file name) for a path as `user` sees it."""
    path = (path or "").replace("\\", "/").strip()
    parts = [p.strip() for p in path.split("/") if p.strip()]
    if not parts or path.endswith("/"):
        raise ValidationError("Give the note a name.")
    owner = user
    if parts[0] == SHARED_ROOT:
        if len(parts) < 4:
            raise ValidationError(f"Notes in {SHARED_ROOT}/ go inside a folder someone shared with you.")
        try:
            owner = find_user(parts[1])
        except UnknownUser:
            raise ValidationError(f"Nobody named {parts[1]!r} shares notes with you.") from None
        parts = parts[2:]
    name = note_name(parts[-1])
    for part in [*parts[:-1], name]:
        validate_name(part)
    return owner, parts[:-1], name


def _make_folders(user, owner, names: list[str]) -> Folder | None:
    """Walk to the folder, making missing ones. In someone else's tree, only
    under a folder they share with `user` for editing."""
    folder = None
    for name in names:
        existing = Folder.objects.filter(owner=owner, parent=folder, name=name).first()
        if existing is None:
            if owner.pk != user.pk:
                role = permissions.folder_role(user, folder)
                if role is None:
                    raise File.DoesNotExist  # don't reveal their folders
                if role == permissions.READ:
                    raise PermissionDenied("you can't add notes there")
            try:
                with transaction.atomic():
                    existing = Folder.objects.create(owner=owner, parent=folder, name=name)
            except IntegrityError:
                existing = Folder.objects.get(owner=owner, parent=folder, name=name)
        folder = existing
    return folder


def _require_free(owner, folder, name: str, *, exclude: File | None = None) -> None:
    taken = File.objects.filter(owner=owner, folder=folder, name=name, deleted_at__isnull=True)
    if exclude is not None:
        taken = taken.exclude(pk=exclude.pk)
    if taken.exists():
        raise ValidationError("There's already a file with that name there.")


def _get(file_id, *, lock: bool = False, deleted: bool = False) -> File:
    qs = File.objects.select_related("folder", "owner").filter(kind=File.Kind.NOTE, deleted_at__isnull=not deleted)
    if lock:
        # Lock only the file row: FOR UPDATE on a join would also lock folders.
        qs = qs.select_for_update(of=("self",))
    return qs.get(pk=file_id)


def _require_edit(user, file: File) -> None:
    if not permissions.can_read(user, file):
        raise File.DoesNotExist  # don't reveal that it exists
    if not permissions.can_edit(user, file):
        raise PermissionDenied("you can read this note but not edit it")


def _require_owner(user, file: File, action: str) -> None:
    if not permissions.can_read(user, file):
        raise File.DoesNotExist
    if file.owner_id != user.pk:
        raise PermissionDenied(f"only the owner can {action} a note")


def _read(file: File) -> str:
    return get_store().get(file.storage_key).decode("utf-8", errors="replace")


def _relink(owner) -> None:
    # Other notes' links can start or stop finding this one, and its own
    # links resolve against the owner's files. In the same transaction, so
    # the index is right as soon as the write returns.
    notes.resolve_links(owner)
    # Wake the owner's vault sync, so the change reaches their vault in
    # seconds. robust: a failed announcement never fails the write; the
    # sync's periodic run catches up.
    key = events.vault_key(owner.pk)
    transaction.on_commit(lambda: events.publish(key, 0), robust=True)
