"""Tags stored in vJournal, for files that can't hold their own.

A note's tags are in its text and apps.files.notes rebuilds them on every
write, so a note never has a tag only the database knows about: the native
app's copy, an export and the note itself agree. An image or a PDF has
nowhere to write a tag, so its tags are stored rows (Tag.stored).

Only attachments and lists take stored tags. A note's tags live in its text.

retag() adds and removes tags in a note's own text, for when vJournal tags
a note itself (a folder's files leaving it, a note made from a template).
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from . import notefmt
from .models import File, Link, Tag
from .syncjournal import _mark, sync_atomic


def _names(names: Iterable[str]) -> dict[str, str]:
    """{key: name}, first spelling wins. Raises on anything that isn't a tag."""
    cleaned: dict[str, str] = {}
    for raw in names:
        name = notefmt.clean_tag(raw)
        if name is None:
            raise ValidationError(f"{raw!r} isn't a tag.")
        cleaned.setdefault(notefmt.tag_key(name), name)
    return cleaned


STORED_KINDS = (File.Kind.ATTACHMENT, File.Kind.LIST)


def _check(file: File) -> None:
    if file.kind not in STORED_KINDS:
        raise ValidationError("Only files and lists have stored tags. A note's tags are in its text.")


def add(file: File, names: Iterable[str]) -> list[str]:
    """Tag an attachment. Returns the keys that weren't stored before.
    Stored tags are part of the file's sync metadata, so the native apps
    see them (apps.files.syncjournal)."""
    _check(file)
    wanted = _names(names)
    with sync_atomic():
        _mark(files=[file.pk])
        return _add(file, wanted)


def _add(file: File, wanted: dict) -> list[str]:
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


def remove(file: File, names: Iterable[str]) -> list[str]:
    """Untag an attachment. Returns the keys that were stored."""
    _check(file)
    wanted = _names(names)
    with sync_atomic():
        _mark(files=[file.pk])
        return _remove(file, wanted)


def _remove(file: File, wanted: dict) -> list[str]:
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


def stored_many(file_ids) -> dict:
    """{file id: [stored tag names, by key]}, for the files that have any."""
    out: dict = {}
    for file_id, name in Tag.objects.filter(file_id__in=file_ids, stored=True).order_by("key").values_list("file_id", "name"):
        out.setdefault(file_id, []).append(name)
    return out


def inherited(file_ids, notes) -> dict:
    """{file id: [tag names]} that attachments get from the notes that embed
    them (![[photo.png]]), so a photo in a #trip note is a #trip photo
    without tagging it. Only from `notes` (ids): the notes the person
    can open, so a private note's tags don't leak through a shared photo."""
    embedding: dict = {}
    for target, source in Link.objects.filter(target_id__in=file_ids, embed=True, source_id__in=notes).values_list(
        "target_id", "source_id"
    ):
        embedding.setdefault(source, set()).add(target)
    out: dict = {}
    for source, name, key in (
        Tag.objects.filter(file_id__in=embedding).filter(Q(in_frontmatter=True) | Q(in_body=True)).order_by("key").values_list("file_id", "name", "key")
    ):
        for target in embedding[source]:
            names = out.setdefault(target, {})
            names.setdefault(key, name)
    return {target: list(names.values()) for target, names in out.items()}


def file_tags(file_ids, notes) -> dict:
    """{file id: [tag names]}: an attachment's stored tags, then the ones it
    gets from the notes (ids, those the person can open) that embed it."""
    stored_tags = stored_many(file_ids)
    from_notes = inherited(file_ids, notes)
    out = {}
    for file_id in set(stored_tags) | set(from_notes):
        names = {notefmt.tag_key(n): n for n in stored_tags.get(file_id, [])}
        for name in from_notes.get(file_id, []):
            names.setdefault(notefmt.tag_key(name), name)
        out[file_id] = list(names.values())
    return out


# --- a note's frontmatter tags ----------------------------------------------------

def _tags_key(key: str) -> bool:
    return key.casefold() in ("tags", "tag")


def _yaml_item(name: str) -> str:
    """`name` as a block-list item that reads back as exactly that string:
    plain when it can be, else double-quoted ("true", "-", "-1")."""
    reader = notefmt._Reader()
    plain = notefmt._sequence([f"- {name}"], reader)
    if reader.valid and plain == [name] and not name.startswith("#"):
        return name
    return json.dumps(name, ensure_ascii=False)


def _remove_key(name: str) -> str:
    """The key of a tag being removed. Not clean_tag: a frontmatter tag can
    hold what a #tag can't ("v1.0"), and it must still come out."""
    name = name.strip().removeprefix("#").rstrip("/")
    return notefmt.tag_key(name)


def retag(text: str, *, add: Iterable[str] = (), remove: Iterable[str] = ()) -> str:
    """The note's text with tags added to, or removed from, its frontmatter
    `tags:`. Added tags it already has, anywhere, are left alone. Every
    top-level `tags:` and `tag:` key (as parse_frontmatter reads them) is
    replaced by one `tags:` block list where the first one was; the rest
    of the text is untouched. A tag removed from the frontmatter is also
    taken out of the body where it's written as a #tag. Frontmatter this
    can't read safely gets added tags at the end of the body instead."""
    gone = {_remove_key(n) for n in remove}
    block, _ = notefmt.split_frontmatter(text)
    parsed = notefmt.parse(text)
    have = {notefmt.tag_key(t.name) for t in parsed.tags}
    added = [n for key, n in _names(add).items() if key not in have and key not in gone]
    if gone:
        text = _remove_body_tags(text, gone)
        block, _ = notefmt.split_frontmatter(text)
    # New lines end the way the note's first line does; a BOM stays first.
    eol = "\r\n" if text.split("\n", 1)[0].endswith("\r") and "\n" in text else "\n"
    bom = notefmt._BOM if text.startswith(notefmt._BOM) else ""
    if block is None:
        if not added:
            return text
        lines = ["---", "tags:", *(f"  - {_yaml_item(n)}" for n in added), "---"]
        return bom + "".join(line + eol for line in lines) + text[len(bom) :]
    frontmatter, valid = notefmt.parse_frontmatter(block)
    if not valid:
        if not added:
            return text
        return text.rstrip("\r\n") + eol + eol + " ".join(f"#{n}" for n in added) + eol
    listed = notefmt.frontmatter_tags(frontmatter)
    current = [n for n in listed if notefmt.tag_key(n) not in gone]
    if not added and len(current) == len(listed):
        return text
    wanted = current + added
    # Lines split on \n only, like notefmt; the block ends with one, so the
    # last piece is empty.
    rows = block.split("\n")
    if rows[-1] == "":
        rows.pop()
    spans = [(s, e) for key, s, e in notefmt.frontmatter_keys(block) if _tags_key(key)]
    if not spans:
        if not added:
            return text
        at = len(rows)
    else:
        at = spans[0][0]
    dropped = {i for s, e in spans for i in range(s, e)}
    cr = eol[:-1]  # rows split on \n keep their \r
    new = [f"tags:{cr}", *(f"  - {_yaml_item(n)}{cr}" for n in wanted)] if wanted else []
    rows = rows[:at] + new + [row for i, row in enumerate(rows) if i >= at and i not in dropped]
    kept = "".join(row + "\n" for row in rows)
    start = text.index("\n") + 1  # after the opening ---
    if not kept.strip():
        # Nothing left in the frontmatter: drop the block.
        _, body_start = notefmt.split_frontmatter(text)
        return bom + text[body_start:]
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
