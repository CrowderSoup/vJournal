"""Tags stored in vJournal, for files that can't hold their own.

A note's tags are in its text and apps.files.notes rebuilds them on every
write, so a note never has a tag only the database knows about: the native
app's copy, an export and the note itself agree. An image or a PDF has
nowhere to write a tag, so its tags are stored rows (Tag.stored).

Only attachments take stored tags. Lists may later, once it's decided
whether they hold tags in their frontmatter instead (vTodo #365).
"""

from __future__ import annotations

from collections.abc import Iterable

from django.core.exceptions import ValidationError
from django.db import transaction

from . import notefmt
from .models import File, Tag


def _names(names: Iterable[str]) -> dict[str, str]:
    """{key: name}, first spelling wins. Raises on anything that isn't a tag."""
    cleaned: dict[str, str] = {}
    for raw in names:
        name = notefmt.clean_tag(raw)
        if name is None:
            raise ValidationError(f"{raw!r} isn't a tag.")
        cleaned.setdefault(notefmt.tag_key(name), name)
    return cleaned


def _check(file: File) -> None:
    if file.kind != File.Kind.ATTACHMENT:
        raise ValidationError("Only files like images and PDFs have stored tags. A note's tags are in its text.")


@transaction.atomic
def add(file: File, names: Iterable[str]) -> list[str]:
    """Tag an attachment. Returns the keys that weren't stored before."""
    _check(file)
    wanted = _names(names)
    existing = {t.key: t for t in Tag.objects.filter(file=file, key__in=wanted)}
    added = []
    for key, name in wanted.items():
        tag = existing.get(key)
        if tag is None:
            Tag.objects.create(file=file, name=name, key=key, stored=True)
        elif not tag.stored:
            tag.stored = True
            tag.save(update_fields=["stored"])
        else:
            continue
        added.append(key)
    return added


@transaction.atomic
def remove(file: File, names: Iterable[str]) -> list[str]:
    """Untag an attachment. Returns the keys that were stored."""
    _check(file)
    wanted = _names(names)
    removed = []
    for tag in Tag.objects.filter(file=file, key__in=wanted, stored=True):
        if tag.in_frontmatter or tag.in_body:
            tag.stored = False
            tag.save(update_fields=["stored"])
        else:
            tag.delete()
        removed.append(tag.key)
    return removed


def stored(file: File) -> list[str]:
    return list(Tag.objects.filter(file=file, stored=True).order_by("key").values_list("name", flat=True))
