"""A list in a real browser: adding and checking items (@vjournal/list, which
the web app mounts from static/web/list.js), and other devices' edits showing
up live through the page's event stream (apps/web/live.py)."""

import pytest
from playwright.sync_api import expect

from apps.files import services
from apps.users.models import User


@pytest.fixture
def aaron():
    return User.objects.create_user("aaron")


@pytest.fixture
def groceries(aaron):
    state = services.create_list(aaron, "Groceries")
    return services.edit_list(aaron, state.file.id, [{"op": "add", "text": "Milk"}]).file


def items(user, file):
    return [(item.text, item.checked) for item in services.get_list(user, file.id).doc.items]


def saved(response):
    """The list's op request, answered OK."""
    return response.url.endswith("/op") and response.ok


def open_list(open_as, user, file):
    page = open_as(user)
    page.goto(f"/l/{file.id}/")
    # The event stream is connected, so nothing that follows can slip past it.
    expect(page.locator("[data-live]")).to_have_attribute("data-state", "live")
    return page


def test_adding_and_checking_items(open_as, aaron, groceries):
    page = open_list(open_as, aaron, groceries)

    new_item = page.get_by_role("textbox", name="New item")
    new_item.fill("Eggs")
    with page.expect_response(saved):
        new_item.press("Enter")
    expect(page.get_by_role("checkbox", name="Eggs")).to_be_visible()
    # Ready for the next one.
    expect(new_item).to_be_focused()
    expect(new_item).to_have_value("")

    with page.expect_response(saved):
        page.get_by_role("checkbox", name="Milk").click()
    expect(page.get_by_role("checkbox", name="Milk")).to_have_attribute("aria-checked", "true")
    assert items(aaron, groceries) == [("Milk", True), ("Eggs", False)]
    assert page.js_errors == []


def test_another_devices_edits_show_up_live(open_as, aaron, groceries):
    phone = open_list(open_as, aaron, groceries)
    laptop = open_list(open_as, aaron, groceries)

    phone.get_by_role("checkbox", name="Milk").click()
    expect(laptop.get_by_role("checkbox", name="Milk")).to_have_attribute("aria-checked", "true")

    # An edit from outside the browser (the MCP server, the native app)
    # arrives the same way.
    services.edit_list(aaron, groceries.id, [{"op": "add", "text": "Bread"}])
    expect(phone.get_by_role("checkbox", name="Bread")).to_be_visible()
    expect(laptop.get_by_role("checkbox", name="Bread")).to_be_visible()
    assert phone.js_errors == laptop.js_errors == []


def test_editing_a_list_as_markdown_and_back(open_as, aaron, groceries):
    page = open_list(open_as, aaron, groceries)
    page.locator("[data-menu-button]").click()
    page.get_by_role("link", name="Edit as Markdown").click()
    page.locator(".cm-content").click()
    page.keyboard.press("Control+End")
    page.keyboard.type("not an item")
    expect(page.locator("[data-save-problem]")).to_contain_text("It isn't a list as it stands")
    # Going back would lose it: it stays, saying why.
    page.locator(".as-markdown [data-back-to-list]").click()
    expect(page.locator("[data-save-problem]")).to_be_visible()

    page.locator(".cm-content").click()
    page.keyboard.press("Control+a")
    page.keyboard.insert_text("---\ntype: list\ntitle: Food\n---\n- [ ] Tea\n")
    page.locator(".as-markdown [data-back-to-list]").click()
    expect(page.get_by_role("checkbox", name="Tea")).to_be_visible()
    assert items(aaron, groceries) == [("Tea", False)]
    assert page.js_errors == []
