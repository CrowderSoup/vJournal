import pytest

from apps.files import notes, sharing
from apps.files.models import File, Folder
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


def note(owner, path, data):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    data = data.encode() if isinstance(data, str) else data
    return notes.create_file(owner, folder, name, data, author=owner, ops=[{"op": "import"}])


@pytest.fixture
def vault(aaron):
    note(aaron, "Home.md", "---\ntitle: Home base\nstatus: draft\ntags: [start]\n---\n# Hi\nGo to [[Plan]]. ![[pic.png]]\n")
    note(aaron, "Projects/Plan.md", "# Plan\nBack [[Home]]. #project\n")
    note(aaron, "Projects/Deep/Inner.md", "inner")
    note(aaron, "Projects/pic.png", b"\x89PNG")
    note(aaron, "Projects/page.html", b"<script>alert(1)</script>")
    note(aaron, "Projects/icon.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
    notes.resolve_links(aaron)
    return aaron


def file(name):
    return File.objects.get(name=name)


def test_notes_need_sign_in(client, vault):
    assert client.get("/notes/").status_code == 302
    assert client.get(f"/n/{file('Home.md').id}/").status_code == 302
    assert client.get(f"/a/{file('pic.png').id}").status_code == 302


def test_home_offers_today_only_to_people_with_notes(me, aaron):
    page = me.get("/").content.decode()
    assert 'href="/today"' not in page
    note(aaron, "Home.md", "hi")
    page = me.get("/").content.decode()
    assert 'href="/today"' in page


def share_projects():
    User.objects.create_user("avery")
    projects = Folder.objects.get(name="Projects", parent=None)
    sharing.share(projects.owner, projects, "avery", "read")


def test_browse_folders(me, vault):
    page = me.get("/notes/").content.decode()
    assert "Home base" in page and "pic.png" in page and "?path=" not in page
    assert "Recently changed" in me.get("/search/").content.decode()
    # Folders only show once they're shared.
    assert me.get("/shared/?path=Projects").status_code == 404
    share_projects()
    page = me.get("/shared/?path=Shared/aaron/Projects").content.decode()
    assert "Plan" in page and "?path=Shared%2Faaron%2FProjects%2FDeep" in page
    assert "pic.png" not in page  # attachments aren't listed
    assert me.get("/shared/?path=Nowhere").status_code == 404


def test_search_and_tags(me, vault):
    page = me.get("/search/?tag=project").content.decode()
    main = page.split('id="main"')[1]
    assert f"/n/{file('Plan.md').id}/" in main
    assert f"/n/{file('Home.md').id}/" not in main  # the drawer still lists it
    share_projects()
    page = me.get("/search/?q=plan&path=Shared/aaron/Projects").content.decode()
    assert f"/n/{file('Plan.md').id}/" in page
    assert "Nothing matches" in me.get("/search/?q=zzzz").content.decode()
    # Old links still work.
    assert me.get("/notes/?tag=project")["Location"] == "/search/?tag=project"


def test_snippets_are_escaped_except_marks(me, aaron):
    from apps.web.views import _snippet_html

    assert _snippet_html("a <mark>b</mark> <script>x</script>") == "a <mark>b</mark> &lt;script&gt;x&lt;/script&gt;"


def test_outgoing_links_use_the_notes_own_title(me, aaron):
    note(aaron, "Index.md", "See [[Garden plan]].\n")
    note(aaron, "Garden plan.md", "---\ntitle: The garden\n---\n# The garden\n")
    notes.resolve_links(aaron)
    page = me.get(f"/n/{file('Index.md').id}/").content.decode()
    rail = page.split("Links to", 1)[1]
    assert "The garden" in rail and "Garden plan" not in rail


def test_a_note_renders_with_links_tags_properties_and_backlinks(me, vault):
    page = me.get(f"/n/{file('Home.md').id}/").content.decode()
    assert "<h1>Home base</h1>" in page
    assert f'href="/n/{file("Plan.md").id}/"' in page
    assert f'<img src="/a/{file("pic.png").id}"' in page
    assert 'href="/search/?tag=start"' in page
    assert "<dt>status</dt><dd>draft</dd>" in page
    assert "Linked from" in page and "Back Home." in page  # the linking line, as text


def test_other_peoples_notes_and_attachments_are_404(client, avery, vault):
    client.force_login(avery)
    assert client.get(f"/n/{file('Home.md').id}/").status_code == 404
    assert client.get(f"/a/{file('pic.png').id}").status_code == 404
    assert f"/n/{file('Home.md').id}/" not in client.get("/notes/").content.decode()


def test_a_shared_folder_shows_its_notes(client, avery, vault):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects", parent=None), "avery", "read")
    client.force_login(avery)
    page = client.get(f"/n/{file('Plan.md').id}/").content.decode()
    assert "?path=Shared%2Faaron%2FProjects" in page and "Read-only" in page
    # Home isn't shared: its link is plain text, and it isn't a backlink.
    assert f"/n/{file('Home.md').id}/" not in page
    assert "No other notes link here" in page
    assert client.get(f"/a/{file('pic.png').id}").status_code == 200


def test_deleted_notes_are_404(me, vault):
    notes.mark_deleted(file("Plan.md"))
    assert me.get(f"/n/{file('Plan.md').id}/").status_code == 404


def test_attachments_are_sandboxed(me, vault):
    image = me.get(f"/a/{file('pic.png').id}")
    assert image["Content-Type"] == "image/png"
    assert image["Content-Disposition"].startswith("inline")
    assert "sandbox" in image["Content-Security-Policy"]
    assert image["X-Content-Type-Options"] == "nosniff"
    assert image.content == b"\x89PNG"

    page = me.get(f"/a/{file('page.html').id}")
    assert page["Content-Disposition"].startswith("attachment")
    assert "sandbox" in page["Content-Security-Policy"]

    svg = me.get(f"/a/{file('icon.svg').id}")
    assert "sandbox" in svg["Content-Security-Policy"]


def test_a_note_id_isnt_an_attachment_and_back(me, vault):
    assert me.get(f"/a/{file('Home.md').id}").status_code == 404
    assert me.get(f"/n/{file('pic.png').id}/").status_code == 404


def test_long_snippets_never_cut_a_mark_in_half():
    from apps.files.search import SNIPPET_CHARS, _snippet

    text = ("word " * ((SNIPPET_CHARS - 10) // 5)) + "<mark>match</mark> after"
    snippet = _snippet(text.encode(), "match", False)
    assert snippet.endswith("…")
    assert snippet.count("<mark>") == snippet.count("</mark>")
    assert "<m…" not in snippet and "<mark…" not in snippet


def test_the_editor_resolves_a_link_the_way_the_page_does(me, vault):
    url = f"/n/{file('Home.md').id}/link"
    found = me.get(url, {"to": "Plan#Next steps"}).json()
    assert found == {"url": f"/n/{file('Plan.md').id}/#next-steps", "kind": "note", "image": False}
    found = me.get(url, {"to": "pic.png"}).json()
    pic = file("pic.png").id
    assert found == {"url": f"/a/{pic}", "kind": "attachment", "image": True, "page": f"/f/{pic}/"}
    assert me.get(url, {"to": "page.html"}).json()["image"] is False
    assert me.get(url, {"to": "#Hi"}).json()["url"] == f"/n/{file('Home.md').id}/#hi"
    assert me.get(url, {"to": "Nowhere"}).status_code == 404
    assert me.post(url, {"to": "Plan"}).status_code == 405


def test_the_editor_only_resolves_what_the_reader_can_open(client, avery, vault):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects", parent=None), "avery", "read")
    client.force_login(avery)
    url = f"/n/{file('Plan.md').id}/link"
    assert client.get(url, {"to": "Home"}).status_code == 404  # not shared with avery
    assert client.get(url, {"to": "Deep/Inner"}).json()["kind"] == "note"
    assert client.get(f"/n/{file('Home.md').id}/link", {"to": "Plan"}).status_code == 404


def test_the_note_page_is_the_editor(me, vault):
    home = file("Home.md")
    page = me.get(f"/n/{home.id}/").content.decode()
    assert 'data-inline' in page and "data-readonly" not in page
    assert f'name="base_revision" value="{home.revision}"' in page
    assert "Go to [[Plan]]. ![[pic.png]]" in page  # the text, for the editor
    assert 'data-save ' in page
    # A save from the page says which revision the note is at now.
    saved = me.post(
        f"/n/{home.id}/edit",
        {"text": "new", "base_revision": home.revision},
        headers={"X-Requested-With": "fetch"},
    )
    assert saved.status_code == 204
    assert saved["X-Revision"] == str(home.revision + 1)


def test_a_reader_gets_the_editor_read_only(client, avery, vault):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects", parent=None), "avery", "read")
    client.force_login(avery)
    page = client.get(f"/n/{file('Plan.md').id}/").content.decode()
    assert "data-readonly" in page and "data-save" not in page
    assert "base_revision" not in page


def test_the_title_isnt_shown_twice_over_the_editor():
    from apps.web.views import _opens_with_title

    assert _opens_with_title("# Trip notes\n\nText", "Trip notes")
    assert _opens_with_title("\n# trip NOTES ##\n", "Trip notes")
    assert _opens_with_title("---\ntags: [a]\n---\n# Plan\n", "Plan")
    assert not _opens_with_title("Text\n# Plan", "Plan")
    assert not _opens_with_title("## Plan", "Plan")
    assert not _opens_with_title("# Plans", "Plan")



def test_a_file_has_a_page_with_its_tags_and_the_notes_its_in(me, client, avery, vault):
    from apps.files import tags as file_tags

    pic = file("pic.png")
    note(vault, "Trip.md", "# Trip\n#travel\n![[pic.png]]\n")
    notes.resolve_links(vault)
    page = me.get(f"/f/{pic.id}/").content.decode()
    assert f'src="/a/{pic.id}"' in page and "Home base" in page and "Trip" in page
    assert '#travel' in page and "Faded tags come from the notes" in page
    assert me.post(f"/f/{pic.id}/", {"add": "#Photos, work/receipts"}).status_code == 302
    assert file_tags.stored(pic) == ["Photos", "work/receipts"]
    me.post(f"/f/{pic.id}/", {"remove": "photos"})
    assert file_tags.stored(pic) == ["work/receipts"]
    me.post(f"/f/{pic.id}/", {"add": "not ok!"})
    assert file_tags.stored(pic) == ["work/receipts"]
    # The notes list and search lead here; tags count files too.
    assert f'href="/f/{pic.id}/"' in me.get("/notes/").content.decode()
    found = me.get("/search/", {"tag": "work"}).content.decode()
    assert f'href="/f/{pic.id}/"' in found
    assert "work/receipts" in me.get("/tags/").content.decode()
    assert f'href="/f/{pic.id}/"' in me.get("/search/", {"type": "files"}).content.decode()
    # A reader sees it, can't tag it, and doesn't see the private notes it's in.
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects", parent=None), "avery", "read")
    client.force_login(avery)
    page = client.get(f"/f/{pic.id}/").content.decode()
    assert "Home base" not in page and "#travel" not in page and 'name="add"' not in page
    assert client.post(f"/f/{pic.id}/", {"add": "x"}).status_code == 403
    assert me.get(f"/f/{file('Home.md').id}/").status_code == 404


def test_the_side_panel_asks_for_similar_notes(me, vault, monkeypatch):
    from apps.files import semantic

    plan = file("Plan.md")
    monkeypatch.setattr(semantic, "similar", lambda f, ids, limit=5: [plan.id] if plan.id in ids else [])
    found = me.get(f"/n/{file('Home.md').id}/related").json()
    assert found == {"similar": [{"title": "Plan", "url": f"/n/{plan.id}/"}]}
    assert me.get(f"/n/{file('pic.png').id}/related").status_code == 404
