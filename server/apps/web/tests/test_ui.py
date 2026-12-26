import json
import re

import pytest

from apps.files import services, sharing
from apps.files.models import File, Folder
from apps.users.models import User

FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron", first_name="Aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def me(client, aaron):
    client.force_login(aaron)
    return client


@pytest.fixture
def groceries(aaron):
    state = services.create_list(aaron, "Groceries")
    return services.edit_list(
        aaron, state.file.id, [{"op": "add", "text": "Bananas", "section": "Produce"}, {"op": "add", "text": "Milk"}]
    )


def item(state, text):
    return next(i for i in state.doc.items if i.text == text)


def op_url(state):
    return f"/l/{state.file.id}/op"


def list_data(page: str) -> dict:
    """The list the page hands @vjournal/list (json_script)."""
    return json.loads(re.search(r'<script id="list-data" type="application/json">(.*?)</script>', page, re.S).group(1))


def post_ops(client, state, ops):
    return client.post(op_url(state), json.dumps({"ops": ops}), content_type="application/json", **FETCH)


# --- home ------------------------------------------------------------------


def test_home_lists_yours_and_shared(me, aaron, avery):
    services.create_list(aaron, "Groceries")
    theirs = services.create_list(avery, "Art supplies")
    sharing.share(avery, theirs.file, "aaron", "read")
    page = me.get("/lists/").content.decode().split('id="main"')[1]
    # Theirs is on the Lists tab too, below yours, saying whose it is.
    assert page.index("Groceries") < page.index("Shared with you") < page.index("Art supplies")
    assert "avery's · read-only" in page
    shared = me.get("/shared/").content.decode().split('id="main"')[1]
    assert 'href="/shared/?path=Shared%2Favery"' in shared and "1 list" in shared
    home = me.get("/").content.decode()
    assert "Groceries" in home and "Art supplies" in home  # quick buttons and the drawer


def test_create_a_list_and_land_on_it(me, aaron):
    resp = me.post("/lists/new", {"title": "Packing"})
    file = File.objects.get(owner=aaron)
    assert resp.status_code == 302 and resp["Location"] == f"/l/{file.id}/"
    assert "Packing" in me.get(resp["Location"]).content.decode()


