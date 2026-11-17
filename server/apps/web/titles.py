"""Titles people read, for notes whose names are machine-ish."""

from __future__ import annotations

import datetime
import re

from django.utils import timezone

# A daily note: Daily/2026/11/06.md or Daily/2026-11-06.md.
DATED = re.compile(r"(?:^|/)(\d{4})/(\d{2})/(\d{2})\.md$|(?:^|/)(\d{4})-(\d{2})-(\d{2})\.md$")


def display_title(path: str, title: str) -> str:
    """A daily note's title as a date ("Friday, Nov 6"), when its title is
    just its file name. Everything else keeps its title."""
    m = DATED.search(path)
    if not m:
        return title
    year, month, day = (int(g) for g in (m.group(1, 2, 3) if m.group(1) else m.group(4, 5, 6)))
    stem = path.rsplit("/", 1)[-1].removesuffix(".md")
    if title != stem:
        return title
    try:
        date = datetime.date(year, month, day)
    except ValueError:
        return title
    label = f"{date:%A, %b} {date.day}"
    return label if year == timezone.localdate().year else f"{label}, {year}"


def is_hidden(path: str) -> bool:
    """A note or list whose name starts with "_" is left out of what the app
    lists: the sidebar, the Notes, Lists and Shared pages, search and tags.
    It's for files tools keep for themselves. It still opens by its link,
    syncs, and shows to the API and MCP."""
    return path.rsplit("/", 1)[-1].startswith("_")
