"""Notes: Obsidian-flavoured Markdown, read but never rewritten.

parse() reports what a note holds (frontmatter, [[wikilinks]] and
![[embeds]], #tags) for the index in Postgres. It never changes the text.
The stored object is the bytes from the vault, so callouts, Dataview
blocks, and anything else this module doesn't understand survive untouched.

What counts, following Obsidian:

- Frontmatter: a block that opens on the very first line with --- and
  closes with a line of ---. Read with a small YAML subset (key: value,
  quoted strings, [flow, lists], block lists, nested maps, | and > blocks),
  which covers Obsidian's properties. Lines outside the subset mark the
  frontmatter as not fully read (frontmatter_valid=False). Nothing is lost:
  the text is untouched.
- Links: [[Note]], [[Note|alias]], [[Note#Heading]], [[Note#^block]],
  [[#Heading]] (same note), ![[embed.png]], and [[Note\\|alias]] (the
  escaped pipe used inside tables). Links in frontmatter values count too,
  as in Obsidian.
- Tags: #tag and #nested/tag in the body, at the start of a line or after
  whitespace, with at least one non-digit (#1984 isn't a tag). Plus `tags:`
  (or `tag:`) in the frontmatter, as a list or a comma/space-separated
  string, with or without the #.
- Nothing inside code counts: fenced blocks (``` or ~~~, also indented or
  inside > quotes and callouts) and `inline code`.

Pure: no database, no storage. apps.files.notes stores what this finds.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

# Bump when parse() would find something different in the same text, or
# when what apps.files.notes.index_note stores changes. The next import (or
# manage.py reindex_notes) then re-indexes every note, without writing
# revisions. 2: the full-text search vector. 3: chunks for semantic search.
# 4: short sections merged into their neighbours' chunks.
PARSER_VERSION = 4

_BOM = "﻿"
_DELIMITER = re.compile(r"---[ \t]*")
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
# A # at the start of a line or after whitespace, then anything up to
# whitespace or punctuation other than _ - /.
_TAG = re.compile(r"(?<!\S)#([^\s!\"#$%&'()*+,.:;<=>?@\[\\\]^`{|}~]+)")
_FENCE_PREFIX = r"(?:[ \t]*>)*[ \t]*"  # indentation, > quotes and callouts
_FENCE_OPEN = re.compile(rf"^{_FENCE_PREFIX}(`{{3,}}|~{{3,}})(.*)$")
_BACKTICKS = re.compile(r"`+")
_BLANK_LINE = re.compile(r"\n[ \t>]*(?=\n)")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?\S)[ \t#]*$", re.MULTILINE)


@dataclass(frozen=True)
class WikiLink:
    target: str  # as written, without #subpath or |alias; "" for [[#Heading]]
    subpath: str  # after the first #: "Heading", "Heading#Sub", or "^blockid"
    alias: str
    embed: bool
    position: int  # character offset of the [[ (or ![[) in the text


@dataclass
class TagRef:
    name: str  # as first written, without the #
    in_frontmatter: bool = False
    in_body: bool = False

    @property
    def key(self) -> str:
        return tag_key(self.name)


@dataclass
class ParsedNote:
    frontmatter: dict = field(default_factory=dict)
    frontmatter_valid: bool = True
    body_start: int = 0  # offset of the first character after the frontmatter
    links: list[WikiLink] = field(default_factory=list)
    tags: list[TagRef] = field(default_factory=list)


@dataclass(frozen=True)
class Heading:
    level: int  # 1 for #, 6 for ######
    text: str
    start: int  # offset of the line's first #
    end: int  # offset of the end of the line


def tag_key(name: str) -> str:
    return name.casefold()


def clean_tag(name: str) -> str | None:
    """A tag name as a #tag in a note's body would be read, without the #,
    or None if it isn't one ("#Health/Cardio" -> "Health/Cardio")."""
    name = (name or "").strip().removeprefix("#").rstrip("/")
    m = _TAG.fullmatch("#" + name)
    if m is None or name.isdigit():
        return None
    return name


