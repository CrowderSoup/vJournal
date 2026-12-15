"""The web Inbox and filing (vTodo #609)."""

import pytest

from apps.files import collections, editing, services, sharing, tags
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron", first_name="Aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery", first_name="Avery")


@pytest.fixture
def me(client, aaron):
    client.force_login(aaron)
    return client


def body(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def test_inbox_shows_in_the_sidebar_once_there_is_a_collection(me, aaron):
    editing.create_note(aaron, "Garden plan", "Tomatoes\n")
    assert 'href="/inbox/"' not in me.get("/notes/").content.decode()
    collections.create_collection(aaron, tag="vfitness", name="vFitness")
    side = me.get("/notes/").content.decode()
    assert 'href="/inbox/"' in side
    page = me.get("/inbox/").content.decode()
    assert "Garden plan" in page.split('id="main"')[1]
    assert 'name="files"' in page and "Add to collection" in page


def test_bulk_add_from_the_inbox_and_take_out_from_select(me, aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    a = editing.create_note(aaron, "Plan A", "A\n").file
    b = editing.create_note(aaron, "Plan B", "B\n").file
    lst = services.create_list(aaron, "Checklist").file

    r = me.post(
        "/collections/file",
        {"action": "add", "collection": str(vfit.id), "files": [str(a.id), str(b.id), str(lst.id)], "section": "spec", "next": "/inbox/"},
    )
    assert r.status_code == 302 and r["Location"] == "/inbox/"
    assert "vfitness/spec" in body(a) and "vfitness/spec" in body(b)
    assert tags.stored(lst) == ["vfitness/spec"]
    assert "Nothing to file" in me.get("/inbox/").content.decode()

    page = me.get(f"/c/{vfit.id}/select").content.decode()
    assert "Plan A" in page and "Checklist" in page and "Take out of vFitness" in page
    r = me.post("/collections/file", {"action": "remove", "collection": str(vfit.id), "files": [str(a.id), str(lst.id)], "next": f"/c/{vfit.id}/"})
    assert r["Location"] == f"/c/{vfit.id}/"
    assert "vfitness" not in body(a) and tags.stored(lst) == []
    assert "vfitness/spec" in body(b)


def test_note_page_files_singly_and_shared_collection_confirms(me, aaron, avery):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    sharing.share(aaron, vfit, "avery", "read")
    note = editing.create_note(aaron, "Plan", "Body\n").file
    page = me.get(f"/n/{note.id}/").content.decode()
    assert "Add to collection" in page and 'action="/collections/file"' in page

    asked = me.post("/collections/file", {"action": "add", "collection": str(vfit.id), "files": [str(note.id)], "next": f"/n/{note.id}/"})
    assert asked.status_code == 200
    assert "This will share" in asked.content.decode() and 'name="confirm_share"' in asked.content.decode()
    assert body(note) == "Body\n"

    done = me.post(
        "/collections/file",
        {"action": "add", "collection": str(vfit.id), "files": [str(note.id)], "next": f"/n/{note.id}/", "confirm_share": "1"},
    )
    assert done["Location"] == f"/n/{note.id}/"
    page = me.get(f"/n/{note.id}/").content.decode()
    assert "Take out" in page


def test_others_cant_file_into_my_collection_and_next_stays_local(client, aaron, avery):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    theirs = editing.create_note(avery, "Theirs", "x\n").file
    client.force_login(avery)
    assert client.post("/collections/file", {"collection": str(vfit.id), "files": [str(theirs.id)]}).status_code == 403
    client.force_login(aaron)
    mine = editing.create_note(aaron, "Mine", "x\n").file
    r = client.post("/collections/file", {"collection": str(vfit.id), "files": [str(mine.id)], "next": "https://evil.example/"})
    assert r["Location"] == "/inbox/"


def test_the_sidebar_counts_the_inbox_without_loading_it(me, aaron, monkeypatch):
    collections.create_collection(aaron, tag="vfitness", name="vFitness")
    editing.create_note(aaron, "Garden plan", "Tomatoes\n")
    editing.create_note(aaron, "Pond", "Fish\n")

    def boom(user):
        raise AssertionError("the sidebar loaded the whole Inbox")

    monkeypatch.setattr(collections, "unfiled", boom)
    side = me.get("/notes/").content.decode()
    link = side.split('href="/inbox/"')[1].split("</a>")[0]
    assert '<span class="frame-count">2</span>' in link


def test_drop_prefix_previews_then_renames(me, aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness", hide_prefix="vFitness - ")
    spec = editing.create_note(aaron, "vFitness - spec-ops", "#vfitness/spec\n").file
    index = editing.create_note(aaron, "Index", "[[vFitness - spec-ops]]\n").file
    from apps.files import notes

    notes.resolve_links(aaron)
    assert "Drop “vFitness - ” from names" in me.get(f"/c/{vfit.id}/").content.decode()
    page = me.get(f"/c/{vfit.id}/drop-prefix").content.decode()
    assert "spec-ops" in page and "was vFitness - spec-ops" in page and "Rename 1 note" in page
    spec.refresh_from_db()
    assert spec.name == "vFitness - spec-ops.md"  # a preview changes nothing

    r = me.post(f"/c/{vfit.id}/drop-prefix")
    assert r["Location"] == f"/c/{vfit.id}/"
    spec.refresh_from_db()
    assert spec.name == "spec-ops.md"
    assert body(index) == "[[spec-ops]]\n"


def test_add_to_collection_offers_only_the_ones_it_isnt_in(me, aaron):
    collections.create_collection(aaron, tag="vfitness", name="vFitness")
    collections.create_collection(aaron, tag="cpu", name="CPU")
    note = editing.create_note(aaron, "Plan", "#vfitness\n").file
    page = me.get(f"/n/{note.id}/").content.decode()
    add = page.split('class="filing-add"')[1].split("</form>")[0]
    assert ">CPU</option>" in add and ">vFitness</option>" not in add

    both = editing.create_note(aaron, "Both", "#vfitness #cpu\n").file
    page = me.get(f"/n/{both.id}/").content.decode()
    assert '<form class="filing-add"' not in page and "It's in all your collections." in page
