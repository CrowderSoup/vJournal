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
    save_state = page.locator("[data-save]")
    expect(save_state).to_have_text("Saved")

    type_at_end(page, "Water every morning.")
    # Nothing to press: it says Saving… while dirty, then Saved.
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
    expect(page.locator("[data-save]")).to_have_text("Saved")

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