def parse(text: str) -> ParsedNote:
    block, body_start = split_frontmatter(text)
    note = ParsedNote(body_start=body_start)
    if block is not None:
        note.frontmatter, note.frontmatter_valid = parse_frontmatter(block)

    # Code doesn't count, in the body. Offsets stay put: masking swaps
    # characters for spaces, never removes them.
    masked = _mask_code(text, body_start)
    for m in _WIKILINK.finditer(masked):
        link = _wikilink(m)
        if link is not None:
            note.links.append(link)

    # Tags: frontmatter first, then the body with links blanked out, so the
    # # in [[Note#Heading]] isn't read as a tag.
    tags: dict[str, TagRef] = {}
    for name in frontmatter_tags(note.frontmatter):
        tags.setdefault(tag_key(name), TagRef(name)).in_frontmatter = True
    for name, _, _ in _body_tags(text, masked, body_start):
        tags.setdefault(tag_key(name), TagRef(name)).in_body = True
    note.tags = list(tags.values())
    return note


def body_tags(text: str) -> list[tuple[str, int, int]]:
    """(name, start, end) of each #tag in the body, the # included."""
    _, body_start = split_frontmatter(text)
    return _body_tags(text, _mask_code(text, body_start), body_start)


def _body_tags(text: str, masked: str, body_start: int) -> list[tuple[str, int, int]]:
    hidden = [(0, max(body_start, 1 if text.startswith(_BOM) else 0))]
    hidden += [(m.start(), m.end()) for m in _WIKILINK.finditer(masked)]
    body = _blank(masked, hidden)
    found = []
    for m in _TAG.finditer(body):
        name = m.group(1).rstrip("/")
        if name and not name.isdigit():
            found.append((name, m.start(), m.end()))
    return found


def headings(text: str, start: int = 0) -> list[Heading]:
    """The ATX headings (# to ######) at or after `start`, outside code."""
    masked = _mask_code(text, start)
    return [
        Heading(len(m.group(1)), text[m.start(2) : m.end(2)], m.start(), m.end())
        for m in _HEADING.finditer(masked, start)
    ]


def split_frontmatter(text: str) -> tuple[str | None, int]:
    """The frontmatter's text (without the --- lines) and the offset where
    the body starts. (None, 0) when there is no closed frontmatter block."""
    lines = _lines(text, 1 if text.startswith(_BOM) else 0)
    first = next(lines, None)
    if first is None or not _DELIMITER.fullmatch(first[0]):
        return None, 0
    block_start = first[2]
    for line, start, after in lines:
        if _DELIMITER.fullmatch(line):
            return text[block_start:start], after
    return None, 0


def frontmatter_tags(frontmatter: dict) -> list[str]:
    names = []
    for key, value in frontmatter.items():
        if str(key).casefold() not in ("tags", "tag"):
            continue
        for item in value if isinstance(value, list) else [value]:
            if item is None or isinstance(item, (list, dict)):
                continue
            for part in re.split(r"[,\s]+", str(item)):
                part = part.strip().lstrip("#").rstrip("/")
                if part:
                    names.append(part)
    return names


# --- links ----------------------------------------------------------------------


def _wikilink(m: re.Match) -> WikiLink | None:
    inner = m.group(2)
    alias = ""
    bar = inner.find("|")
    if bar != -1:
        target, alias = inner[:bar], inner[bar + 1 :]
        if target.endswith("\\"):  # [[Note\|alias]] inside a table
            target = target[:-1]
    else:
        target = inner
    path, _, subpath = target.partition("#")
    path, subpath = path.strip(), subpath.strip()
    if not path and not subpath:
        return None
    return WikiLink(target=path, subpath=subpath, alias=alias.strip(), embed=m.group(1) == "!", position=m.start())


# --- code -----------------------------------------------------------------------


def _mask_code(text: str, start: int) -> str:
    """The text with fenced code blocks and inline code at or after `start`
    replaced by spaces (newlines kept), so offsets still line up."""
    spans: list[tuple[int, int]] = []
    prose: list[tuple[int, int]] = []
    segment = start
    fence: tuple[str, int, int] | None = None  # (char, length, start offset)
    for line, line_start, after in _lines(text, start):
        if fence is None:
            m = _FENCE_OPEN.match(line)
            # A backtick fence's info string can't contain a backtick:
            # ```js``` on one line is inline code, not a fence.
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                prose.append((segment, line_start))
                fence = (m.group(1)[0], len(m.group(1)), line_start)
        elif re.fullmatch(rf"{_FENCE_PREFIX}{re.escape(fence[0])}{{{fence[1]},}}[ \t]*", line):
            spans.append((fence[2], after))
            fence = None
            segment = after
    if fence is not None:  # unclosed: runs to the end, as in CommonMark
        spans.append((fence[2], len(text)))
    else:
        prose.append((segment, len(text)))

    for a, b in prose:
        for pa, pb in _paragraphs(text, a, b):
            spans += _inline_code(text, pa, pb)
    return _blank(text, spans)


