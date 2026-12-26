"""The Inbox in a real browser (vTodo #609): Select all ticks every row,
the bar counts what's picked, and filing moves them into the collection."""

import os

import pytest
from playwright.sync_api import expect

from apps.files import collections, editing, services, tags
from apps.files.storage import get_store
from apps.users.models import User

SHOTS = os.environ.get("VJ_SCREENSHOTS")  # a directory, to look at the pages


@pytest.fixture
def aaron():
    return User.objects.create_user("aaron", first_name="Aaron")


def test_select_all_and_file_from_the_inbox(open_as, aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness", hide_prefix="vFitness - ")
    collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")
    editing.create_note(aaron, "vFitness - spec-ops", "Ops guide #vfitness/spec\n")
    a = editing.create_note(aaron, "Garden plan", "Tomatoes #garden\n").file
    b = editing.create_note(aaron, "Reading list ideas", "Books\n").file
    lst = services.create_list(aaron, "Packing").file
    editing.create_note(aaron, "2026-12-07", "Daily\n")

    page = open_as(aaron)
    page.set_viewport_size({"width": 1200, "height": 800})
    page.goto("/inbox/")
    rows = page.locator("[data-pick]")
    expect(rows).to_have_count(3)
    expect(page.locator(".frame-link", has_text="Inbox").locator(".frame-count")).to_have_text("3")
    submit = page.locator(".bulk-bar button[type=submit]")
    expect(submit).to_be_disabled()
    page.locator("[data-pick-all]").check()
    expect(page.locator("[data-pick-count]")).to_have_text("3 picked")
    rows.nth(1).uncheck()
    expect(page.locator("[data-pick-count]")).to_have_text("2 picked")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/web-inbox.png", full_page=True)
    rows.nth(1).check()
    page.select_option("select[name=collection]", str(vfit.id))
    page.fill("input[name=section]", "ideas")
    submit.click()
    expect(page.locator(".empty")).to_contain_text("Nothing to file")
    a.refresh_from_db()
    assert "vfitness/ideas" in get_store().get(a.storage_key).decode()
    assert tags.stored(lst) == ["vfitness/ideas"]

    page.goto(f"/c/{vfit.id}/")
    expect(page.locator("#section-ideas")).to_contain_text("Garden plan")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/web-collection.png", full_page=True)
    page.goto(f"/n/{b.id}/")
    page.get_by_role("button", name="More").click()
    page.get_by_role("button", name="Collections…").click()
    expect(page.locator("#page-menu")).to_be_hidden()
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/web-note-filing.png")
    page.locator(".filing-in button", has_text="Take out").click()
    expect(page.locator(".coll-crumbs")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/inbox/")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/web-inbox-phone.png", full_page=True)
    expect(page.locator("[data-pick]")).to_have_count(1)


def test_drop_prefix_preview_page(open_as, aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness", hide_prefix="vFitness - ")
    editing.create_note(aaron, "vFitness - spec-ops", "#vfitness/spec\n")
    editing.create_note(aaron, "vFitness - code", "#vfitness/code\n")
    editing.create_note(aaron, "code", "taken\n")
    editing.create_note(aaron, "Index", "[[vFitness - spec-ops]]\n")
    page = open_as(aaron)
    page.set_viewport_size({"width": 1200, "height": 800})
    page.goto(f"/c/{vfit.id}/drop-prefix")
    expect(page.locator(".section .label")).to_have_text("1 to rename · 1 skipped")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/web-drop-prefix.png", full_page=True)
    page.locator("button", has_text="Rename 1 note").click()
    expect(page.locator(".messages")).to_contain_text("Renamed 1 note; skipped 1.")
    expect(page.locator("main")).to_contain_text("spec-ops")
