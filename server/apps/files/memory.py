"""Agent memory built on ordinary notes tagged #agent-memory.

Any note with #agent-memory (or a nested tag such as #agent-memory/preferences)
in its frontmatter or body is a memory. Memories are normal visible notes: a
person can read, edit, or delete them in the apps, or tag any existing note
#agent-memory so agents recall it.

- remember(): upsert by topic (note name, shared path, or id). Creates a new
  note tagged #agent-memory if none matches, or appends to / replaces the
  existing note and ensures it carries #agent-memory. Passing empty text for
  an existing note tags it as a memory without changing its body.
- recall(): searches notes tagged #agent-memory (full-text + semantic search
  via apps.files.search) and returns each hit with its full text.
- forget(): removes #agent-memory (and any #agent-memory/... subtags) from a
  note, or soft-deletes the note when delete=True.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection

from . import editing, names, notefmt, notes, permissions, reading
from . import search as note_search
from . import tags as file_tags
from .models import File, NoteMeta, Tag
from .paths import SHARED_ROOT, PathNotFound, display_path
from .services import Conflict
from .storage import get_store
from .syncjournal import sync_atomic

MEMORY_TAG = "agent-memory"
DEFAULT_RECALL_LIMIT = 5
MAX_RECALL_LIMIT = 20

REMEMBER_OP = {"op": "remember"}
FORGET_OP = {"op": "forget"}


@dataclass
class MemoryState:
    file: File
    path: str
    title: str
    text: str
    tags: list[str]
    changed: bool = True
    created: bool = False

    @property
    def revision(self) -> int:
        return self.file.revision

    def as_dict(self) -> dict:
        return {
            "id": str(self.file.id),
            "path": self.path,
            "title": self.title,
            "revision": self.file.revision,
            "changed": self.changed,
            "created": self.created,
            "tags": self.tags,
        }


@dataclass
class MemoryHit:
    hit: note_search.Hit
    text: str

    def as_dict(self) -> dict:
        file = self.hit.entry.file
        return {
            "id": str(file.id),
            "path": self.hit.entry.path,
            "title": self.hit.title,
            "tags": self.hit.tags,
            "owner": file.owner.username,
            "role": self.hit.entry.role,
            "revision": file.revision,
            "updated_at": file.updated_at.isoformat(),
            "text": self.text,
        }


def is_memory_tag(name: str) -> bool:
    """Whether `name` is #agent-memory or a nested #agent-memory/... tag."""
    key = notefmt.tag_key((name or "").strip().lstrip("#").rstrip("/"))
    return key == MEMORY_TAG or key.startswith(MEMORY_TAG + "/")


def remember(
    user,
    topic: str,
    text: str = "",
    *,
    tags: Iterable[str] | None = None,
    heading: str | None = None,
    replace: bool = False,
    base_revision: int | None = None,
) -> MemoryState:
    """Save or update a memory note tagged #agent-memory.

    If a note matching `topic` already exists, appends `text` (or replaces the
    whole note when `replace=True`) and ensures it has #agent-memory and any
    extra `tags`. With empty `text` on an existing note, adds #agent-memory
    (and any `tags`) without changing its body. Otherwise creates a new note.
    """
    if not isinstance(text, str):
        raise ValidationError("A note's text must be a string.")
    heading_clean = heading if heading and heading.strip("# ") else None
    if replace and heading_clean:
        raise ValidationError("Use either heading or replace, not both.")
    if replace and not text.strip():
        raise ValidationError("Provide text when replace is true.")
    if heading_clean and not text.strip():
        raise ValidationError("Provide text to add under that heading.")

    extra = _clean_tags(tags)

    with sync_atomic():
        existing, target_place = _resolve_topic(user, topic)
        if existing is not None:
            return _update_memory(
                user,
                existing.id,
                text,
                extra=extra,
                heading=heading_clean,
                replace=replace,
                base_revision=base_revision,
            )
        if base_revision is not None:
            raise PathNotFound(topic)
        if not text.strip():
            raise ValidationError("Provide text when creating a new memory.")
        owner, folder, name = target_place
        body = _initial_body(text, heading=heading_clean)
        tagged = _apply_memory_tags(body, extra)
        data = editing._encode(tagged)
        file = notes.create_file(owner, folder, name, data, author=user, ops=[REMEMBER_OP])
        editing._relink(owner)
    return _state(user, file.id, data.decode(), changed=True, created=True)


def recall(
    user,
    query: str = "",
    *,
    tags: Iterable[str] | None = None,
    limit: int = DEFAULT_RECALL_LIMIT,
) -> list[MemoryHit]:
    """Search notes tagged #agent-memory (and any nested #agent-memory/... tag)
    and return each match with its full text."""
    limit = max(1, min(int(limit), MAX_RECALL_LIMIT))
    wanted = [MEMORY_TAG, *(t for t in (tags or ()) if (t or "").strip())]
    hits = note_search.search(user, query, tags=wanted, limit=limit, files=False)
    if not hits:
        return []
    keys = [h.entry.file.storage_key for h in hits]
    if connection.vendor == "postgresql" and not connection.in_atomic_block:
        close_old_connections()
    raw_texts = get_store().get_many(keys)
    return [
        MemoryHit(hit=hit, text=data.decode("utf-8", errors="replace"))
        for hit, data in zip(hits, raw_texts)
    ]