def test_create_a_list_in_a_folder_shared_with_you(client, aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    client.force_login(avery)
    assert "Shared/aaron/Household" in client.get("/new").content.decode()  # offered in the folder picker
    client.post("/lists/new", {"title": "Costco", "folder": str(home.id)})
    assert File.objects.get(name="Costco.list").owner == aaron


def test_a_taken_list_name_gets_a_number(me, aaron):
    me.post("/lists/new", {"title": "Groceries"})
    me.post("/lists/new", {"title": "Groceries"})
    assert sorted(File.objects.filter(owner=aaron).values_list("name", flat=True)) == [
        "Groceries 2.list",
        "Groceries.list",
    ]


def test_create_folder(me, aaron, avery):
    resp = me.post("/folders/new", {"name": "Household", "share_with": ""}, follow=True)
    assert "say who to share it with" in resp.content.decode() and not Folder.objects.exists()
    resp = me.post("/folders/new", {"name": "Household", "share_with": "avery, nobody"}, follow=True)
    assert "nobody called" in resp.content.decode() and not Folder.objects.exists()

    resp = me.post("/folders/new", {"name": "Household", "share_with": "avery"})
    home = Folder.objects.get(owner=aaron)
    assert home.name == "Household" and resp["Location"] == "/shared/?path=Shared%2Faaron%2FHousehold"
    assert [s.user for s in sharing.shares_of(aaron, home)] == [avery]
    resp = me.post("/folders/new", {"name": "Household", "share_with": "avery"}, follow=True)
    assert "already a folder" in resp.content.decode()


def test_a_failed_create_keeps_the_folder_you_picked(me, aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    resp = me.post("/lists/new", {"title": "", "folder": str(home.id)})
    assert resp["Location"] == f"/new?folder={home.id}"


def test_a_folder_made_inside_another_lands_there(me, aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    page = me.get(f"/new?folder={home.id}").content.decode()
    assert 'name="parent"' in page and f'<option value="{home.id}" selected>Shared/aaron/Household</option>' in page
    resp = me.post("/folders/new", {"name": "Pantry", "parent": str(home.id)})  # shared through its parent
    pantry = Folder.objects.get(name="Pantry")
    assert pantry.parent == home and pantry.owner == aaron
    assert resp["Location"] == "/shared/?path=Shared%2Faaron%2FHousehold%2FPantry"


def test_a_name_with_dots_keeps_them(me, aaron):
    from django.template import Context, Template

    services.create_list(aaron, "Q3.list")
    assert "Q3.list" in me.get("/lists/").content.decode()
    rendered = Template("{% load names %}{{ name|stripsuffix:'.list' }}").render(Context({"name": "Q3.list.list"}))
    assert rendered == "Q3.list"


# --- the list page --------------------------------------------------------------


def test_list_page_hands_the_list_to_the_view(me, groceries):
    page = me.get(f"/l/{groceries.file.id}/").content.decode()
    data = list_data(page)
    assert data["title"] == "Groceries" and data["can_edit"] and data["revision"] == 2
    assert [(i["text"], i["section"]) for i in data["items"]] == [("Milk", None), ("Bananas", "Produce")]
    assert "web/list" in page and "data-add-bar" in page


def test_the_view_sends_ops_as_json(me, groceries):
    milk = item(groceries, "Milk")
    resp = post_ops(me, groceries, [{"op": "check", "id": milk.id}, {"op": "add", "text": "Eggs", "section": "Dairy"}])
    data = resp.json()
    assert resp.status_code == 200 and data["revision"] == 3
    assert [(i["text"], i["checked"], i["section"]) for i in data["items"]] == [
        ("Milk", True, None),
        ("Bananas", False, "Produce"),
        ("Eggs", False, "Dairy"),
    ]


def test_the_view_drags_an_item_into_place(me, groceries):
    milk = item(groceries, "Milk")
    data = post_ops(me, groceries, [{"op": "move", "id": milk.id, "section": "Produce", "position": 0}]).json()
    assert [(i["text"], i["section"]) for i in data["items"]] == [("Milk", "Produce"), ("Bananas", "Produce")]


def test_bad_json_ops_are_refused(me, groceries):
    assert post_ops(me, groceries, [{"op": "rename", "id": "nope", "text": "x"}]).json()["error"]
    assert post_ops(me, groceries, []).status_code == 400
    resp = me.post(op_url(groceries), "not json", content_type="application/json", **FETCH)
    assert resp.status_code == 400


def test_tapping_without_javascript_redirects_back(me, groceries):
    milk = item(groceries, "Milk")
    resp = me.post(op_url(groceries), {"op": "toggle", "id": milk.id, "checked": "0"})
    assert resp.status_code == 302 and resp["Location"] == f"/l/{groceries.file.id}/"
    assert item(services.get_list(groceries.file.owner, groceries.file.id), "Milk").checked


def test_tapping_in_the_background_returns_the_new_items(me, groceries):
    milk = item(groceries, "Milk")
    resp = me.post(op_url(groceries), {"op": "toggle", "id": milk.id, "checked": "0"}, **FETCH)
    data = resp.json()
    assert data["revision"] == 3
    assert next(i for i in data["items"] if i["id"] == milk.id)["checked"]


def test_a_stale_double_tap_doesnt_flip_it_back(me, groceries):
    milk = item(groceries, "Milk")
    for _ in range(2):  # both taps were made on a page showing it unchecked
        me.post(op_url(groceries), {"op": "toggle", "id": milk.id, "checked": "0"}, **FETCH)
    assert item(services.get_list(groceries.file.owner, groceries.file.id), "Milk").checked


def test_add_rename_move_remove_and_clear(me, groceries):
    url = op_url(groceries)
    me.post(url, {"op": "add", "text": "Cheese", "new_section": "Dairy"}, **FETCH)
    state = services.get_list(groceries.file.owner, groceries.file.id)
    cheese = item(state, "Cheese")
    assert cheese.section == "Dairy"
    me.post(url, {"op": "rename", "id": cheese.id, "text": "Cheddar"}, **FETCH)
    me.post(url, {"op": "move", "id": cheese.id, "section": "Produce", "new_section": ""}, **FETCH)
    me.post(url, {"op": "toggle", "id": cheese.id, "checked": "0"}, **FETCH)
    data = me.post(url, {"op": "clear_checked"}, **FETCH).json()
    assert "Cheddar" not in [i["text"] for i in data["items"]]
    me.post(url, {"op": "remove", "id": item(groceries, "Milk").id}, **FETCH)
    me.post(url, {"op": "set_title", "title": "Store run"}, **FETCH)
    final = services.get_list(groceries.file.owner, groceries.file.id)
    assert final.doc.title == "Store run" and [i.text for i in final.doc.items] == ["Bananas"]


def test_a_pasted_list_adds_one_item_per_line(me, groceries):
    text = "- Eggs\r\n* [ ] Butter\n\n1. A very long item about the good bread from the bakery, not the sliced kind\n"
    me.post(op_url(groceries), {"op": "add", "text": text, "section": "Dairy"}, **FETCH)
    state = services.get_list(groceries.file.owner, groceries.file.id)
    added = [i for i in state.doc.items if i.section == "Dairy"]
    assert [i.text for i in added] == [
        "Eggs",
        "Butter",
        "A very long item about the good bread from the bakery, not the sliced kind",
    ]


def test_one_item_keeps_its_dash(me, groceries):
    me.post(op_url(groceries), {"op": "add", "text": "- not a bullet"}, **FETCH)
    assert item(services.get_list(groceries.file.owner, groceries.file.id), "- not a bullet")


def test_a_line_break_in_a_rename_becomes_a_space(me, groceries):
    milk = item(groceries, "Milk")
    me.post(op_url(groceries), {"op": "rename", "id": milk.id, "text": "Oat milk,\n the barista one"}, **FETCH)
    assert item(services.get_list(groceries.file.owner, groceries.file.id), "Oat milk, the barista one")


def test_add_a_note_to_an_item_and_find_your_way_back(me, groceries):
    milk = item(groceries, "Milk")
    resp = me.post(op_url(groceries), {"op": "note", "id": milk.id})
    note = File.objects.get(name="Milk.md")
    assert resp.status_code == 302 and resp["Location"] == f"/n/{note.id}/?edit=1"
    me.post(f"/n/{note.id}/edit", {"text": '---\nlist: "[[Groceries]]"\n---\nOat, the barista one.', "base_revision": "1"})

    page = me.get(f"/l/{groceries.file.id}/").content.decode()
    assert list_data(page)["notes"] == {milk.id: {"href": f"/n/{note.id}/", "snippet": "Oat, the barista one."}}
    # Asking again opens it, no editor.
    assert me.post(op_url(groceries), {"op": "note", "id": milk.id})["Location"] == f"/n/{note.id}/"

    note_page = me.get(f"/n/{note.id}/").content.decode()
    assert f'class="from-list" href="/l/{groceries.file.id}/"' in note_page and "Groceries · Milk" in note_page

    me.post(op_url(groceries), {"op": "set_note", "id": milk.id, "note": ""}, **FETCH)
    # The item no longer links to the note. The drawer still lists the note.
    assert list_data(me.get(f"/l/{groceries.file.id}/").content.decode())["notes"] == {}
    assert File.objects.filter(pk=note.id, deleted_at__isnull=True).exists()


def test_a_reader_sees_the_note_but_cant_add_one(client, aaron, avery, groceries):
    from apps.files import item_notes

    note = item_notes.note_for_item(aaron, groceries.file.id, item(groceries, "Milk").id)
    sharing.share(aaron, groceries.file, "avery", "read")
    client.force_login(avery)
    data = list_data(client.get(f"/l/{groceries.file.id}/").content.decode())
    assert not data["can_edit"] and data["notes"][item(groceries, "Milk").id]["href"] == f"/n/{note.id}/"
    assert client.get(f"/n/{note.id}/").status_code == 200
    resp = client.post(op_url(groceries), {"op": "note", "id": item(groceries, "Bananas").id}, follow=True)
    assert "read this list but not edit it" in resp.content.decode()


def test_bad_edits_come_back_as_messages(me, groceries):
    resp = me.post(op_url(groceries), {"op": "add", "text": "  "}, **FETCH)
    assert resp.status_code == 400 and "empty" in resp.json()["error"]
    resp = me.post(op_url(groceries), {"op": "add", "text": "  "}, follow=True)
    assert "empty" in resp.content.decode()


def test_items_endpoint_for_refreshing(me, groceries):
    data = me.get(f"/l/{groceries.file.id}/items").json()
    assert data["revision"] == 2 and "Bananas" in [i["text"] for i in data["items"]]


def test_read_only_viewers_see_no_controls_and_cant_post(client, aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "read")
    client.force_login(avery)
    page = client.get(f"/l/{groceries.file.id}/").content.decode()
    assert "Read-only" in page and "data-add-bar" not in page and 'name="op"' not in page
    assert not list_data(page)["can_edit"]
    resp = client.post(op_url(groceries), {"op": "add", "text": "Sneaky"}, **FETCH)
    assert resp.status_code == 400


def test_delete_is_one_tap_and_an_undo(me, groceries):
    page = me.get(f"/l/{groceries.file.id}/").content.decode()
    assert "Delete list" in page and "data-toast" not in page

    gone = me.post(f"/l/{groceries.file.id}/delete", follow=True)
    assert gone.redirect_chain[-1][0] == "/lists/"
    landed = gone.content.decode()
    assert "“Groceries” deleted" in landed and f'action="/l/{groceries.file.id}/restore"' in landed
    assert f'href="/l/{groceries.file.id}/"' not in landed
    assert "data-toast" not in me.get("/lists/").content.decode()  # said once
    assert File.objects.get(pk=groceries.file.id).deleted_at is not None
    assert me.get(f"/l/{groceries.file.id}/").status_code == 404
    assert me.get(f"/l/{groceries.file.id}/items").status_code == 404
    assert me.get(f"/share/list/{groceries.file.id}/").status_code == 404

    back = me.post(f"/l/{groceries.file.id}/restore", {"undo": "1"}, follow=True).content.decode()
    assert "Bananas" in back and "List restored." not in back
    assert File.objects.get(pk=groceries.file.id).deleted_at is None


def test_recently_deleted_lets_the_owner_restore(me, client, aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    me.post(f"/l/{groceries.file.id}/delete")
    me.get("/lists/")  # which offers its Undo
    assert f'/l/{groceries.file.id}/' not in me.get("/").content.decode()

    client.force_login(avery)
    assert f'/l/{groceries.file.id}/' not in client.get("/").content.decode()
    assert client.get(f"/l/{groceries.file.id}/").status_code == 404
    assert client.post(f"/l/{groceries.file.id}/restore").status_code == 404
    assert "Groceries" not in client.get("/deleted").content.decode()

    client.force_login(User.objects.create_user("rosa"))
    assert client.post(f"/l/{groceries.file.id}/restore").status_code == 404

    client.force_login(aaron)
    page = client.get("/deleted").content.decode()
    assert "Recently deleted" in page and "Groceries" in page and "Restore" in page
    restored = client.post(f"/l/{groceries.file.id}/restore", follow=True)
    assert "List restored." in restored.content.decode() and "Bananas" in restored.content.decode()
    assert File.objects.get(pk=groceries.file.id).deleted_at is None
    assert f'/l/{groceries.file.id}/' in client.get("/").content.decode()
    client.force_login(avery)
    assert f'/l/{groceries.file.id}/' in client.get("/").content.decode()
    assert "Bananas" in client.get(f"/l/{groceries.file.id}/").content.decode()


def test_an_editor_sees_no_delete_and_cant_delete(client, aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    client.force_login(avery)
    page = client.get(f"/l/{groceries.file.id}/").content.decode()
    assert "Delete list" not in page and "data-add-bar" in page
    resp = client.post(f"/l/{groceries.file.id}/delete", follow=True)
    assert "only the owner" in resp.content.decode()
    assert File.objects.filter(pk=groceries.file.id).exists()


def test_strangers_get_404s(client, avery, groceries):
    client.force_login(avery)
    assert client.get(f"/l/{groceries.file.id}/").status_code == 404
    assert client.post(op_url(groceries), {"op": "clear_checked"}).status_code == 404
    assert client.post(f"/l/{groceries.file.id}/delete").status_code == 404
    assert client.get(f"/l/{groceries.file.id}/items").status_code == 404


def test_signed_out_people_are_sent_to_sign_in(client, groceries):
    resp = client.get(f"/l/{groceries.file.id}/")
    assert resp.status_code == 302 and resp["Location"].startswith("/login/")


# --- sharing --------------------------------------------------------------------


def test_share_page_adds_and_removes_people(me, avery, groceries):
    url = f"/share/list/{groceries.file.id}/"
    page = me.post(url, {"username": "Avery", "role": "read"}, follow=True).content.decode()
    assert "Shared with avery (read)" in page
    assert "Remove" in page
    page = me.post(url, {"action": "remove", "username": "avery"}, follow=True).content.decode()
    assert "avery no longer has access" in page and "Only you can see this" in page


def test_share_page_explains_unknown_people(me, groceries):
    page = me.post(f"/share/list/{groceries.file.id}/", {"username": "nobody"}, follow=True).content.decode()
    assert "sign in once" in page


def test_folder_share_page(me, aaron, avery):
    rosa = User.objects.create_user("rosa")
    home = sharing.create_folder(aaron, "Household", usernames=["rosa"])
    groceries = services.create_list(aaron, "Groceries", folder=home)
    page = me.get(f"/share/folder/{home.id}/").content.decode()
    assert 'href="/shared/?path=Shared%2Faaron%2FHousehold"' in page  # back to the folder, not home
    me.post(f"/share/folder/{home.id}/", {"username": "avery", "role": "edit"})
    assert [s.user for s in sharing.shares_of(aaron, home)] == [avery, rosa]

    me.post(f"/share/folder/{home.id}/", {"username": "rosa", "action": "remove"})
    resp = me.post(f"/share/folder/{home.id}/", {"username": "avery", "action": "remove"}, follow=True)
    # The last share went, so the folder did too, and its list is aaron's own.
    assert resp.redirect_chain[-1][0] == "/shared/" and "Nobody shares Household now" in resp.content.decode()
    assert not Folder.objects.exists()
    groceries.file.refresh_from_db()
    assert groceries.file.folder is None


def test_only_the_owner_gets_a_share_page(client, aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    client.force_login(avery)
    assert client.get(f"/share/list/{groceries.file.id}/").status_code == 404
    assert "Share…" not in client.get(f"/l/{groceries.file.id}/").content.decode()


def test_the_shared_tab_lists_what_you_share(me, aaron, avery):
    sharing.create_folder(aaron, "Household", usernames=["avery"])
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "avery", "read")
    main = me.get("/shared/").content.decode().split('id="main"')[1]
    you_share = main.split("You share")[1]
    assert 'href="/shared/?path=Shared%2Faaron%2FHousehold"' in you_share and "With avery<" in you_share
    assert f'href="/l/{groceries.file.id}/"' in you_share and "With avery (read-only)" in you_share
    # Your own shared list stays on the Lists tab too.
    assert "Groceries" in me.get("/lists/").content.decode()


def test_a_list_edited_as_markdown(me, avery, aaron, groceries, client):
    lst = groceries.file
    url = f"/l/{lst.id}/markdown"
    assert f'href="{url}"' in me.get(f"/l/{lst.id}/").content.decode()
    page = me.get(url).content.decode()
    assert "Editing as Markdown" in page and "title: Groceries" in page and 'id="items"' not in page

    text = "---\ntype: list\ntitle: Food\n---\n- [ ] Tea\n"
    saved = me.post(url, {"text": text, "base_revision": groceries.revision}, **FETCH)
    assert (saved.status_code, saved["X-Revision"]) == (204, str(groceries.revision + 1))
    now = services.get_list(aaron, lst.id)
    assert (now.doc.title, [i.text for i in now.doc.items]) == ("Food", ["Tea"])

    # A stale save and one that isn't a list change nothing, and say why.
    stale = me.post(url, {"text": text, "base_revision": groceries.revision}, **FETCH)
    assert stale.status_code == 409 and stale.json()["changed"]
    bad = me.post(url, {"text": text + "prose\n", "base_revision": now.revision}, **FETCH)
    assert bad.status_code == 400 and "a list can only hold" in bad.json()["error"]
    assert services.get_list(aaron, lst.id).revision == now.revision

    sharing.share(aaron, lst, "avery", "read")
    client.force_login(avery)
    reader = client.get(url).content.decode()
    assert "data-readonly" in reader and "base_revision" not in reader
    assert client.post(url, {"text": text, "base_revision": now.revision}).status_code == 403


def test_someone_elses_list_has_no_markdown_page(client, avery, groceries):
    client.force_login(avery)
    assert client.get(f"/l/{groceries.file.id}/markdown").status_code == 404


def test_a_renamed_list_goes_by_its_title_everywhere(me, aaron, groceries):
    file = groceries.file
    text = "---\ntype: list\ntitle: Weekly shop\n---\n\n- [ ] Eggs\n"
    services.write_list(aaron, file.id, text, base_revision=file.revision)
    for url in ("/", "/lists/", "/search/?q=weekly"):
        page = me.get(url, follow=True).content.decode()
        assert "Weekly shop" in page, url


def test_list_titles_fall_back_to_file_names(aaron, groceries, monkeypatch):
    from apps.files import syncjournal

    file = groceries.file

    def down(keys):
        raise OSError("storage is down")

    monkeypatch.setattr(syncjournal, "_LIST_TITLES", {})
    monkeypatch.setattr("apps.files.storage.LocalFileStore.get_many", lambda self, keys: down(keys))
    assert syncjournal.list_titles([file]) == {file.pk: "Groceries"}
