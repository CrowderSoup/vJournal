"""The home screen's pins: what someone keeps a tap away.

A pin is "today", which always means today's daily note (made when it's
opened, as /today makes it), or the id of a note or list they can open,
their own or one shared with them. Pins are kept in order on the user
(User.pins) and shown in that order, on the web and in the native app
(GET/PUT api/pins). Nothing else is shown: no pins, no tiles.

A pin on a file they can't open any more (deleted, unshared) is left out
when pins are read, not forgotten: restore the note, or share it again,
and the pin is back. It goes for good the next time the pins are saved.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from . import permissions
from .models import File, NoteMeta
from .notes import note_title
from .syncjournal import list_titles

TODAY = "today"
MAX_PINS = 50
PINNABLE = (File.Kind.NOTE, File.Kind.LIST)


@dataclass(frozen=True)
class Pin:
    key: str  # TODAY or the file's id
    kind: str  # TODAY, "note" or "list"
    title: str
    file: File | None = None


def keys(user) -> list[str]:
    """The pins they can open now, in order: "today" and file ids."""
    return [pin.key for pin in resolve(user)]


def resolve(user) -> list[Pin]:
    """Their pins, with the files they name, in order."""
    stored = _stored(user)
    ids = [key for key in stored if key != TODAY]
    files = {
        str(f.pk): f
        for f in File.objects.filter(pk__in=ids, kind__in=PINNABLE, deleted_at__isnull=True).select_related(
            "owner", "folder"
        )
    }
    titles = dict(NoteMeta.objects.filter(file_id__in=files.keys()).values_list("file_id", "frontmatter"))
    lists = list_titles(f for f in files.values() if f.kind == File.Kind.LIST)
    pins = []
    for key in stored:
        if key == TODAY:
            pins.append(Pin(TODAY, TODAY, "Today's note"))
            continue
        file = files.get(key)
        if file is None or not permissions.can_read(user, file):
            continue
        if file.kind == File.Kind.LIST:
            title = lists[file.pk]
        else:
            title = note_title(file, titles.get(file.pk) or {})
        pins.append(Pin(key, file.kind, title, file))
    return pins


def clean(user, raw) -> list[str]:
    """Pins as sent (a list of "today" and file ids) made ready to keep:
    duplicates and files they can't open dropped. Anything that isn't
    "today" or an id is a ValidationError."""
    if not isinstance(raw, list) or len(raw) > MAX_PINS:
        raise ValidationError(f"Pins are a list of at most {MAX_PINS}.")
    wanted = []
    for key in raw:
        if not isinstance(key, str):
            raise ValidationError("A pin is “today” or a file's id.")
        if key != TODAY:
            try:
                key = str(uuid.UUID(key))
            except ValueError:
                raise ValidationError("A pin is “today” or a file's id.") from None
        if key not in wanted:
            wanted.append(key)
    files = {
        str(f.pk): f
        for f in File.objects.filter(
            pk__in=[k for k in wanted if k != TODAY], kind__in=PINNABLE, deleted_at__isnull=True
        )
    }
    return [k for k in wanted if k == TODAY or (k in files and permissions.can_read(user, files[k]))]


def set_pins(user, raw) -> list[str]:
    """Replace their pins. Returns what was kept."""
    pins = clean(user, raw)
    get_user_model().objects.filter(pk=user.pk).update(pins=pins)
    user.pins = pins
    return pins


def is_pinned(user, key) -> bool:
    return str(key) in _stored(user)


def pin(user, key) -> None:
    """Pin "today" or a file they can open, at the end. Pinning what's
    already pinned changes nothing."""
    key = str(key)
    with transaction.atomic():
        stored = _locked(user)
        if key not in stored:
            set_pins(user, [*stored, key])


def unpin(user, key) -> None:
    key = str(key)
    with transaction.atomic():
        stored = _locked(user)
        if key in stored:
            pins = [k for k in stored if k != key]
            get_user_model().objects.filter(pk=user.pk).update(pins=pins)
            user.pins = pins


def _stored(user) -> list[str]:
    pins = user.pins
    return [p for p in pins if isinstance(p, str)] if isinstance(pins, list) else []


def _locked(user) -> list[str]:
    """Their pins as stored now, with the row locked for a read-change-write."""
    fresh = get_user_model().objects.select_for_update().only("pins").get(pk=user.pk)
    user.pins = fresh.pins
    return _stored(user)
