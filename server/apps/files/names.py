"""File names are unique per owner, ignoring case, across all their folders.

A note, list or attachment is found by its name ([[Plan]] means one file),
so two of someone's files can't share one. A taken name gets a number
instead of an error: "Plan.md" becomes "Plan 2.md", then "Plan 3.md".
Deleted files don't hold their name, so restoring one can number it too.

Only files: folder names are unique among their siblings, as before.
"""

from __future__ import annotations

import re
import unicodedata

from .models import File

_NUMBERED = re.compile(r"^(.*\S) (\d+)$")
_SUFFIXES = (".md", ".list")


def key(name: str) -> str:
    """What two names have to differ in: case and Unicode form don't count."""
    return unicodedata.normalize("NFC", name).lower()


def is_taken(owner, name: str, *, exclude: File | None = None) -> bool:
    files = File.objects.filter(owner=owner, deleted_at__isnull=True)
    if exclude is not None:
        files = files.exclude(pk=exclude.pk)
    if name.isascii():
        # Only an ASCII name lowercases to an ASCII key; iexact is exact
        # for ASCII everywhere (SQLite's is ASCII-only).
        files = files.filter(name__iexact=name)
    wanted = key(name)
    return any(key(found) == wanted for found in files.values_list("name", flat=True))


def free_name(owner, name: str, *, exclude: File | None = None) -> str:
    """`name`, or the first numbered version of it nobody else of the
    owner's has. `exclude` is the file being named, which doesn't clash
    with itself."""
    name = unicodedata.normalize("NFC", name)
    if not is_taken(owner, name, exclude=exclude):
        return name
    stem, suffix = split(name)
    base, start = stem, 2
    if match := _NUMBERED.match(stem):
        base, start = match.group(1), int(match.group(2)) + 1
    for n in range(start, start + 10_000):
        candidate = f"{base} {n}{suffix}"
        if not is_taken(owner, candidate, exclude=exclude):
            return candidate
    raise ValueError(f"no free name for {name!r}")


def split(name: str) -> tuple[str, str]:
    """("Plan", ".md"), ("photo", ".jpg"), ("README", "")."""
    lower = name.lower()
    for suffix in _SUFFIXES:
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], name[-len(suffix) :]
    stem, dot, ext = name.rpartition(".")
    if dot and stem:
        return stem, "." + ext
    return name, ""


def restore_name(file: File) -> bool:
    """Before a deleted file comes back: number its name if someone else of
    the owner's took it meanwhile. True if it changed (save "name" too)."""
    name = free_name(file.owner, file.name, exclude=file)
    if name == file.name:
        return False
    file.name = name
    return True
