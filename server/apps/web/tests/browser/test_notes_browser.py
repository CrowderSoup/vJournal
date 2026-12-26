"""Writing a note on the note page, in a real browser: the CodeMirror editor
(static/web/editor.js) saves as you type, and a save that crosses someone
else's keeps both versions in front of you."""

import pytest
from playwright.sync_api import expect

from apps.files import editing
from apps.files.models import File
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
