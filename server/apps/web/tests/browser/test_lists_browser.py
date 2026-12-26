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


def layout(user, file):
    doc = services.get_list(user, file.id).doc
    return [(name, [i.text for i in doc.items if i.section == name]) for name in [None, *doc.sections()]]


def test_sections_are_made_renamed_moved_and_removed(open_as, aaron, groceries):
    page = open_list(open_as, aaron, groceries)
    new_section = page.get_by_role("textbox", name="New section")

    # Several at once: the button keeps the name being typed.
    page.get_by_role("button", name="Add a section").click()
    new_section.fill("Produce")
    page.get_by_role("button", name="Add a section").click()
    expect(new_section).to_have_value("")
    new_section.fill("Dairy")
    new_section.press("Enter")
    # On to its first item, which goes in it.
    new_item = page.get_by_role("textbox", name="New item")
    expect(new_item).to_be_focused()
    with page.expect_response(saved):
        page.keyboard.type("Butter")
        page.keyboard.press("Enter")
    expect(page.get_by_role("checkbox", name="Butter")).to_be_enabled()
    assert layout(aaron, groceries) == [(None, ["Milk"]), ("Produce", []), ("Dairy", ["Butter"])]

    # An empty one is still there after a reload, and takes a dragged item.
    page.reload()
    empty = page.locator('[data-section="Produce"] ul')
    expect(empty).to_be_visible()
    held = page.locator("li.item", has_text="Milk").bounding_box()
    page.mouse.move(held["x"] + 200, held["y"] + held["height"] / 2)
    page.mouse.down()
    expect(page.locator("li.dragging")).to_have_count(1)
    to = empty.bounding_box()
    with page.expect_response(saved):
        page.mouse.move(to["x"] + 200, to["y"] + to["height"] / 2, steps=8)
        page.mouse.up()
    assert layout(aaron, groceries) == [(None, []), ("Produce", ["Milk"]), ("Dairy", ["Butter"])]

    # Tap the name to change it.
    page.get_by_role("button", name="Rename section Dairy").click()
    name = page.get_by_role("textbox", name="Section name")
    expect(name).to_have_value("Dairy")
    with page.expect_response(saved):
        name.fill("Fridge")
        name.press("Enter")
    # Or from its menu.
    page.get_by_role("button", name="More for section Fridge").click()
    page.get_by_role("button", name="Rename", exact=True).click()
    expect(name).to_be_focused()
    name.press("Escape")

    page.get_by_role("button", name="More for section Fridge").click()
    with page.expect_response(saved):
        page.get_by_role("button", name="Move up").click()
    page.get_by_role("button", name="More for section Produce").click()
    expect(page.get_by_text("Its item stays on the list")).to_be_visible()
    with page.expect_response(saved):
        page.get_by_role("button", name="Remove section").click()
    assert layout(aaron, groceries) == [(None, ["Milk"]), ("Fridge", ["Butter"])]

    # Into a new section from an item's own menu.
    page.get_by_role("button", name="More for Milk").click()
    sheet = page.get_by_role("dialog", name="Milk")
    sheet.get_by_label("Section", exact=True).select_option(label="New section…")
    sheet.get_by_label("New section").fill("Drinks")
    with page.expect_response(saved):
        sheet.get_by_role("button", name="Move", exact=True).click()
    # Everything bought: the sections stay for next time.
    with page.expect_response(saved):
        page.get_by_role("checkbox", name="Milk").click()
    with page.expect_response(saved):
        page.get_by_role("button", name="Clear 1 checked").click()
    assert layout(aaron, groceries) == [(None, []), ("Fridge", ["Butter"]), ("Drinks", [])]
    assert page.js_errors == []


def test_the_end_of_a_list_scrolls_clear_of_the_add_box(open_as, aaron, groceries):
    services.edit_list(aaron, groceries.id, [{"op": "add", "text": f"Item {n}", "section": "Pantry"} for n in range(30)])
    page = open_list(open_as, aaron, groceries)
    page.set_viewport_size({"width": 390, "height": 844})
    # An iPhone's home bar, which the add box sits above.
    page.context.new_cdp_session(page).send("Emulation.setSafeAreaInsetsOverride", {"insets": {"bottom": 34}})
    add_bar = page.locator("[data-add-bar]")
    page.wait_for_function("innerHeight - document.querySelector('[data-add-bar]').getBoundingClientRect().bottom >= 50")
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    button = page.get_by_role("button", name="Add a section").bounding_box()
    assert add_bar.bounding_box()["y"] - (button["y"] + button["height"]) >= 24
