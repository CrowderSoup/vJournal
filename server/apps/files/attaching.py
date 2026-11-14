"""Adding a photo or a file from the phone or the browser (vTodo #373).

The file becomes an attachment of its own, beside your notes, with where it
was taken removed (apps.files.exif). attach() can also put it in a note, as
![[name]] at the end, the way Obsidian embeds it: today's note when it was
shared from another app, or the note you're writing in.

Only what native sync carries: images and PDFs, up to 25 MB, the most a
device takes for one attachment (vj-model's MAX_ATTACHMENT_BYTES).
"""

from __future__ import annotations

import posixpath

from django.core.exceptions import ValidationError
from django.utils import timezone

from . import daily, editing, exif, notes
from .models import File, validate_name
from .normalize import clean_name
from .syncjournal import sync_atomic

MAX_BYTES = 25 * 1024 * 1024
UPLOAD_OP = {"op": "upload"}
# What each kind of file starts with, so a name can't pass off something else.
_MAGIC = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".webp": (b"RIFF",),
    ".pdf": (b"%PDF-",),
}
# Names a phone or a browser gives a file that say nothing about it.
_GENERIC = {"image", "photo", "file", "blob", "download", "untitled"}


def accepted(name: str) -> bool:
    return posixpath.splitext(name.lower())[1] in _MAGIC


def check(name: str, data: bytes) -> None:
    """Raises ValidationError, in words for the person, unless vJournal can
    keep this file."""
    ext = posixpath.splitext(name.lower())[1]
    if ext == ".heic":
        raise ValidationError("vJournal can't take HEIC photos yet. Share it as a JPEG (most phones do that when sharing).")
    if ext not in _MAGIC:
        raise ValidationError("vJournal keeps images (PNG, JPEG, GIF, WebP) and PDFs. That file isn't one.")
    if len(data) > MAX_BYTES:
        raise ValidationError(f"That file is bigger than {MAX_BYTES // 1024 // 1024} MB.")
    if not data:
        raise ValidationError("That file is empty.")
    if not data.startswith(_MAGIC[ext]) or (ext == ".webp" and data[8:12] != b"WEBP"):
        raise ValidationError(f"That file doesn't look like a {ext[1:].upper()}.")


def file_name(name: str, *, now=None) -> str:
    """A name worth keeping: the one it came with, cleaned the way vJournal
    cleans names, or "Photo 2026-11-13 0930.jpg" for "image.jpg"."""
    stem, ext = posixpath.splitext(posixpath.basename((name or "").replace("\\", "/")))
    ext = ext.lower().replace(".jpeg", ".jpg")
    stem = clean_name(stem.strip()) if stem.strip() else ""
    if not stem or stem.casefold() in _GENERIC:
        when = timezone.localtime(now or timezone.now())
        stem = f"{'File' if ext == '.pdf' else 'Photo'} {when:%Y-%m-%d %H%M}"
    candidate = stem[:200] + ext
    try:
        validate_name(candidate)
    except ValidationError:
        candidate = f"Photo {timezone.localtime(now or timezone.now()):%Y-%m-%d %H%M}{ext}"
    return candidate


def add_file(user, name: str, data: bytes) -> File:
    """Keep a file the person uploaded: location out, a free name, at the
    top level (names are unique per person; folders are for sharing)."""
    check(name, data)
    try:
        data = exif.strip_location(data)
    except exif.BadImage:
        raise ValidationError("That image is damaged and can't be read.") from None
    return notes.create_file(user, None, file_name(name), data, author=user, ops=[UPLOAD_OP])


def embed(file: File) -> str:
    return f"![[{file.name}]]"


def attach(user, name: str, data: bytes, *, note: File | None = None, today: bool = False) -> tuple[File, File | None]:
    """add_file, then embed it at the end of `note`, or of today's note.
    Returns the file and the note it went into, if any."""
    with sync_atomic():
        file = add_file(user, name, data)
        target = note
        if today:
            target, _ = daily.daily_note(user)
        if target is not None:
            editing.append_to_note(user, target.id, embed(file))
            target = File.objects.get(pk=target.pk)
    return file, target
