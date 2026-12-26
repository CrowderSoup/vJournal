"""The `.list` file format: parse, serialize, and per-item edits.

A list is a plain-text file, so it reads fine anywhere and greps cleanly:

    ---
    type: list
    title: Groceries
    ---
    - [ ] Paper towels ^k3m9qa
    ## Produce
    - [ ] Bananas ^a1b2c3
    - [x] Spinach ^c3d4e5

A list can only be a list: frontmatter, then items, optionally grouped under
`## Section` headings. Anything else (prose, other headings, nested items) is
rejected rather than silently kept, so the app can always rewrite the file.
A section stays until someone removes it, with items in it or not: a grocery
list keeps its aisles when everything's been bought.
Each item ends with a stable `^id` (Obsidian's block-reference syntax).
Items written by hand without one get an id the first time they're parsed.

An item can have a note: a [[wikilink]] just before the id, as in
`- [ ] Tent [[Trips/Camping trip/Tent]] ^a1b2c3`. It's kept apart from the
text, so renaming the item keeps the note and the text reads as "Tent".

Everything here is pure: no database, no storage. apps.files.services does
the locking and revisions around it.
"""

from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass, field

ID_ALPHABET = string.ascii_lowercase + string.digits
ID_LENGTH = 6
MAX_TEXT_LENGTH = 500
MAX_NOTE_LENGTH = 400

_ITEM_RE = re.compile(r"^- \[( |x|X)\] (.*?)(?: \^([a-z0-9]+))?$")
# The item's note: one [[wikilink]] at the very end of its text. An alias
# (|...) is allowed by hand but not kept.
_NOTE_RE = re.compile(r"^(.*?)\s*\[\[([^\[\]|#^\n]+)(?:\|[^\[\]\n]*)?\]\]$")
_SECTION_RE = re.compile(r"^## (.+)$")
_FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?: (.*))?$")


class ListFormatError(ValueError):
    """The text isn't a valid list, or an edit would make it invalid."""


class ItemNotFound(LookupError):
    def __init__(self, item_id: str):
        super().__init__(f"no item with id {item_id!r}")
        self.item_id = item_id


@dataclass
class Item:
    id: str
    text: str
    checked: bool = False
    section: str | None = None
    # The linked note's path as written in the [[link]], or None.
    note: str | None = None

    def as_dict(self) -> dict:
        return {"id": self.id, "text": self.text, "checked": self.checked, "section": self.section, "note": self.note}


@dataclass
class ListDoc:
    title: str
    items: list[Item] = field(default_factory=list)
    # Frontmatter keys other than type and title, kept in order so a key
    # someone added by hand survives a rewrite.
    extra: dict[str, str] = field(default_factory=dict)
    # The section headings, in order, those with no items too. Read it with
    # sections(), which adds any an item has just been put in.
    headings: list[str] = field(default_factory=list)

    def find(self, item_id: str) -> Item:
        for item in self.items:
            if item.id == item_id:
                return item
        raise ItemNotFound(item_id)

    def sections(self) -> list[str]:
        """Section names in order, empty ones included."""
        used = (item.section for item in self.items if item.section is not None)
        return list(dict.fromkeys([*self.headings, *used]))

    def normalize(self) -> None:
        """Put items in file order: unsectioned first, then each section in
        order. Keeps positions in memory the same as
        positions in the file."""
        self.headings = self.sections()
        order = {None: 0, **{name: n for n, name in enumerate(self.headings, start=1)}}
        self.items.sort(key=lambda item: order[item.section])

    def new_id(self) -> str:
        taken = {item.id for item in self.items}
        while True:
            candidate = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
            if candidate not in taken:
                return candidate


