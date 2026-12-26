"""Writing notes in the web UI: edit, preview, conflicts, new, move, delete."""

import pytest

from apps.files import editing, notes, services, sharing
from apps.files.models import File, Folder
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


@pytest.fixture
def plan(aaron):
    # In an old unshared folder, which tests share as they need.
    projects = Folder.objects.create(owner=aaron, name="Projects")
    return notes.create_file(aaron, projects, "Plan.md", b"# Plan\nGrow [[Tomatoes]].\n", author=aaron, ops=[editing.CREATE_OP])


def text(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def test_the_note_page_offers_edit_to_editors_only(me, client, aaron, avery, plan):
    page = me.get(f"/n/{plan.id}/").content.decode()
    assert f"/n/{plan.id}/edit" in page and "Delete note" in page and "Rename…" in page
    sharing.share(aaron, plan.folder, "avery", "read")
    client.force_login(avery)
    page = client.get(f"/n/{plan.id}/").content.decode()
    assert f"/n/{plan.id}/edit" not in page and "Delete note" not in page
    assert client.get(f"/n/{plan.id}/edit").status_code == 404


def test_edit_shows_the_text_and_saves_it(me, plan):
    page = me.get(f"/n/{plan.id}/edit").content.decode()
    assert "Grow [[Tomatoes]]." in page and 'name="base_revision" value="1"' in page
    assert "/static/web/editor.js" in page
    resp = me.post(f"/n/{plan.id}/edit", {"text": "# Plan\r\nGrow beans.\r\n", "base_revision": "1"})
    assert resp.status_code == 302 and resp["Location"] == f"/n/{plan.id}/"
    assert text(plan) == "# Plan\nGrow beans.\n"


def test_the_note_page_can_edit_without_leaving(me, plan):
    """Edit fetches a fragment and saves in place, so the address stays the note."""
    page = me.get(f"/n/{plan.id}/").content.decode()
    assert "data-edit" in page and f'href="/n/{plan.id}/edit"' in page
    fragment = me.get(f"/n/{plan.id}/edit", HTTP_X_REQUESTED_WITH="fetch")
    body = fragment.content.decode()
    assert fragment.status_code == 200 and "<html" not in body.lower()
    assert "Grow [[Tomatoes]]." in body and f'data-note-url="/n/{plan.id}/"' in body
    saved = me.post(
        f"/n/{plan.id}/edit",
        {"text": "beans\n", "base_revision": "1"},
        HTTP_X_REQUESTED_WITH="fetch",
    )
    assert saved.status_code == 204 and saved.content == b""
    assert text(plan) == "beans\n"


def test_a_fetch_conflict_stays_a_fragment(me, aaron, plan):
    editing.append_to_note(aaron, plan.id, "- added by an agent")
    resp = me.post(
        f"/n/{plan.id}/edit",
        {"text": "my version", "base_revision": "1"},
        HTTP_X_REQUESTED_WITH="fetch",
    )
    page = resp.content.decode()
    assert resp.status_code == 409 and "<html" not in page.lower()
    assert "changed while you were editing" in page and "my version" in page
    assert text(plan).endswith("- added by an agent\n")


def test_a_stale_save_shows_both_versions_and_writes_nothing(me, aaron, plan):
    editing.append_to_note(aaron, plan.id, "- added by an agent")
    resp = me.post(f"/n/{plan.id}/edit", {"text": "my version", "base_revision": "1"})
    assert resp.status_code == 409
    page = resp.content.decode()
    assert "changed while you were editing" in page
    assert "my version" in page and "- added by an agent" in page
    assert '<div class="added"><span aria-hidden="true">+</span> - added by an agent</div>' in page
    assert 'name="base_revision" value="2"' in page  # saving again replaces theirs, knowingly
    assert text(plan).endswith("- added by an agent\n")
    assert me.post(f"/n/{plan.id}/edit", {"text": "my version", "base_revision": "2"}).status_code == 302
    assert text(plan) == "my version"


def test_an_editor_on_a_shared_folder_can_edit(client, aaron, avery, plan):
    sharing.share(aaron, plan.folder, "avery", "edit")
    client.force_login(avery)
    assert client.post(f"/n/{plan.id}/edit", {"text": "ours\n", "base_revision": "1"}).status_code == 302
    assert text(plan) == "ours\n"
    assert plan.revisions.get(number=2).author == avery


def test_preview_renders_like_the_note_page(me, aaron, plan):
    editing.create_note(aaron, "Tomatoes", "")
    resp = me.post(f"/n/{plan.id}/preview", {"text": "# Plan\nSee [[Tomatoes]] and <script>x</script>\n"})
    html = resp.json()["html"]
    assert '<a class="wikilink" href="/n/' in html or 'href="/n/' in html
    assert "<script>" not in html
    assert resp.json()["title"] == "Plan"


def test_new_note_opens_the_editor(me, aaron, avery):
    folder = sharing.create_folder(aaron, "Ideas", usernames=["avery"])
    resp = me.post("/notes/new", {"name": "Garden", "folder": str(folder.id)})
    made = File.objects.get(owner=aaron, name="Garden.md")
    assert resp["Location"] == f"/n/{made.id}/?edit=1" and made.path == "Ideas/Garden.md"
    me.post("/notes/new", {"name": "Lawn"})
    assert File.objects.get(owner=aaron, name="Lawn.md").folder is None
    assert "data-edit" in me.get(resp["Location"]).content.decode()


def test_new_note_from_a_template(me, aaron):
    editing.create_note(aaron, "project", "# {{title}}\n#template\n")
    assert "Project template" in me.get("/new").content.decode()
    me.post("/notes/new", {"name": "Shed", "template": "project"})
    assert text(File.objects.get(name="Shed.md")) == "# Shed\n"


def test_new_note_with_a_taken_name_gets_a_number(me, aaron):
    editing.create_note(aaron, "Garden", "")
    me.post("/notes/new", {"name": "Garden"})
    assert File.objects.filter(owner=aaron, name="Garden 2.md").exists()


def test_a_name_with_a_colon_says_why(me, aaron):
    resp = me.post("/notes/new", {"name": "Soup: the recipe"}, follow=True)
    assert "can&#x27;t contain" in resp.content.decode()


def test_new_note_in_a_folder_shared_with_me(client, aaron, avery):
    trips = sharing.create_folder(aaron, "Trips", usernames=["avery"])
    client.force_login(avery)
    client.post("/notes/new", {"name": "Packing", "folder": str(trips.id)})
    made = File.objects.get(name="Packing.md")
    assert made.owner == aaron and made.path == "Trips/Packing.md"


def test_move_and_delete_and_restore(me, plan):
    resp = me.post(f"/n/{plan.id}/move", {"path": "Archive/Old plan"}, follow=True)
    assert "Folders are only for sharing" in resp.content.decode()
    resp = me.post(f"/n/{plan.id}/move", {"path": "Old plan"}, follow=True)
    assert "Renamed to Old plan" in resp.content.decode()
    plan.refresh_from_db()
    assert plan.path == "Old plan.md"

    resp = me.post(f"/n/{plan.id}/delete")
    assert resp["Location"] == "/notes/"
    deleted = me.get("/deleted").content.decode()
    assert "Old plan" in deleted and f"/n/{plan.id}/restore" in deleted
    assert me.post(f"/n/{plan.id}/restore")["Location"] == f"/n/{plan.id}/"


def test_a_deleted_note_offers_undo_where_you_came_from(me, plan):
    page = me.get(f"/n/{plan.id}/", HTTP_REFERER="http://testserver/search/?tag=garden").content.decode()
    assert 'aria-label="Back to #garden"' in page and 'name="next" value="/search/?tag=garden"' in page
    gone = me.post(f"/n/{plan.id}/delete", {"base_revision": "1", "next": "/search/?tag=garden"}, follow=True)
    assert gone.redirect_chain[-1][0] == "/search/?tag=garden"
    assert "“Plan” deleted" in gone.content.decode()
    me.post(f"/n/{plan.id}/restore", {"undo": "1"})
    plan.refresh_from_db()
    assert plan.deleted_at is None
    # Never off this site.
    assert me.post(f"/n/{plan.id}/delete", {"next": "https://evil.example/"})["Location"].startswith("/")


def test_a_note_that_changed_since_is_not_deleted_unseen(me, aaron, plan):
    editing.append_to_note(aaron, plan.id, "- added by an agent")
    page = me.post(f"/n/{plan.id}/delete", {"base_revision": "1"}, follow=True).content.decode()
    assert "changed somewhere else, so it was kept" in page
    plan.refresh_from_db()
    assert plan.deleted_at is None


def test_back_says_where_it_goes(me, aaron, avery, plan):
    def back(referer):
        page = me.get(f"/n/{plan.id}/", HTTP_REFERER=referer).content.decode()
        return page.split('class="notebar-back" href="')[1].split('"')[0], page.split('Back to ')[1].split('"')[0]

    lst = services.create_list(aaron, "Seeds").file
    secret = services.create_list(avery, "Surprise party").file
    assert back("http://testserver/") == ("/", "Home")
    assert back("http://testserver/inbox/") == ("/inbox/", "Inbox")
    assert back(f"http://testserver/l/{lst.id}/") == (f"/l/{lst.id}/", "Seeds")
    default = back("")
    assert default[1] == "Notes"
    # Another site, this page itself, or something that isn't yours to name.
    for other in ("https://evil.example/inbox/", f"http://testserver/n/{plan.id}/", f"http://testserver/l/{secret.id}/"):
        assert back(other) == default


def test_only_owners_move_or_delete(client, aaron, avery, plan):
    sharing.share(aaron, plan.folder, "avery", "edit")
    client.force_login(avery)
    page = client.get(f"/n/{plan.id}/").content.decode()
    assert "Delete note" not in page and "Rename…" not in page
    client.post(f"/n/{plan.id}/delete")
    plan.refresh_from_db()
    assert plan.deleted_at is None


def test_the_editor_hides_the_bottom_bar(me, plan):
    page = me.get(f"/n/{plan.id}/edit").content.decode()
    assert 'class="editing"' in page and 'form="editor"' in page


def test_the_editor_uses_the_notes_title(me, aaron):
    made = editing.create_note(aaron, "my.md.notes", "---\ntitle: The garden\n---\nSeeds.\n")
    page = me.get(f"/n/{made.file.id}/edit").content.decode()
    assert "Editing The garden" in page and "my.md.notes" not in page.split("<textarea", 1)[0]
    me.post(f"/n/{made.file.id}/delete")
    assert "my.md.notes" in me.get("/deleted").content.decode()


def test_renaming_a_note_in_a_shared_folder_leaves_it_there(me, aaron, avery):
    sharing.create_folder(aaron, "Trips", usernames=["avery"])
    note = editing.create_note(aaron, "Shared/aaron/Trips/Plan", "").file
    assert 'name="path" value="Plan"' in me.get(f"/n/{note.id}/").content.decode()
    me.post(f"/n/{note.id}/move", {"path": "Route"})
    note.refresh_from_db()
    assert (note.name, note.folder.name) == ("Route.md", "Trips")
    # A path still moves it.
    me.post(f"/n/{note.id}/move", {"path": "Notes/Route"})
    note.refresh_from_db()
    assert note.folder is None
