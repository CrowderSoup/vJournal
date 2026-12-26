import pytest

from apps.files import listfmt
from apps.files.listfmt import ItemNotFound, ListFormatError

GROCERIES = """\
---
type: list
title: Groceries
---
- [ ] Paper towels ^k3m9qa
## Produce
- [ ] Bananas ^a1b2c3
- [x] Spinach ^c3d4e5
## Dairy
- [ ] Milk ^e5f6g7
"""


def test_round_trip_is_byte_for_byte():
    assert listfmt.serialize(listfmt.parse(GROCERIES)) == GROCERIES


def test_parse_reads_items_and_sections():
    doc = listfmt.parse(GROCERIES)
    assert doc.title == "Groceries"
    assert [(i.id, i.text, i.checked, i.section) for i in doc.items] == [
        ("k3m9qa", "Paper towels", False, None),
        ("a1b2c3", "Bananas", False, "Produce"),
        ("c3d4e5", "Spinach", True, "Produce"),
        ("e5f6g7", "Milk", False, "Dairy"),
    ]
    assert doc.sections() == ["Produce", "Dairy"]


def test_items_written_by_hand_get_ids():
    doc = listfmt.parse("---\ntype: list\ntitle: Hand\n---\n- [ ] One\n- [X] Two\n")
    assert all(len(i.id) == listfmt.ID_LENGTH for i in doc.items)
    assert len({i.id for i in doc.items}) == 2
    assert doc.items[1].checked


def test_crlf_and_blank_lines_are_fine():
    doc = listfmt.parse("---\r\ntype: list\r\ntitle: T\r\n---\r\n\r\n- [ ] A ^aaaaaa\r\n")
    assert [i.text for i in doc.items] == ["A"]


def test_extra_frontmatter_survives_a_rewrite():
    text = "---\ntype: list\ntitle: T\ncreated: 2026-11-05\ntags:\n---\n"
    assert listfmt.serialize(listfmt.parse(text)) == text


def test_titles_that_need_quoting_round_trip():
    doc = listfmt.new_list('Costco: "the big one"')
    text = listfmt.serialize(doc)
    assert 'title: "Costco: \\"the big one\\""' in text
    assert listfmt.parse(text).title == 'Costco: "the big one"'


@pytest.mark.parametrize(
    "text, message",
    [
        ("- [ ] no frontmatter", "starts with frontmatter"),
        ("---\ntype: list\ntitle: T\n", "isn't closed"),
        ("---\ntype: note\ntitle: T\n---\n", "type: list"),
        ("---\ntype: list\n---\n", "must have a title"),
        ("---\ntype: list\ntitle: T\n---\nSome prose\n", "line 5"),
        ("---\ntype: list\ntitle: T\n---\n# Heading\n", "only hold"),
        ("---\ntype: list\ntitle: T\n---\n  - [ ] Nested\n", "only hold"),
        ("---\ntype: list\ntitle: T\n---\n- [ ] A ^abc123\n- [ ] B ^abc123\n", "used twice"),
    ],
)
def test_parse_rejects_anything_that_isnt_a_list(text, message):
    with pytest.raises(ListFormatError, match=message):
        listfmt.parse(text)


def test_add_appends_with_a_fresh_id():
    doc = listfmt.parse(GROCERIES)
    result = listfmt.apply_op(doc, {"op": "add", "text": "  Cheese ", "section": "Dairy"})
    item = doc.find(result["id"])
    assert (item.text, item.section, item.checked) == ("Cheese", "Dairy", False)
    assert listfmt.serialize(doc).endswith(f"- [ ] Milk ^e5f6g7\n- [ ] Cheese ^{item.id}\n")


def test_add_to_a_new_section_creates_it_at_the_end():
    doc = listfmt.parse(GROCERIES)
    listfmt.apply_op(doc, {"op": "add", "text": "Bread", "section": "Bakery"})
    assert doc.sections() == ["Produce", "Dairy", "Bakery"]


def test_check_uncheck_rename_remove():
    doc = listfmt.parse(GROCERIES)
    listfmt.apply_op(doc, {"op": "check", "id": "a1b2c3"})
    listfmt.apply_op(doc, {"op": "uncheck", "id": "c3d4e5"})
    listfmt.apply_op(doc, {"op": "rename", "id": "e5f6g7", "text": "Oat milk"})
    listfmt.apply_op(doc, {"op": "remove", "id": "k3m9qa"})
    assert [(i.text, i.checked) for i in doc.items] == [("Bananas", True), ("Spinach", False), ("Oat milk", False)]


