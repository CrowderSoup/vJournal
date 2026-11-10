"""Daily notes and templates, the way Obsidian's core plugins make them.

A daily note lives at DAILY_NOTES_FOLDER/<date in DAILY_NOTES_FORMAT>.md
(Daily/2026/11/07.md) and starts as a copy of DAILY_NOTES_TEMPLATE. Templates
are notes under TEMPLATES_FOLDER, filled in the way the core Templates plugin
fills them:

- {{title}}: the new note's name, without .md;
- {{date}} and {{time}}: now, as YYYY-MM-DD and HH:mm;
- {{date:FORMAT}} and {{time:FORMAT}}: now, in a moment.js format
  ("dddd [the] Do" is "Saturday the 7th").

Anything else in the template (Templater's <% %>, Dataview) is copied as
written. Dates are in TIME_ZONE.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

import posixpath
import re
from datetime import date, datetime, time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from . import editing, permissions, sharing
from .models import File
from .notes import NOTE_SUFFIX, LinkResolver
from .storage import get_store

_PLACEHOLDER = re.compile(r"\{\{\s*(title|date|time)\s*(?::([^}]*))?\}\}", re.IGNORECASE)
_MOMENT = re.compile(r"\[([^\]]*)\]|YYYY|YY|MMMM|MMM|MM|Mo|M|DDDD|Do|DD|D|dddd|ddd|dd|d|HH|H|hh|h|mm|m|ss|s|A|a|ZZ|Z")


def format_moment(value: datetime, fmt: str) -> str:
    """A date or time in a moment.js format string."""

    def token(match: re.Match) -> str:
        if match.group(1) is not None:
            return match.group(1)  # [literal]
        t = match.group(0)
        hour12 = value.hour % 12 or 12
        return {
            "YYYY": f"{value.year:04d}",
            "YY": f"{value.year % 100:02d}",
            "MMMM": value.strftime("%B"),
            "MMM": value.strftime("%b"),
            "MM": f"{value.month:02d}",
            "Mo": _ordinal(value.month),
            "M": str(value.month),
            "DDDD": f"{value.timetuple().tm_yday:03d}",
            "Do": _ordinal(value.day),
            "DD": f"{value.day:02d}",
            "D": str(value.day),
            "dddd": value.strftime("%A"),
            "ddd": value.strftime("%a"),
            "dd": value.strftime("%a")[:2],
            "d": str(value.isoweekday() % 7),
            "HH": f"{value.hour:02d}",
            "H": str(value.hour),
            "hh": f"{hour12:02d}",
            "h": str(hour12),
            "mm": f"{value.minute:02d}",
            "m": str(value.minute),
            "ss": f"{value.second:02d}",
            "s": str(value.second),
            "A": "AM" if value.hour < 12 else "PM",
            "a": "am" if value.hour < 12 else "pm",
            "ZZ": value.strftime("%z"),
            "Z": value.strftime("%z")[:3] + ":" + value.strftime("%z")[3:] if value.tzinfo else "",
        }[t]

    return _MOMENT.sub(token, fmt)


def render(template: str, *, title: str, now: datetime | None = None) -> str:
    now = now or timezone.localtime()

    def fill(match: re.Match) -> str:
        kind, fmt = match.group(1).lower(), match.group(2)
        if kind == "title":
            return title
        return format_moment(now, fmt.strip() if fmt else ("YYYY-MM-DD" if kind == "date" else "HH:mm"))

    return _PLACEHOLDER.sub(fill, template)


def daily_path(day: date) -> str:
    moment = datetime.combine(day, time(), tzinfo=timezone.get_current_timezone())
    name = format_moment(moment, settings.DAILY_NOTES_FORMAT).strip("/")
    folder = settings.DAILY_NOTES_FOLDER.strip("/")
    return (f"{folder}/{name}" if folder else name) + NOTE_SUFFIX


def find_daily(user, day: date) -> File | None:
    """This person's own daily note for `day`, if there is one."""
    wanted = daily_path(day).lower()
    for entry in sharing.visible_files(user, kinds=(File.Kind.NOTE,)):
        if entry.role == permissions.OWNER and entry.path.lower() == wanted:
            return entry.file
    return None


def daily_note(user, day: date | None = None) -> tuple[File, bool]:
    """(the daily note, whether it was just made). Made from the daily
    template when it doesn't exist yet, or empty if there's no template."""
    day = day or timezone.localdate()
    if (found := find_daily(user, day)) is not None:
        return found, False
    path = daily_path(day)
    now = timezone.localtime()
    moment = now if day == now.date() else datetime.combine(day, time(9), tzinfo=now.tzinfo)
    template = _template_text(user, settings.DAILY_NOTES_TEMPLATE)
    text = render(template, title=_title(path), now=moment) if template is not None else ""
    return editing.create_note(user, path, text).file, True


def create_from_template(user, template: str, path: str) -> editing.NoteState:
    """A new note at `path`, filled from a template ("project", or
    "_Templates/project")."""
    text = _template_text(user, template)
    if text is None:
        raise ValidationError(f"No template named {template!r} in {settings.TEMPLATES_FOLDER}/.")
    return editing.create_note(user, path, render(text, title=_title(editing.note_name(path))))


def templates(user) -> list[str]:
    """The names of this person's templates."""
    folder = settings.TEMPLATES_FOLDER.strip("/") + "/"
    return sorted(
        posixpath.basename(entry.path)[: -len(NOTE_SUFFIX)]
        for entry in sharing.visible_files(user, kinds=(File.Kind.NOTE,))
        if entry.role == permissions.OWNER and entry.path.startswith(folder)
    )


def _template_text(user, ref: str) -> str | None:
    folder = settings.TEMPLATES_FOLDER.strip("/")
    wanted = ref.strip().strip("/")
    if wanted.lower().endswith(NOTE_SUFFIX):
        wanted = wanted[: -len(NOTE_SUFFIX)]
    own = [
        (entry.file, entry.path)
        for entry in sharing.visible_files(user, kinds=(File.Kind.NOTE,))
        if entry.role == permissions.OWNER and entry.path.startswith(folder + "/")
    ]
    resolver = LinkResolver(own)
    file = resolver.resolve(wanted, "") or resolver.resolve(f"{folder}/{wanted}", "")
    if file is None:
        return None
    return get_store().get(file.storage_key).decode("utf-8", errors="replace")


def _title(path: str) -> str:
    name = posixpath.basename(path)
    return name[: -len(NOTE_SUFFIX)] if name.lower().endswith(NOTE_SUFFIX) else name


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