def forget(user, note: str, *, delete: bool = False) -> dict:
    """Stop treating a note as an agent memory by removing #agent-memory
    (and any nested #agent-memory/... tags), or soft-delete the note when
    `delete=True`."""
    target = reading.Vault.for_user(user).find_note(note).file
    if delete:
        result = editing.delete_note(user, target.id)
        return {**result, "deleted": True, "changed": True, "tags": []}

    with sync_atomic():
        file = editing._get(target.id, lock=True)
        editing._require_edit(user, file)
        current = get_store().get(file.storage_key).decode("utf-8", errors="replace")
        parsed = notefmt.parse(current)
        to_remove = [t.name for t in parsed.tags if is_memory_tag(t.name)]
        if to_remove:
            updated = file_tags.retag(current, remove=to_remove)
            data = editing._encode(updated)
            result = notes.write_file(file.id, data, author=user, ops=[FORGET_OP])
            if result.changed:
                editing._relink(file.owner)
            changed = result.changed
        else:
            changed = False
    file = editing._get(target.id)
    remaining = list(Tag.objects.filter(file=file).order_by("key").values_list("name", flat=True))
    return {
        "id": str(file.id),
        "path": display_path(user, file),
        "revision": file.revision,
        "deleted": False,
        "changed": changed,
        "tags": remaining,
    }


# --- helpers ---------------------------------------------------------------------


def _clean_tags(raw: Iterable[str] | None) -> list[str]:
    if not raw:
        return []
    cleaned: dict[str, str] = {}
    for item in raw:
        name = notefmt.clean_tag(item)
        if name is None:
            raise ValidationError(f"{item!r} isn't a tag.")
        cleaned.setdefault(notefmt.tag_key(name), name)
    return list(cleaned.values())


def _apply_memory_tags(text: str, extra: list[str]) -> str:
    parsed = notefmt.parse(text)
    has_memory = any(is_memory_tag(t.name) for t in parsed.tags) or any(is_memory_tag(t) for t in extra)
    to_add = extra if has_memory else [MEMORY_TAG, *extra]
    return file_tags.retag(text, add=to_add)


def _initial_body(text: str, *, heading: str | None) -> str:
    body = text.replace("\r\n", "\n")
    if heading:
        block, body_start = notefmt.split_frontmatter(body)
        if block is not None:
            return body[:body_start] + editing.append_text("", body[body_start:], heading=heading)
        return editing.append_text("", body, heading=heading)
    return body if body.endswith("\n") else body + "\n"


def _update_memory(
    user,
    file_id,
    text: str,
    *,
    extra: list[str],
    heading: str | None,
    replace: bool,
    base_revision: int | None,
) -> MemoryState:
    file = editing._get(file_id, lock=True)
    editing._require_edit(user, file)
    if base_revision is not None and file.revision != base_revision:
        raise Conflict(file.revision)
    current = get_store().get(file.storage_key).decode("utf-8", errors="replace")
    if replace:
        updated = _initial_body(text, heading=None)
    elif text.strip():
        updated = editing.append_text(current, text, heading=heading)
    else:
        updated = current
    tagged = _apply_memory_tags(updated, extra)
    data = editing._encode(tagged)
    result = notes.write_file(file.id, data, author=user, ops=[REMEMBER_OP])
    if result.changed:
        editing._relink(file.owner)
    return _state(user, file.id, data.decode(), changed=result.changed, created=False)


def _resolve_topic(user, topic: str) -> tuple[File | None, tuple | None]:
    """Find an existing note for `topic`, or validate where a new one goes.

    Returns (existing_file, None) or (None, (owner, folder, name)).
    """
    ref = reading._strip_link(topic)
    try:
        file_id = uuid.UUID(ref)
    except ValueError:
        pass
    else:
        file = (
            File.objects.select_related("folder", "owner")
            .filter(pk=file_id, kind=File.Kind.NOTE, deleted_at__isnull=True)
            .first()
        )
        if file is None or not permissions.can_read(user, file):
            raise PathNotFound(topic)
        return file, None

    normalized = ref.replace("\\", "/").strip("/")
    parts = [p.strip() for p in normalized.split("/") if p.strip()]
    if parts and parts[0] == SHARED_ROOT:
        if (found := _shared_note(user, normalized)) is not None:
            return found, None
        return None, editing._place(user, ref)

    owner, folder, name = editing._place(user, ref)
    if (found := _own_note(owner, name)) is not None:
        return found, None
    return None, (owner, folder, name)


def _own_note(owner, name: str) -> File | None:
    wanted = names.key(name)
    qs = File.objects.select_related("folder", "owner").filter(
        owner=owner, kind=File.Kind.NOTE, deleted_at__isnull=True
    )
    if name.isascii():
        qs = qs.filter(name__iexact=name)
    return next((f for f in qs if names.key(f.name) == wanted), None)


def _shared_note(user, path: str) -> File | None:
    """An existing note visible to `user` at exact shared path `path` (.md optional)."""
    vault = reading.Vault.for_user(user)
    wanted = names.key(path if path.lower().endswith(notes.NOTE_SUFFIX) else path + notes.NOTE_SUFFIX)
    for entry in vault.entries.values():
        if entry.file.kind == File.Kind.NOTE and names.key(entry.path) == wanted:
            return entry.file
    return None


def _state(user, file_id, text: str, *, changed: bool, created: bool) -> MemoryState:
    file = editing._get(file_id)
    meta = NoteMeta.objects.filter(file=file).first()
    frontmatter = meta.frontmatter if meta else {}
    tag_list = list(Tag.objects.filter(file=file).order_by("key").values_list("name", flat=True))
    return MemoryState(
        file=file,
        path=display_path(user, file),
        title=notes.note_title(file, frontmatter),
        text=text,
        tags=tag_list,
        changed=changed,
        created=created,
    )
