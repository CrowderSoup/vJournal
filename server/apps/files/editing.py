"""Writing notes on someone's behalf: the web editor and the MCP tools.

apps.files.notes stores bytes and keeps the index current. This module adds
what a person (or an agent acting for one) is allowed to do:

- Create a note by its name, or inside a shared folder
  (Shared/<owner>/<folder>/<name>; apps.files.paths). Folders are only for
  sharing, so a path into any other folder is refused. Inside a folder
  shared with them for editing, the note belongs to the folder's owner,
  like everything else in it, and they are the revision's author.
- Update a note. The caller sends the revision it started from, and if
  someone saved in between the write stops with services.Conflict, so an AI
  edit can't silently undo a human edit made a second earlier.
- Append to a note. No base revision: appending is applied to whatever is
  current, under the row lock, so two appends both land.
- Move or rename, delete, and restore. Only the owner can, the same as for
  lists, so Shared/<owner>/ stays laid out by the owner.

A move goes into or out of a shared folder, or renames.

Moves don't rewrite links in other notes. Links re-resolve by name
(apps.files.notes.LinkResolver), so [[Plan]] still finds Plan.md wherever
it went.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import re
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError

from . import names, notes, permissions
from .models import File, validate_name
from .paths import display_path, place
from .services import Conflict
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
    """A new note at `path` ("Idea", "Shared/avery/Trips/Plan.md"). .md is
    added if it's missing."""
    data = _encode(text)
    with sync_atomic():
        owner, folder, name = _place(user, path)
        file = notes.create_file(owner, folder, name, data, author=user, ops=[CREATE_OP])
        _relink(owner)
    file = _get(file.id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode())


def update_note(user, file_id, text: str, *, base_revision: int) -> NoteState:
    """Replace the note's text. Raises Conflict if it moved past base_revision."""
    data = _encode(text)
    with sync_atomic():
        file = _get(file_id, lock=True)
        _require_edit(user, file)
        if base_revision != file.revision:
            raise Conflict(file.revision)
        result = notes.write_file(file.id, data, author=user, ops=[UPDATE_OP])
        if result.changed:
            _relink(file.owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode(), changed=result.changed)


def append_text(current: str, text: str, *, heading: str | None = None) -> str:
    """`current` with `text` added on new lines at the end, or at the end of
    the section under `heading` (added at the end if missing)."""
    return _under_heading(current, heading, text) if heading and heading.strip("# ") else _joined(current, text)


def append_to_note(user, file_id, text: str, *, heading: str | None = None) -> NoteState:
    """Add `text` on its own line(s): at the end, or with `heading` ("Notes"
    or "## Notes"), at the end of that section. A missing heading is added
    at the end of the note, as a level-2 heading unless `heading` gives one."""
    if not text.strip():
        raise ValidationError("There's nothing to add.")
    with sync_atomic():
        file = _get(file_id, lock=True)
        _require_edit(user, file)
        current = get_store().get(file.storage_key).decode("utf-8", errors="replace")
        updated = append_text(current, text, heading=heading)
        data = _encode(updated)
        notes.write_file(file.id, data, author=user, ops=[APPEND_OP])
        _relink(file.owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=data.decode())


def move_note(user, file_id, new_path: str) -> NoteState:
    """Rename a note, or move it into or out of one of the owner's shared
    folders. A name the owner already uses gets a number."""
    with sync_atomic():
        file = _get(file_id, lock=True)
        _require_owner(user, file, "move")
        owner, folder, name = _place(user, new_path)
        if owner.pk != user.pk:
            raise ValidationError("Move it within your own notes, not into someone else's folder.")
        if (file.folder_id, file.name) != (folder.pk if folder else None, name):
            file.folder, file.name = folder, names.free_name(owner, name, exclude=file)
            file.save(update_fields=["folder", "name", "updated_at"])
            _relink(owner)
    file = _get(file_id)
    return NoteState(file=file, path=display_path(user, file), text=_read(file))


def delete_note(user, file_id) -> dict:
    """Hide a note, like a deleted list: the row, revisions, and objects stay."""
    with sync_atomic():
        file = _get(file_id, lock=True)
        _require_owner(user, file, "delete")
        result = {"id": str(file.id), "path": display_path(user, file), "revision": file.revision}
        file.soft_delete()
        file.save(update_fields=["deleted_at", "updated_at"])
        _relink(file.owner)
    return result


def restore_note(user, file_id) -> NoteState:
    """Bring back a note its owner deleted. Others get not-found."""
    with sync_atomic():
        file = _get(file_id, lock=True, deleted=True)
        if file.owner_id != user.pk:
            if permissions.grant_role(user, file) is not None:
                raise PermissionDenied("only the owner can restore a note")
            raise File.DoesNotExist
        file.restore()
        renamed = names.restore_name(file)
        file.save(update_fields=["deleted_at", "updated_at"] + (["name"] if renamed else []))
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


def _place(user, path: str):
    """(owner, folder, note name) for a path as `user` wrote it."""
    try:
        owner, folder, name = place(user, path)
    except PermissionDenied:
        raise PermissionDenied("you can't add notes there") from None
    name = note_name(name)
    validate_name(name)
    return owner, folder, name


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
