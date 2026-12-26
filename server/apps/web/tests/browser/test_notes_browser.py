"""Writing a note on the note page, in a real browser: the CodeMirror editor
(static/web/editor.js) saves as you type, and a save that crosses someone
else's keeps both versions in front of you."""

import pytest
from playwright.sync_api import expect

from apps.files import editing
from apps.files.models import File, Share
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron():
    return User.objects.create_user("aaron")


@pytest.fixture
def plan(aaron):
    return editing.create_note(aaron, "Plan.md", "# Plan\n\nGrow tomatoes.\n").file


def stored(file):
    file = File.objects.get(pk=file.pk)
    return get_store().get(file.storage_key).decode()


def type_at_end(page, text):
    editor = page.locator(".cm-content")
    editor.click()
    page.keyboard.press("Control+End")
    page.keyboard.type(text)


def test_typing_saves_the_note_after_a_pause(open_as, aaron, plan):
    page = open_as(aaron)
    page.goto(f"/n/{plan.id}/")
    save_state = page.locator("[data-save-state]")
    expect(save_state).to_have_text("Saved")

    type_at_end(page, "Water every morning.")
    # Nothing to press: the menu says Saving… while dirty, then Saved.
    expect(save_state).to_have_text("Saving…")
    expect(save_state).to_have_text("Saved")
    assert stored(plan).endswith("Grow tomatoes.\nWater every morning.")

    # It kept editing from the revision it saved: a second edit saves too,
    # rather than being taken for a conflict with itself.
    type_at_end(page, " And at night.")
    expect(save_state).to_have_text("Saved")
    assert stored(plan).endswith("Water every morning. And at night.")
    assert page.js_errors == []

    page.reload()
    expect(page.locator(".cm-content")).to_contain_text("Water every morning. And at night.")


def test_a_save_that_crosses_another_one_keeps_both(open_as, aaron, plan):
    page = open_as(aaron)
    page.goto(f"/n/{plan.id}/")
    expect(page.locator("[data-save-state]")).to_have_text("Saved")

    # Another device saves while this page still holds revision 1.
    editing.update_note(aaron, plan.id, "# Plan\n\nGrow peppers.\n", base_revision=1)
    type_at_end(page, "Water every morning.")

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("This note changed while you were editing")
    # Their version is shown, and nothing of mine was thrown away or saved
    # over theirs.
    expect(page.locator("[data-theirs]")).to_have_text("# Plan\n\nGrow peppers.\n", use_inner_text=False)
    expect(page.locator(".cm-content")).to_contain_text("Water every morning.")
    assert stored(plan) == "# Plan\n\nGrow peppers.\n"
    assert page.js_errors == []


def test_deleting_saves_first_and_undo_brings_it_all_back(open_as, aaron, plan):
    page = open_as(aaron)
    page.goto("/notes/")
    page.locator("#main").get_by_role("link", name="Plan").click()
    expect(page.get_by_role("link", name="Back to Notes")).to_be_visible()
    type_at_end(page, "Last words.")
    page.get_by_role("button", name="More").click()
    page.get_by_role("button", name="Delete note").click()

    expect(page.get_by_text("“Plan” deleted")).to_be_visible()
    assert page.url.endswith("/notes/")
    assert File.objects.get(pk=plan.pk).deleted_at is not None

    page.get_by_role("button", name="Undo").click()
    expect(page.locator(".cm-content")).to_contain_text("Last words.")
    assert File.objects.get(pk=plan.pk).deleted_at is None
    assert page.js_errors == []


def test_the_note_fills_the_window(open_as, aaron, plan):
    page = open_as(aaron)
    page.set_viewport_size({"width": 1400, "height": 900})
    page.goto(f"/n/{plan.id}/")
    text, stage = page.locator(".cm-content"), page.locator("#main")
    expect(text).to_be_visible()
    assert (text.bounding_box()["x"], text.bounding_box()["width"]) == (stage.bounding_box()["x"], stage.bounding_box()["width"])


FIND_NOTE = "---\ntags: [tomato]\n---\n\nA tomato.\n\n" + "Some words.\n\n" * 80 + "A [link](https://tomato.example) and a Tomato.\n"


def test_find_and_replace_in_a_note(open_as, aaron):
    file = editing.create_note(aaron, "Garden.md", FIND_NOTE).file
    page = open_as(aaron)
    page.goto(f"/n/{file.id}/")
    expect(page.locator(".cm-content")).to_be_visible()

    # Nothing's focused: the keys work while you're only reading.
    page.keyboard.press("Control+f")
    find = page.get_by_label("Find", exact=True)
    count = page.locator(".cm-find-count")
    expect(find).to_be_focused()
    page.keyboard.type("tomato")
    # Not the tag in the properties, which are folded away.
    expect(count).to_have_text("1 of 3")
    page.keyboard.press("Enter")
    expect(count).to_have_text("2 of 3")
    # Far down, inside a link's hidden address: shown, and scrolled to.
    expect(page.locator(".cm-searchMatch-selected")).to_be_in_viewport()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    expect(count).to_have_text("1 of 3")
    page.keyboard.press("Alt+c")
    expect(count).to_have_text("1 of 2")
    page.keyboard.press("Alt+c")

    page.keyboard.press("Control+h")
    expect(page.get_by_label("Replace", exact=True)).to_be_focused()
    page.keyboard.type("pepper")
    page.keyboard.press("Enter")
    expect(count).to_have_text("1 of 2")
    page.keyboard.press("Control+Enter")
    expect(count).to_have_text("2 replaced")
    page.keyboard.press("Escape")
    expect(find).to_have_count(0)
    expect(page.locator("[data-save-state]")).to_have_text("Saved")
    text = stored(file)
    assert "tags: [tomato]" in text
    assert "A pepper." in text and "A [link](https://pepper.example) and a pepper." in text

    # Replace all is one step to undo.
    page.keyboard.press("Control+z")
    expect(page.locator(".cm-content")).to_contain_text("a Tomato.")
    assert page.js_errors == []


def test_a_reader_can_find_but_not_replace(open_as, aaron):
    avery = User.objects.create_user("avery")
    file = editing.create_note(aaron, "Garden.md", "# Garden\n\nA tomato.\n").file
    Share.objects.create(file=file, user=avery, role="read")
    page = open_as(avery)
    page.goto(f"/n/{file.id}/")
    page.locator("[data-menu-button]").click()
    page.get_by_role("button", name="Find…").click()
    page.keyboard.type("tomato")
    expect(page.locator(".cm-find-count")).to_have_text("1 of 1")
    page.keyboard.press("Control+h")
    expect(page.get_by_label("Replace", exact=True)).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator(".cm-find")).to_have_count(0)
    assert page.js_errors == []
