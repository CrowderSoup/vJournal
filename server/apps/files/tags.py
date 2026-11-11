"""Tags stored in vJournal, for files that can't hold their own.

A note's tags are in its text and apps.files.notes rebuilds them on every
write, so a note never has a tag only the database knows about: the native
app's copy, an export and the note itself agree. An image or a PDF has
nowhere to write a tag, so its tags are stored rows (Tag.stored).

Only attachments take stored tags. Lists may later, once it's decided
whether they hold tags in their frontmatter instead (vTodo #365).

retag() adds and removes tags in a note's own text, for when vJournal tags
a note itself (a folder's files leaving it, a note made from a template).
"""

from __future__ import annotations

import re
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


# --- a note's frontmatter tags ----------------------------------------------------

_TAGS_KEY = re.compile(r"(?i)(tags|tag)\s*:")


def retag(text: str, *, add: Iterable[str] = (), remove: Iterable[str] = ()) -> str:
    """The note's text with tags added to, or removed from, its frontmatter
    `tags:`. Added tags it already has, anywhere, are left alone. The
    `tags:` key is rewritten as a block list; the rest of the text is
    untouched. A tag removed from the frontmatter is also taken out of the
    body where it's written as a #tag. Frontmatter this can't read safely
    gets added tags at the end of the body instead."""
    gone = {notefmt.tag_key(n) for n in remove}
    block, _ = notefmt.split_frontmatter(text)
    parsed = notefmt.parse(text)
    have = {notefmt.tag_key(t.name) for t in parsed.tags}
    added = [n for key, n in _names(add).items() if key not in have and key not in gone]
    if gone:
        text = _remove_body_tags(text, gone)
        block, _ = notefmt.split_frontmatter(text)
    if block is None:
        if not added:
            return text
        return "---\ntags:\n" + "".join(f"  - {n}\n" for n in added) + "---\n" + text
    frontmatter, valid = notefmt.parse_frontmatter(block)
    if not valid:
        if not added:
            return text
        return text.rstrip("\n") + "\n\n" + " ".join(f"#{n}" for n in added) + "\n"
    listed = notefmt.frontmatter_tags(frontmatter)
    current = [n for n in listed if notefmt.tag_key(n) not in gone]
    if not added and len(current) == len(listed):
        return text
    wanted = current + added
    lines = block.splitlines(keepends=True)
    at = next((i for i, line in enumerate(lines) if _TAGS_KEY.match(line)), None)
    if at is None:
        if not added:
            return text
        at = end = len(lines)
    else:
        end = at + 1
        while end < len(lines) and lines[end].strip() and lines[end][0] in " \t-":
            end += 1
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    new = ["tags:\n", *(f"  - {n}\n" for n in wanted)] if wanted else []
    kept = "".join(lines[:at] + new + lines[end:])
    start = text.index("\n") + 1  # after the opening ---
    if not kept.strip():
        # Nothing left in the frontmatter: drop the block.
        _, body_start = notefmt.split_frontmatter(text)
        return text[body_start:]
    return text[:start] + kept + text[start + len(block) :]


def _remove_body_tags(text: str, keys: set) -> str:
    for name, start, end in reversed(notefmt.body_tags(text)):
        if notefmt.tag_key(name) in keys:
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", end)
            line_end = len(text) if line_end == -1 else line_end + 1
            if not (text[line_start:start] + text[end:line_end]).strip():
                start, end = line_start, line_end  # the tag was the whole line
            elif end < len(text) and text[end] == " ":
                end += 1  # so "a #template b" doesn't leave two spaces
            text = text[:start] + text[end:]
    return text
