"""Home screen pins: today's note, any note, any list, yours or shared."""

import json
import uuid

import pytest
from django.core.exceptions import ValidationError

from apps.files import editing, pins, services, sharing
from apps.files.models import SyncClock
from apps.files.tests.test_syncapi import authenticated
from apps.users.models import User


@pytest.fixture(autouse=True)
def enabled(settings, db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def me(client, aaron):
    client.force_login(aaron)
    return client


def keys(user):
    """Their pins as stored now, not as this test's copy of them remembers."""
    user.refresh_from_db()
    return pins.keys(user)


def quick(page: str) -> str:
    """The home screen's tiles, without the drawer's lists."""
    start = page.find('<div class="quick">')
    return "" if start < 0 else page[start : page.index("</div>", start)]


def a_note(user, name="Plan.md", text="# Plan\n"):
    return editing.create_note(user, f"Notes/{name}", text).file


def test_a_new_account_pins_only_today(aaron):
    assert aaron.pins == ["today"]
    assert pins.keys(aaron) == ["today"]


def test_pins_keep_their_order_and_drop_duplicates(aaron):
    lst = services.create_list(aaron, "Costco").file
    note = a_note(aaron)
    kept = pins.set_pins(aaron, [str(note.id), "today", str(lst.id), str(note.id)])
    assert kept == [str(note.id), "today", str(lst.id)]
    assert [(p.kind, p.title) for p in pins.resolve(aaron)] == [
        ("note", "Plan"),
        ("today", "Today's note"),
        ("list", "Costco"),
    ]


def test_nothing_pinned_is_nothing(aaron):
    assert pins.set_pins(aaron, []) == []
    assert pins.resolve(aaron) == []


def test_a_pin_is_today_or_an_id(aaron):
    for bad in ("yesterday", 3, None, {"id": "x"}):
        with pytest.raises(ValidationError):
            pins.set_pins(aaron, [bad])
    with pytest.raises(ValidationError):
        pins.set_pins(aaron, "today")
    with pytest.raises(ValidationError):
        pins.set_pins(aaron, ["today"] * (pins.MAX_PINS + 1))


def test_files_you_cant_open_are_not_kept(aaron, avery):
    theirs = services.create_list(avery, "Private").file
    assert pins.set_pins(aaron, [str(theirs.id), str(uuid.uuid4()), "today"]) == ["today"]


def test_a_list_shared_with_you_can_be_pinned(aaron, avery):
    lst = services.create_list(avery, "Groceries").file
    sharing.share(avery, lst, "aaron", "read")
    pins.pin(aaron, lst.id)
    assert pins.keys(aaron) == ["today", str(lst.id)]
    sharing.unshare(avery, lst, "aaron")
    assert pins.keys(aaron) == ["today"], "unshared: hidden"
    sharing.share(avery, lst, "aaron", "edit")
    assert pins.keys(aaron) == ["today", str(lst.id)], "shared again: back"


def test_a_deleted_file_drops_out_until_restored(aaron):
    state = services.create_list(aaron, "Packing")
    pins.pin(aaron, state.file.id)
    services.delete_list(aaron, state.file.id)
    assert pins.keys(aaron) == ["today"]
    services.restore_list(aaron, state.file.id)
    assert pins.keys(aaron) == ["today", str(state.file.id)]


def test_pin_and_unpin(aaron):
    note = a_note(aaron)
    pins.pin(aaron, note.id)
    pins.pin(aaron, note.id)
    assert pins.keys(aaron) == ["today", str(note.id)]
    assert pins.is_pinned(aaron, note.id)
    pins.unpin(aaron, "today")
    pins.unpin(aaron, note.id)
    assert pins.keys(aaron) == []
    aaron.refresh_from_db()
    assert aaron.pins == []


# --- api/pins ----------------------------------------------------------------


def test_api_reads_and_replaces_pins(aaron):
    api = authenticated(aaron)
    lst = services.create_list(aaron, "Costco").file
    assert api.get("/api/pins").json() == {"pins": ["today"]}
    put = api.put("/api/pins", json.dumps({"pins": [str(lst.id), "today"]}), content_type="application/json")
    assert put.status_code == 200 and put.json() == {"pins": [str(lst.id), "today"]}
    assert api.get("/api/pins").json() == {"pins": [str(lst.id), "today"]}
    assert put["Cache-Control"] == "private, no-store"


def test_api_refuses_what_isnt_a_pin(aaron):
    api = authenticated(aaron)
    bad = api.put("/api/pins", json.dumps({"pins": ["tomorrow"]}), content_type="application/json")
    assert bad.status_code == 422
    assert api.put("/api/pins", "[]", content_type="application/json").status_code == 400
    assert api.post("/api/pins").status_code == 405
    assert api.get("/api/pins").json() == {"pins": ["today"]}


def test_api_needs_a_token(client, aaron):
    assert client.get("/api/pins").status_code == 401


# --- web ---------------------------------------------------------------------


def test_home_shows_only_what_is_pinned(me, aaron):
    a_note(aaron)
    services.create_list(aaron, "Christmas wish list")
    lst = services.create_list(aaron, "Costco").file
    page = quick(me.get("/").content.decode())
    assert page.count('class="pill"') == 1 and 'href="/today"' in page
    assert "Costco" not in page and "Christmas wish list" not in page

    pins.set_pins(aaron, [str(lst.id), "today"])
    page = quick(me.get("/").content.decode())
    assert page.count('class="pill"') == 2
    assert page.index(f'href="/l/{lst.id}/"') < page.index('href="/today"')

    pins.set_pins(aaron, [])
    assert 'class="quick"' not in me.get("/").content.decode()


def test_pin_from_a_note_or_a_list(me, aaron, avery):
    note = a_note(aaron)
    shared = services.create_list(avery, "Groceries").file
    sharing.share(avery, shared, "aaron", "read")
    assert "Pin to home" in me.get(f"/n/{note.id}/").content.decode()
    assert "Pin to home" in me.get(f"/l/{shared.id}/").content.decode()
    assert me.post(f"/pin/{note.id}").status_code == 302
    assert me.post(f"/pin/{shared.id}").status_code == 302
    assert keys(aaron) == ["today", str(note.id), str(shared.id)]
    assert "Unpin from home" in me.get(f"/n/{note.id}/").content.decode()
    home = quick(me.get("/").content.decode())
    assert f'href="/n/{note.id}/"' in home and f'href="/l/{shared.id}/"' in home
    me.post(f"/pin/{note.id}")
    assert keys(aaron) == ["today", str(shared.id)]


def test_cant_pin_what_you_cant_open(me, avery):
    theirs = services.create_list(avery, "Private").file
    assert me.post(f"/pin/{theirs.id}").status_code == 404
    assert me.get(f"/pin/{theirs.id}").status_code == 405


def test_pins_page_reorders_and_toggles_today(me, aaron):
    one = services.create_list(aaron, "One").file
    two = services.create_list(aaron, "Two").file
    pins.set_pins(aaron, ["today", str(one.id), str(two.id)])
    page = me.get("/pins/").content.decode()
    assert "Unpin today" in page and "One" in page and "Two" in page
    me.post("/pins/", {"op": "up", "key": str(two.id)})
    assert keys(aaron) == ["today", str(two.id), str(one.id)]
    me.post("/pins/", {"op": "down", "key": "today"})
    assert keys(aaron) == [str(two.id), "today", str(one.id)]
    me.post("/pins/", {"op": "today"})
    assert keys(aaron) == [str(two.id), str(one.id)]
    me.post("/pins/", {"op": "today"})
    assert keys(aaron) == ["today", str(two.id), str(one.id)]
    me.post("/pins/", {"op": "remove", "key": str(one.id)})
    assert keys(aaron) == ["today", str(two.id)]
    me.post("/pins/", {"op": "up", "key": "today"})
    assert keys(aaron) == ["today", str(two.id)], "first stays first"