def _paragraphs(text: str, a: int, b: int):
    """Inline code never crosses a blank line."""
    pos = a
    for m in _BLANK_LINE.finditer(text, a, b):
        yield pos, m.start()
        pos = m.end()
    yield pos, b


def _inline_code(text: str, a: int, b: int) -> list[tuple[int, int]]:
    """A run of n backticks opens code that the next run of exactly n closes.
    A run with no partner is just backticks."""
    spans = []
    pos = a
    while (m := _BACKTICKS.search(text, pos, b)) is not None:
        n = len(m.group())
        close = re.compile(rf"(?<!`)`{{{n}}}(?!`)").search(text, m.end(), b)
        if close is None:
            pos = m.end()
            continue
        spans.append((m.start(), close.end()))
        pos = close.end()
    return spans


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    """Spaces over every span, newlines kept. Same length as the input."""
    if not spans:
        return text
    chars = list(text)
    for a, b in spans:
        for i in range(a, b):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


def _lines(text: str, pos: int = 0):
    """(line without its line ending, start offset, offset after the line).
    Splits on \\n only; str.splitlines would also split on characters
    Markdown treats as text."""
    end_of_text = len(text)
    while pos < end_of_text:
        newline = text.find("\n", pos)
        end = end_of_text if newline == -1 else newline
        after = end_of_text if newline == -1 else newline + 1
        yield text[pos:end].removesuffix("\r"), pos, after
        pos = after


# --- frontmatter (a YAML subset) ------------------------------------------------