def test_move_between_sections_and_within_one():
    doc = listfmt.parse(GROCERIES)
    listfmt.apply_op(doc, {"op": "move", "id": "e5f6g7", "section": "Produce", "position": 0})
    assert [i.id for i in doc.items if i.section == "Produce"] == ["e5f6g7", "a1b2c3", "c3d4e5"]
    assert doc.sections() == ["Produce", "Dairy"]  # an emptied section stays
    listfmt.apply_op(doc, {"op": "move", "id": "e5f6g7", "section": "Produce"})
    assert [i.id for i in doc.items if i.section == "Produce"] == ["a1b2c3", "c3d4e5", "e5f6g7"]
    listfmt.apply_op(doc, {"op": "move", "id": "a1b2c3", "section": None})
    assert [i.id for i in doc.items if i.section is None] == ["k3m9qa", "a1b2c3"]


def test_clear_checked_removes_only_checked_items():
    doc = listfmt.parse(GROCERIES)
    result = listfmt.apply_op(doc, {"op": "clear_checked"})
    assert result["removed"] == ["c3d4e5"]
    assert all(not i.checked for i in doc.items)


def test_set_title():
    doc = listfmt.parse(GROCERIES)
    listfmt.apply_op(doc, {"op": "set_title", "title": "Store run"})
    assert listfmt.serialize(doc).startswith("---\ntype: list\ntitle: Store run\n---\n")


def test_unknown_item_is_an_error():
    with pytest.raises(ItemNotFound):
        listfmt.apply_op(listfmt.parse(GROCERIES), {"op": "check", "id": "nope00"})


@pytest.mark.parametrize(
    "op",
    [
        {"op": "explode"},
        {"op": "add", "text": ""},
        {"op": "add", "text": "two\nlines"},
        {"op": "add", "text": "sneaky ^abc123"},
        {"op": "add", "text": "x" * 501},
        {"op": "add", "text": "ok", "section": "a\nb"},
        {"op": "check"},
        {"op": "move", "id": "a1b2c3", "position": "first"},
        {"op": "set_title", "title": " "},
        "check everything",
    ],
)
def test_bad_edits_are_rejected(op):
    with pytest.raises(ListFormatError):
        listfmt.apply_op(listfmt.parse(GROCERIES), op)


def test_whatever_the_edits_do_the_result_still_parses():
    doc = listfmt.parse(GROCERIES)
    for op in [
        {"op": "add", "text": "Eggs [x] - weird", "section": "## Not a heading"},
        {"op": "add", "text": "- [ ] looks like an item"},
        {"op": "set_title", "title": "--- tricky: title #1"},
    ]:
        listfmt.apply_op(doc, op)
    text = listfmt.serialize(doc)
    again = listfmt.parse(text)
    assert [i.as_dict() for i in again.items] == [i.as_dict() for i in doc.items]
    assert again.title == doc.title


def test_a_list_edited_as_text_keeps_the_ids_its_new_items_were_given():
    head = "---\ntype: list\ntitle: Hand\n---\n- [ ] One ^aaaaaa\n"
    before = listfmt.parse(head)
    # Saved halfway through a word, and again when it's done.
    half = listfmt.parse_edited(head + "- [ ] Mi\n", before)
    done = listfmt.parse_edited(head + "- [ ] Milk\n", half)
    assert [i.id for i in done.items] == ["aaaaaa", half.items[1].id]
    # Something put above it: found by its text.
    above = listfmt.parse_edited(head + "- [ ] Tea\n- [ ] Milk\n", done)
    assert above.items[2].id == half.items[1].id
    assert len({i.id for i in above.items}) == 3
    # An id the text names is never given to another item.
    moved = listfmt.parse_edited(
        "---\ntype: list\ntitle: Hand\n---\n- [ ] New\n- [ ] One ^aaaaaa\n", before
    )
    assert moved.items[1].id == "aaaaaa" != moved.items[0].id


def test_sections_outlive_their_items():
    doc = listfmt.parse(GROCERIES)
    for op in (
        {"op": "add_section", "section": "Frozen"},
        {"op": "remove", "id": "e5f6g7"},
        {"op": "rename_section", "section": "Produce", "name": "Fruit"},
        {"op": "move_section", "section": "Frozen", "position": 0},
    ):
        listfmt.apply_op(doc, op)
    doc = listfmt.parse(listfmt.serialize(doc))
    assert doc.sections() == ["Frozen", "Fruit", "Dairy"]
    assert [i.section for i in doc.items] == [None, "Fruit", "Fruit"]
    listfmt.apply_op(doc, {"op": "remove_section", "section": "Fruit"})
    assert doc.sections() == ["Frozen", "Dairy"]
    assert [i.text for i in doc.items if i.section is None] == ["Paper towels", "Bananas", "Spinach"]
