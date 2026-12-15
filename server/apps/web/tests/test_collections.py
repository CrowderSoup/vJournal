"""Web UI for Collections: home page, sections, overlap Venn filter, tags promotion,
list stored tags, and the shared-collection confirmation warning."""

import pytest

from apps.files import collections, editing, notes, services, sharing, tags
from apps.files.models import Collection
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


def test_sidebar_tags_and_collections_home_page(me, aaron):
    ov = editing.create_note(aaron, "vFitness overview", "# vFitness overview\nPulls workouts from Strava.\n#vfitness\n").file
    editing.create_note(aaron, "vFitness - spec-ops", "Ops guide\n#vfitness/spec #cpu\n")
    editing.create_note(aaron, "vFitness - code-layout", "Layout\n#vfitness/code\n![[route.png]]\n")
    notes.create_file(aaron, None, "route.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    notes.resolve_links(aaron)
    lst = services.create_list(aaron, "vFitness launch checklist").file
    tags.add(lst, ["vfitness"])

    vfit = collections.create_collection(
        aaron,
        tag="vfitness",
        name="vFitness",
        colour="teal",
        description="Specs and run records.",
        overview_note=ov,
        hide_prefix="vFitness - ",
    )
    cpu = collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")

    # Sidebar shows Collections section and Tags place.
    page = me.get(f"/c/{vfit.id}/").content.decode()
    assert 'data-section="collections"' in page
    assert "vFitness" in page
    assert "vFitness overview" in page
    assert "Pulls workouts from Strava." in page
    assert "spec-ops" in page and "vFitness - spec-ops" not in page.split('id="main"')[1]
    assert "route.png" in page and "Embedded in code-layout" in page
    assert "vFitness launch checklist" in page
    assert "Also in" in page and "CPU" in page

    # Overlap Venn mode ("both" and "only").
    both = me.get(f"/c/{vfit.id}/?also={cpu.id}&mode=both").content.decode()
    assert "in both vFitness and CPU" in both
    assert "spec-ops" in both and "code-layout" not in both.split('id="main"')[1]

    only = me.get(f"/c/{vfit.id}/?also={cpu.id}&mode=only").content.decode()
    assert "in vFitness only" in only
    assert "code-layout" in only and "spec-ops" not in only.split('id="main"')[1]


def test_make_collection_from_tags_page_and_edit_delete(me, aaron):
    editing.create_note(aaron, "Garden plan", "Tomatoes #garden\n")
    tags_page = me.get("/tags/").content.decode()
    assert "#garden" in tags_page
    assert "Make a collection" in tags_page

    resp = me.post(
        "/collections/new",
        {"tag": "garden", "name": "Garden", "colour": "moss", "description": "Yard notes"},
    )
    assert resp.status_code == 302
    coll = Collection.objects.get(owner=aaron, tag_key="garden")
    assert resp["Location"] == f"/c/{coll.id}/"

    # Edit collection
    edit_resp = me.post(
        f"/c/{coll.id}/edit",
        {"name": "Backyard Garden", "colour": "plum", "description": "Updated", "hide_prefix": ""},
    )
    assert edit_resp.status_code == 302
    coll.refresh_from_db()
    assert coll.name == "Backyard Garden" and coll.colour == "plum"

    # Delete collection leaves notes untouched
    del_resp = me.post(f"/c/{coll.id}/delete")
    assert del_resp.status_code == 302
    assert not Collection.objects.filter(pk=coll.id).exists()


def test_note_breadcrumbs_and_shared_collection_warning(me, aaron, avery):
    cpu = collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")
    sharing.share(aaron, cpu, "avery", "edit")
    state = editing.create_note(aaron, "spec-ops", "Nightly import.\n")

    # Fetch save adding #cpu returns 409 JSON asking for confirmation.
    resp = me.post(
        f"/n/{state.file.id}/edit",
        {"text": "Nightly import.\n#cpu\n", "base_revision": "1"},
        HTTP_X_REQUESTED_WITH="fetch",
    )
    assert resp.status_code == 409
    data = resp.json()
    assert data["needs_share_confirm"] is True
    assert data["collections"][0]["name"] == "CPU"

    # Confirming saves the note and shares it with avery.
    resp2 = me.post(
        f"/n/{state.file.id}/edit",
        {"text": "Nightly import.\n#cpu\n", "base_revision": "1", "confirm_share": "1"},
        HTTP_X_REQUESTED_WITH="fetch",
    )
    assert resp2.status_code == 204
    note_page = me.get(f"/n/{state.file.id}/").content.decode()
    assert "coll-crumbs" in note_page and "CPU" in note_page


def test_list_tags_and_shared_collection_warning(me, aaron, avery):
    cpu = collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")
    sharing.share(aaron, cpu, "avery", "edit")
    lst = services.create_list(aaron, "Weekend chores").file

    # Adding #cpu without confirm_share renders confirmation page.
    warn = me.post(f"/l/{lst.id}/tags", {"add": "cpu"})
    assert warn.status_code == 200
    assert "This will share" in warn.content.decode()
    assert tags.stored(lst) == []

    # Confirming applies the tag.
    ok = me.post(f"/l/{lst.id}/tags", {"add": "cpu", "confirm_share": "1"})
    assert ok.status_code == 302
    assert tags.stored(lst) == ["cpu"]


def test_one_options_menu_and_tinted_list_rows(me, aaron):
    coll = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    checklist = services.create_list(aaron, "Launch").file
    tags.add(checklist, ["vfitness"])
    page = me.get(f"/c/{coll.id}/").content.decode()
    # One ⋯ (the top bar's, with Share…), as the native app has.
    assert page.count('aria-label="Collection options"') == 2  # its summary and its panel
    assert page.count('<details class="sheet">') == 1
    assert '<span class="badge list"><svg class="i sm"><use href="#i-list"/>' in page


def test_make_a_collection_suggests_the_prefix_and_counts_lists(me, aaron):
    editing.create_note(aaron, "vFitness - spec", "#vfitness/spec\n")
    editing.create_note(aaron, "vFitness - ops", "#vfitness\n")
    editing.create_note(aaron, "Garden", "#garden\n")
    checklist = services.create_list(aaron, "Launch").file
    tags.add(checklist, ["vfitness"])

    # The Tags page's popup gets the prefix the full-page form suggests.
    page = me.get("/tags/").content.decode()
    row = page.split('data-tag="vfitness"')[1].split(">")[0]
    assert 'data-prefix="vFitness - "' in row
    assert 'data-notes="2"' in row and 'data-lists="1"' in row  # with #vfitness/spec
    garden = page.split('data-tag="garden"')[1].split(">")[0]
    assert 'data-prefix=""' in garden

    form = me.get("/collections/new?tag=vfitness").content.decode()
    assert "2 notes and 1 list already have this tag. They'll all be in it." in form
    assert 'value="vFitness - "' in form
    empty = me.get("/collections/new?tag=nothing-yet").content.decode()
    assert "Any note, list or file with this tag will appear here." in empty
    editing.create_note(aaron, "Lonely", "#solo\n")
    assert "1 note already has this tag." in me.get("/collections/new?tag=solo").content.decode()