_KEY = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[^\s#'"][^\n]*?)[ \t]*:(?:[ \t]+(?P<value>.*))?$""")
_BLOCK_SCALAR = re.compile(r"([|>])([-+]?)\d?[-+]?(?:[ \t]+#.*)?")
_INT = re.compile(r"[-+]?(?:0|[1-9][0-9]*)")
_FLOAT = re.compile(r"[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")


class _Reader:
    def __init__(self):
        self.valid = True

    def invalid(self):
        self.valid = False


def parse_frontmatter(block: str) -> tuple[dict, bool]:
    """(the data, whether every line was understood). Never raises: odd
    frontmatter is reported as not valid, never as an error."""
    reader = _Reader()
    try:
        data = _mapping([line.removesuffix("\r") for line in block.split("\n")], reader)
    except Exception:  # noqa: BLE001 - a note's YAML must never break an import
        return {}, False
    return data, reader.valid


def _is_item(line: str) -> bool:
    return line == "-" or line.startswith("- ")


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def frontmatter_keys(block: str) -> list[tuple[str, int, int]]:
    """(key, first line, line after its value) for each top-level key, as
    parse_frontmatter reads them, in lines of block.split("\\n"). What
    rewrites one key's value (tags.retag) replaces exactly these lines."""
    lines = [line.removesuffix("\r") for line in block.split("\n")]
    return [(key, start, end) for key, _, _, start, end in _entries(lines, _Reader())]


def _entries(lines: list[str], reader: _Reader):
    """(key, value text, child lines, first line, line after) per top-level key."""
    i = 0
    while i < len(lines):
        line = lines[i]
        start = i
        i += 1
        if not line.strip() or _is_comment(line):
            continue
        m = _KEY.match(line)
        if m is None or line[0] in " \t" or _is_item(line):
            reader.invalid()
            continue
        key = _unquote_key(m.group("key"))
        value = (m.group("value") or "").strip()
        if value.startswith("#"):  # `tags: #idea` is a YAML comment, so no value
            value = ""

        # The lines that belong to this key: indented ones, blank ones, and
        # "- item" lines (YAML lets a list sit at the key's own indent).
        j = i
        while j < len(lines) and (not lines[j].strip() or lines[j][0] in " \t" or _is_item(lines[j])):
            j += 1
        while j > i and not lines[j - 1].strip():
            j -= 1
        yield key, value, lines[i:j], start, j
        i = j


def _mapping(lines: list[str], reader: _Reader) -> dict:
    out: dict = {}
    for key, value, child, _, _ in _entries(lines, reader):
        if header := _BLOCK_SCALAR.fullmatch(value):
            out[key] = _block_scalar(header, child)
        elif value:
            if child:  # a plain or quoted scalar continued on more lines
                value = " ".join([value] + [c.strip() for c in child if c.strip()])
            out[key] = _scalar(value, reader)
        elif child:
            out[key] = _block(child, reader)
        else:
            out[key] = None
    return out


def _block(lines: list[str], reader: _Reader):
    content = [line for line in lines if line.strip() and not _is_comment(line)]
    if not content:
        return None
    indent = min(len(line) - len(line.lstrip(" \t")) for line in content)
    lines = [line[indent:] if line.strip() else "" for line in lines]
    first = next(line for line in lines if line.strip() and not _is_comment(line))
    if _is_item(first):
        return _sequence(lines, reader)
    return _mapping(lines, reader)


def _sequence(lines: list[str], reader: _Reader) -> list:
    items: list[list[str]] = []
    for line in lines:
        if not line.strip() or _is_comment(line):
            continue
        if _is_item(line):
            items.append([line[2:]])
        elif line[0] in " \t" and items:
            items[-1].append(line)
        else:
            reader.invalid()

    out = []
    for head, *rest in items:
        head_text = head.strip()
        if not head_text:  # "-" with the item's content on the lines below
            out.append(_block(rest, reader) if rest else None)
        elif _is_item(head_text) or (
            head_text[:1] not in ("'", '"', "[", "{") and _KEY.match(head_text) and not head_text.startswith("#")
        ):
            # "- - x" or "- key: value": a nested list or map in an item.
            nested = [head_text] + [r[2:] if r.startswith("  ") else r.lstrip() for r in rest]
            out.append(_block(nested, reader))
        elif rest:
            out.append(_scalar(" ".join([head_text] + [r.strip() for r in rest if r.strip()]), reader))
        else:
            out.append(_scalar(head_text, reader))
    return out


def _block_scalar(header: re.Match, lines: list[str]) -> str:
    content = [line for line in lines if line.strip()]
    indent = min((len(line) - len(line.lstrip(" \t")) for line in content), default=0)
    lines = [line[indent:] for line in lines]
    if header.group(1) == "|":
        text = "\n".join(lines)
    else:  # > folds lines into one, blank lines into newlines
        text = "\n".join(" ".join(p.split("\n")) for p in "\n".join(lines).split("\n\n"))
    text = text.rstrip("\n")
    return text if header.group(2) == "-" else text + "\n"


def _scalar(raw: str, reader: _Reader):
    v = raw.strip()
    if not v:
        return None
    if v[0] == '"':
        m = re.match(r'"((?:[^"\\]|\\.)*)"', v)
        if m is None:
            reader.invalid()
            return v
        _after_value(v[m.end() :], reader)
        try:
            return json.loads(f'"{m.group(1)}"')
        except ValueError:
            return m.group(1)
    if v[0] == "'":
        m = re.match(r"'((?:[^']|'')*)'", v)
        if m is None:
            reader.invalid()
            return v
        _after_value(v[m.end() :], reader)
        return m.group(1).replace("''", "'")
    if v[0] in "[{":
        end = _closing_bracket(v)
        if end is None:
            reader.invalid()
            return v
        _after_value(v[end + 1 :], reader)
        parts = [p for p in _split_flow(v[1:end]) if p.strip()]
        if v[0] == "[":
            return [_scalar(p, reader) for p in parts]
        out = {}
        for part in parts:
            m = re.match(r"^\s*(\"[^\"]*\"|'[^']*'|[^:]+?)\s*:(?:\s+(.*))?$", part, re.S)
            if m is None:
                reader.invalid()
                continue
            out[_unquote_key(m.group(1))] = _scalar(m.group(2) or "", reader)
        return out

    v = re.split(r"[ \t]#", v, maxsplit=1)[0].rstrip()
    if v in ("~", "null", "Null", "NULL"):
        return None
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    if _INT.fullmatch(v):
        return int(v)
    if _FLOAT.fullmatch(v):
        return float(v)
    return v


def _after_value(rest: str, reader: _Reader) -> None:
    rest = rest.strip()
    if rest and not rest.startswith("#"):
        reader.invalid()


def _closing_bracket(v: str) -> int | None:
    depth, quote, escaped = 0, None, False
    for i, c in enumerate(v):
        if quote:
            if escaped:
                escaped = False
            elif c == "\\" and quote == '"':
                escaped = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return i
    return None


def _split_flow(inner: str) -> list[str]:
    parts, depth, quote, escaped, start = [], 0, None, False, 0
    for i, c in enumerate(inner):
        if quote:
            if escaped:
                escaped = False
            elif c == "\\" and quote == '"':
                escaped = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(inner[start:i])
            start = i + 1
    parts.append(inner[start:])
    return parts


def _unquote_key(key: str) -> str:
    key = key.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
        return key[1:-1]
    return key
