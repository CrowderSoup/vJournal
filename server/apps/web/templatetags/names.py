"""Template filters for names people read."""

import datetime

from django import template
from django.utils import timezone
from django.utils.formats import date_format

from apps.files.syncjournal import list_titles

register = template.Library()


@register.filter
def stripsuffix(value, suffix: str) -> str:
    """Drop a file suffix, and only the suffix.

    Django's `cut` removes every occurrence, so a list named "Q3.list"
    (stored as Q3.list.list) would show up as "Q3".
    """
    text = "" if value is None else str(value)
    if suffix and text.lower().endswith(str(suffix).lower()):
        return text[: -len(suffix)]
    return text


@register.filter
def list_title(file) -> str:
    """What a list is called: its title, not its file name."""
    return list_titles([file])[file.pk]


@register.filter
def changed(value, mid=False) -> str:
    """When something last changed, short: "Today", "Yesterday", "Nov 6",
    or "Nov 6, 2025" for another year. vTodo says dates the same way
    (apps/tasks/templatetags/dates.py there).

    `changed:"mid"` is for the middle of a sentence ("Edited today")."""
    if not value:
        return ""
    day = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    today = timezone.localdate()
    if day == today:
        return "today" if mid else "Today"
    if day == today - datetime.timedelta(days=1):
        return "yesterday" if mid else "Yesterday"
    return date_format(day, "M j" if day.year == today.year else "M j, Y")
