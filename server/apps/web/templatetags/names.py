"""Template filters for names people read."""

from django import template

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