def clean_text(text: str) -> str:
    if not isinstance(text, str):
        raise ListFormatError("item text must be a string")
    text = text.strip()
    if not text:
        raise ListFormatError("item text can't be empty")
    if "\n" in text or "\r" in text:
        raise ListFormatError("item text can't contain a line break")
    if len(text) > MAX_TEXT_LENGTH:
        raise ListFormatError(f"item text is longer than {MAX_TEXT_LENGTH} characters")
    # A trailing " ^abc" would be read back as an item id.
    if re.search(r" \^[a-z0-9]+$", text):
        raise ListFormatError("item text can't end with a ^id")
    return text


def clean_note(note: str | None) -> str | None:
    """A note path for an item's [[link]]: "Trips/Camping trip/Tent"."""
    if note is None:
        return None
    if not isinstance(note, str):
        raise ListFormatError("note must be a string")
    note = note.strip().strip("/")
    if note.startswith("[[") and note.endswith("]]"):
        note = note[2:-2].strip()
    if not note:
        return None
    if re.search(r"[\[\]|#^\n\r]", note):
        raise ListFormatError("a note path can't contain [ ] | # ^ or a line break")
    if len(note) > MAX_NOTE_LENGTH:
        raise ListFormatError(f"note path is longer than {MAX_NOTE_LENGTH} characters")
    return note


def clean_section(section: str | None) -> str | None:
    if section is None:
        return None
    if not isinstance(section, str):
        raise ListFormatError("section must be a string")
    section = section.strip()
    if not section:
        return None
    if "\n" in section or "\r" in section:
        raise ListFormatError("section can't contain a line break")
    if len(section) > 100:
        raise ListFormatError("section is longer than 100 characters")
    return section


def clean_title(title: str) -> str:
    if not isinstance(title, str) or not title.strip():
        raise ListFormatError("title can't be empty")
    title = title.strip()
    if "\n" in title or "\r" in title:
        raise ListFormatError("title can't contain a line break")
    if len(title) > 200:
        raise ListFormatError("title is longer than 200 characters")
    return title


