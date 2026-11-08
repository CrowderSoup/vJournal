"""Add to vJournal: what Android's share sheet sends, and the app's asset links."""

import pytest

from apps.files import daily, editing, services, sharing
from apps.files.models import File
from apps.files.storage import get_store
from apps.users.models import User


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


def text_of(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def test_manifest_offers_the_share_target(client, db):
    manifest = client.get("/manifest.webmanifest").json()
    assert manifest["share_target"] == {
        "action": "/add",
        "method": "GET",
        "params": {"title": "title", "text": "text", "url": "url"},
    }


def test_sharing_needs_a_sign_in(client, db):
    resp = client.get("/add?text=hello")
    assert resp.status_code == 302 and resp["Location"].startswith("/login/")
    assert "next=/add%3Ftext%3Dhello" in resp["Location"]


def test_shared_parts_become_one_block_without_repeats(me):
    page = me.get("/add", {"title": "A recipe", "text": "Try this https://example.com/soup", "url": "https://example.com/soup"})
    body = page.content.decode()
    assert "A recipe\nTry this https://example.com/soup</textarea>" in body
    assert 'name="name" value="A recipe"' in body


def test_add_to_todays_note_makes_it_if_needed(me, aaron):
    resp = me.post("/add", {"text": "Call the dentist", "where": "today"})
    file, created = daily.daily_note(aaron)
    assert not created and resp["Location"] == f"/n/{file.id}/"
    assert "Call the dentist" in text_of(file)


def test_add_to_todays_note_appends(me, aaron):
    file, _ = daily.daily_note(aaron)
    editing.append_to_note(aaron, file.id, "Morning")
    me.post("/add", {"text": "Evening", "where": "today"})
    assert text_of(file).index("Morning") < text_of(file).index("Evening")


def test_each_line_becomes_a_list_item(me, aaron):
    groceries = services.create_list(aaron, "Groceries")
    resp = me.post("/add", {"text": "Eggs\n- Flour\n\n  Butter ", "where": f"list:{groceries.file.id}"})
    assert resp["Location"] == f"/l/{groceries.file.id}/"
    assert [i.text for i in services.get_list(aaron, groceries.file.id).doc.items] == ["Eggs", "Flour", "Butter"]


def test_lists_offered_are_the_ones_you_can_change(me, aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    editable = services.create_list(avery, "Chores")
    readable = services.create_list(avery, "Rules")
    sharing.share(avery, editable.file, "aaron", "edit")
    sharing.share(avery, readable.file, "aaron", "read")
    body = me.get("/add?text=x").content.decode()
    offered = lambda state: f'value="list:{state.file.id}"' in body  # noqa: E731
    assert offered(groceries) and offered(editable) and not offered(readable)


def test_cant_add_to_a_list_shared_read_only(me, aaron, avery):
    rules = services.create_list(avery, "Rules")
    sharing.share(avery, rules.file, "aaron", "read")
    resp = me.post("/add", {"text": "Sneak", "where": f"list:{rules.file.id}"})
    assert resp.status_code == 400
    assert services.get_list(avery, rules.file.id).doc.items == []


def test_save_as_a_new_note(me, aaron):
    resp = me.post("/add", {"text": "https://example.com", "where": "note", "name": "Soup: the recipe"})
    file = File.objects.get(owner=aaron, kind=File.Kind.NOTE)
    assert resp["Location"] == f"/n/{file.id}/"
    assert text_of(file).strip() == "https://example.com"


def test_new_note_name_falls_back_to_the_first_line(me, aaron):
    me.post("/add", {"text": "Ideas for the garden\nTomatoes", "where": "note", "name": ""})
    assert File.objects.get(owner=aaron, kind=File.Kind.NOTE).name == "Ideas for the garden.md"


def test_nothing_to_add(me, aaron):
    resp = me.post("/add", {"text": "  ", "where": "today"})
    assert resp["Location"] == "/add" and not File.objects.filter(owner=aaron).exists()


def test_assetlinks_empty_until_configured(client, db):
    assert client.get("/.well-known/assetlinks.json").json() == []


def test_assetlinks_names_the_app(client, db, settings):
    settings.ANDROID_CERT_SHA256 = ["ab:cd"]
    [link] = client.get("/.well-known/assetlinks.json").json()
    assert link["relation"] == ["delegate_permission/common.handle_all_urls"]
    assert link["target"] == {"namespace": "android_app", "package_name": "com.crowdersoup.vjournal", "sha256_cert_fingerprints": ["AB:CD"]}
