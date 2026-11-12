"""Template filters for names people read."""

import datetime

from django import template
from django.utils import timezone
from django.utils.formats import date_format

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
def changed(value) -> str:
    """When something last changed, short: "Today", "Yesterday", "Nov 6",
    or "Nov 6, 2025" for another year."""
    if not value:
        return ""
    day = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    today = timezone.localdate()
    if day == today:
        return "Today"
    if day == today - datetime.timedelta(days=1):
        return "Yesterday"
    return date_format(day, "M j" if day.year == today.year else "M j, Y")