def parse(text: str) -> ListDoc:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise ListFormatError("a list starts with frontmatter (---)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise ListFormatError("frontmatter isn't closed with ---") from None

    meta: dict[str, str] = {}
    for n, line in enumerate(lines[1:end], start=2):
        if not line.strip():
            continue
        m = _FRONTMATTER_KEY_RE.match(line)
        if not m:
            raise ListFormatError(f"line {n}: frontmatter must be key: value")
        meta[m.group(1)] = (m.group(2) or "").strip()

    if meta.get("type") != "list":
        raise ListFormatError("frontmatter must say type: list")
    if "title" not in meta:
        raise ListFormatError("frontmatter must have a title")
    doc = ListDoc(
        title=clean_title(_unquote(meta["title"])),
        extra={k: v for k, v in meta.items() if k not in ("type", "title")},
    )

    section: str | None = None
    missing_ids: list[Item] = []
    for n, line in enumerate(lines[end + 1 :], start=end + 2):
        if not line.strip():
            continue
        if m := _SECTION_RE.match(line):
            section = clean_section(m.group(1))
            if section is not None and section not in doc.headings:
                doc.headings.append(section)
            continue
        if m := _ITEM_RE.match(line):
            text, note = m.group(2).strip(), None
            # "- [ ] [[Plan]]" alone is an item called [[Plan]], not a note with no item.
            if (linked := _NOTE_RE.match(text)) and linked.group(1).strip():
                text, note = linked.group(1).strip(), linked.group(2).strip() or None
            item = Item(
                id=m.group(3) or "",
                text=text,
                checked=m.group(1) != " ",
                section=section,
                note=note,
            )
            if not item.text:
                raise ListFormatError(f"line {n}: item has no text")
            if item.id and any(other.id == item.id for other in doc.items):
                raise ListFormatError(f"line {n}: item id ^{item.id} is used twice")
            doc.items.append(item)
            if not item.id:
                missing_ids.append(item)
            continue
        raise ListFormatError(f"line {n}: a list can only hold - [ ] items and ## sections")

    for item in missing_ids:
        item.id = doc.new_id()
    return doc


def parse_edited(text: str, before: ListDoc) -> ListDoc:
    """`text` as someone typed it over `before`. An item typed without an id
    keeps the one it was given at an earlier save: the one of the same text,
    or else the one in the same place, that the text doesn't name. So a list
    saved while it's being typed doesn't give its new items a new id each
    time."""
    named = set(re.findall(r"^- \[.\] .* \^([a-z0-9]+)\r?$", text, re.M))
    doc = parse(text)
    spare = {n: item for n, item in enumerate(before.items) if item.id not in named}
    new = [(n, item) for n, item in enumerate(doc.items) if item.id not in named]
    for same_place in (False, True):
        for n, item in list(new):
            if same_place:
                at = n if n in spare else None
            else:
                at = next((k for k, old in spare.items() if (old.text, old.section) == (item.text, item.section)), None)
            if at is not None:
                item.id = spare.pop(at).id
                new.remove((n, item))
    return doc


def serialize(doc: ListDoc) -> str:
    out = ["---", "type: list", f"title: {_quote(doc.title)}"]
    out += [f"{k}: {v}" if v else f"{k}:" for k, v in doc.extra.items()]
    out.append("---")
    for item in doc.items:
        if item.section is None:
            out.append(_item_line(item))
    for section in doc.sections():
        out.append(f"## {section}")
        out += [_item_line(item) for item in doc.items if item.section == section]
    return "\n".join(out) + "\n"


def new_list(title: str) -> ListDoc:
    return ListDoc(title=clean_title(title))


# --- per-item edits -------------------------------------------------------
#
# Each takes a ListDoc and changes it in place. apply_op() is the single entry
# point the service layer, the API, and the MCP tools all go through.


def add_item(doc: ListDoc, text: str, section: str | None = None, checked: bool = False) -> Item:
    item = Item(id=doc.new_id(), text=clean_text(text), checked=bool(checked), section=clean_section(section))
    doc.items.append(item)
    return item


def set_checked(doc: ListDoc, item_id: str, checked: bool) -> Item:
    item = doc.find(item_id)
    item.checked = checked
    return item


def rename_item(doc: ListDoc, item_id: str, text: str) -> Item:
    item = doc.find(item_id)
    item.text = clean_text(text)
    return item


def move_item(doc: ListDoc, item_id: str, section: str | None = None, position: int | None = None) -> Item:
    """Move an item to a section (None for no section), at a 0-based position
    within that section. No position means the end of the section."""
    item = doc.find(item_id)
    doc.items.remove(item)
    item.section = clean_section(section)
    peers = [i for i, other in enumerate(doc.items) if other.section == item.section]
    if position is None or position >= len(peers):
        index = peers[-1] + 1 if peers else len(doc.items)
    else:
        if position < 0:
            raise ListFormatError("position can't be negative")
        index = peers[position]
    doc.items.insert(index, item)
    return item


def set_note(doc: ListDoc, item_id: str, note: str | None) -> Item:
    """Link the item to a note, or unlink it (None). The note itself is
    untouched either way."""
    item = doc.find(item_id)
    item.note = clean_note(note)
    return item


def remove_item(doc: ListDoc, item_id: str) -> Item:
    item = doc.find(item_id)
    doc.items.remove(item)
    return item


def clear_checked(doc: ListDoc) -> list[Item]:
    removed = [item for item in doc.items if item.checked]
    doc.items = [item for item in doc.items if not item.checked]
    return removed


def set_title(doc: ListDoc, title: str) -> None:
    doc.title = clean_title(title)


def _find_section(doc: ListDoc, section: str | None) -> str:
    name = clean_section(section)
    if name is None:
        raise ListFormatError("which section?")
    if name not in doc.sections():
        raise ListFormatError(f'there\'s no section called "{name}"')
    return name


def _section_name(name: str | None) -> str:
    name = clean_section(name)
    if name is None:
        raise ListFormatError("a section needs a name")
    return name


def add_section(doc: ListDoc, section: str) -> None:
    """A section at the end, with nothing in it yet. One that's there already
    stays as it is."""
    doc.headings = list(dict.fromkeys([*doc.sections(), _section_name(section)]))


def rename_section(doc: ListDoc, section: str, name: str) -> None:
    old, new = _find_section(doc, section), _section_name(name)
    if new != old and new in doc.sections():
        raise ListFormatError(f'there\'s already a section called "{new}"')
    doc.headings = [new if heading == old else heading for heading in doc.sections()]
    for item in doc.items:
        if item.section == old:
            item.section = new


def move_section(doc: ListDoc, section: str, position: int) -> None:
    """Move a section, with its items, to a 0-based place among the sections."""
    name = _find_section(doc, section)
    if not isinstance(position, int):
        raise ListFormatError("position must be a whole number")
    if position < 0:
        raise ListFormatError("position can't be negative")
    doc.headings = [heading for heading in doc.sections() if heading != name]
    doc.headings.insert(position, name)


def remove_section(doc: ListDoc, section: str) -> None:
    """Take a section's heading away. Its items stay, in no section."""
    name = _find_section(doc, section)
    doc.headings = [heading for heading in doc.sections() if heading != name]
    for item in doc.items:
        if item.section == name:
            item.section = None


SECTION_OPS = {"add_section", "rename_section", "move_section", "remove_section"}
OPS = {
    "add",
    "check",
    "uncheck",
    "rename",
    "move",
    "remove",
    "clear_checked",
    "set_title",
    "set_note",
    *SECTION_OPS,
}


def apply_op(doc: ListDoc, op: dict) -> dict:
    """Apply one edit, given as a dict such as {"op": "check", "id": "a1b2c3"}.

    Returns a small result for the caller (the new item's id for "add").
    """
    result = _apply_op(doc, op)
    doc.normalize()
    return result


def _apply_op(doc: ListDoc, op: dict) -> dict:
    if not isinstance(op, dict):
        raise ListFormatError("an edit must be an object")
    kind = op.get("op")
    if kind not in OPS:
        raise ListFormatError(f"unknown edit {kind!r}; expected one of {sorted(OPS)}")
    if kind == "add":
        item = add_item(doc, op.get("text"), op.get("section"), op.get("checked", False))
        return {"op": kind, "id": item.id}
    if kind == "clear_checked":
        removed = clear_checked(doc)
        return {"op": kind, "removed": [item.id for item in removed]}
    if kind == "set_title":
        set_title(doc, op.get("title"))
        return {"op": kind}
    if kind in SECTION_OPS:
        section = op.get("section")
        if kind == "add_section":
            add_section(doc, section)
        elif kind == "rename_section":
            rename_section(doc, section, op.get("name"))
        elif kind == "move_section":
            move_section(doc, section, op.get("position"))
        else:
            remove_section(doc, section)
        return {"op": kind}

    item_id = op.get("id")
    if not isinstance(item_id, str) or not item_id:
        raise ListFormatError(f"{kind} needs an item id")
    if kind == "check":
        set_checked(doc, item_id, True)
    elif kind == "uncheck":
        set_checked(doc, item_id, False)
    elif kind == "rename":
        rename_item(doc, item_id, op.get("text"))
    elif kind == "move":
        position = op.get("position")
        if position is not None and not isinstance(position, int):
            raise ListFormatError("position must be a whole number")
        move_item(doc, item_id, op.get("section"), position)
    elif kind == "set_note":
        set_note(doc, item_id, op.get("note"))
    elif kind == "remove":
        remove_item(doc, item_id)
    return {"op": kind, "id": item_id}


def _item_line(item: Item) -> str:
    note = f" [[{item.note}]]" if item.note else ""
    return f"- [{'x' if item.checked else ' '}] {item.text}{note} ^{item.id}"


def _quote(value: str) -> str:
    # Quote titles a YAML reader would otherwise misread, so the file still
    # opens cleanly in Obsidian.
    if re.search(r"[:#\[\]{}&*!|>'\"%@`]|^[-?\s]|\s$", value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value
