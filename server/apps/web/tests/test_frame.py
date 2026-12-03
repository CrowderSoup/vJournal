"""The app frame and the pages around lists and notes: home, the drawer and
sidebar, search, today, tags, and what makes it installable."""

import datetime

import pytest
from django.utils import timezone

from apps.files import notes, services, sharing
from apps.files.models import File, Folder
from apps.files.storage import get_store
from apps.users.models import User
from apps.web.titles import display_title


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


def note(owner, path, data="x"):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, data.encode(), author=owner, ops=[{"op": "import"}])


# --- home and the frame -------------------------------------------------------------


def test_home_without_notes_is_about_lists(me, aaron):
    services.create_list(aaron, "Groceries")
    page = me.get("/").content.decode()
    assert 'class="wordmark"' in page and 'action="/search/"' in page
    assert "Search lists" in page and "Search notes" not in page
    shortcuts = page.split('class="shortcuts"')[1].split("</nav>")[0]
    assert "<span>Shared</span>" in shortcuts and "<span>Tags</span>" not in shortcuts
    assert "Recently deleted" not in shortcuts  # it's in the account menu
    assert 'class="pill"' not in page  # nothing pinned; today's note needs notes


def test_home_with_notes_offers_the_tabs_today_and_tags(me, aaron):
    note(aaron, "Projects/Plan.md")
    from apps.files import pins

    pins.set_pins(aaron, [])  # so today's note is a shortcut, not a tile
    shortcuts = me.get("/").content.decode().split('class="shortcuts"')[1].split("</nav>")[0]
    # Each says what it is, not only an icon.
    for label in ("Today&#x27;s note", "Notes", "Lists", "Shared", "Tags"):
        assert f"<span>{label}</span>" in shortcuts, label


def test_every_page_has_the_drawer_and_the_bar(me, aaron):
    state = services.create_list(aaron, "Groceries")
    for url in ("/", "/lists/", "/new", "/search/", f"/l/{state.file.id}/", "/deleted"):
        page = me.get(url).content.decode()
        assert 'id="sidebar"' in page and 'class="bottombar"' in page, url
        assert f'href="/l/{state.file.id}/"' in page, url  # in the drawer


def test_the_current_list_is_marked_in_the_drawer(me, aaron):
    state = services.create_list(aaron, "Groceries")
    page = me.get(f"/l/{state.file.id}/").content.decode()
    assert f'href="/l/{state.file.id}/" aria-current="page"' in page


def test_sign_in_has_no_frame(client, db):
    page = client.get("/login/").content.decode()
    assert 'id="sidebar"' not in page and 'class="bottombar"' not in page
    assert "Sign in with Pocket ID" in page or "Sign-in isn't set up" in page


def test_list_page_says_who_its_shared_with(me, aaron, avery):
    household = sharing.create_folder(aaron, "Household", usernames=["avery"])
    state = services.create_list(aaron, "Groceries", folder=household)
    page = me.get(f"/l/{state.file.id}/").content.decode()
    assert "Household · shared with avery" in page


def test_lists_index_and_new(me, aaron, avery):
    sharing.create_folder(aaron, "Household", usernames=["avery"])
    lists = me.get("/lists/").content.decode()
    assert "Household" not in lists.split('id="main"')[1]  # no folders on the Lists tab
    new = me.get("/new").content.decode()
    assert 'action="/lists/new"' in new and 'action="/folders/new"' in new and "Shared/aaron/Household" in new
    resp = me.post("/folders/new", {"name": "Trips", "share_with": "avery"})
    assert resp["Location"] == "/shared/?path=Shared%2Faaron%2FTrips"


def test_failed_creates_go_back_to_new(me, aaron, avery):
    assert me.post("/lists/new", {"title": ""})["Location"] == "/new"
    assert me.post("/folders/new", {"name": "Household"})["Location"] == "/new"  # shared with nobody
    sharing.create_folder(aaron, "Household", usernames=["avery"])
    assert me.post("/folders/new", {"name": "Household", "share_with": "avery"})["Location"] == "/new"


# --- search ---------------------------------------------------------------------------


def test_search_finds_lists_and_notes(me, aaron, avery):
    services.create_list(aaron, "Grocery List")
    theirs = services.create_list(avery, "Grocery run")
    sharing.share(avery, theirs.file, "aaron", "read")
    services.create_list(avery, "Grocery secret")
    note(aaron, "Recipes/Grocery staples.md", "# Staples\nRice and beans.\n")
    page = me.get("/search/?q=groc").content.decode()
    assert "Grocery List" in page and "Grocery run" in page and "avery's list" in page
    assert "Grocery secret" not in page


def test_search_answers_a_fetch_with_just_the_results(me, aaron):
    services.create_list(aaron, "Packing")
    resp = me.get("/search/?q=pack", HTTP_X_REQUESTED_WITH="fetch")
    data = resp.json()
    assert data["count"] == 1 and "Packing" in data["html"] and "<html" not in data["html"]


def test_search_with_nothing_typed_shows_recent_notes(me, aaron):
    note(aaron, "2026-11-06.md", "today")
    page = me.get("/search/").content.decode()
    assert "Recently changed" in page and "Friday, Nov 6" in page


def test_search_filters_show_what_is_picked(me, aaron):
    note(aaron, "Plan.md", "#project")
    page = me.get("/search/?tag=project&path=Projects&type=notes&changed=week&sort=recent").content.decode()
    assert '<option value="project" selected>#project</option>' in page
    assert 'name="type" value="notes" form="search-form" checked' in page
    assert 'name="changed" value="week" form="search-form" checked' in page
    assert 'name="sort" value="recent" form="search-form" checked' in page
    assert "In Projects" in page and 'href="/search/?q=&amp;tag=project"' in page  # dropping the folder keeps the tag
    # A filter that isn't one of the choices is ignored.
    assert 'name="type" value="" form="search-form" checked' in me.get("/search/?type=bogus").content.decode()


def test_search_without_words_lists_notes_and_lists_most_recent_first(me, aaron):
    old = note(aaron, "Old note.md", "x")
    File.objects.filter(pk=old.pk).update(updated_at=timezone.now() - datetime.timedelta(days=40))
    groceries = services.create_list(aaron, "Groceries")
    services.edit_list(
        aaron, groceries.file.id, [{"op": "add", "text": "Milk"}, {"op": "add", "text": "Eggs"}, {"op": "add", "text": "Rice"}]
    )
    first = services.get_list(aaron, groceries.file.id).doc.items[0]
    services.edit_list(aaron, groceries.file.id, [{"op": "check", "id": first.id}])
    note(aaron, "New note.md", "#cooking hello")
    main = me.get("/search/").content.decode().split('id="main"')[1]
    assert main.index("New note") < main.index("Groceries") < main.index("Old note")
    assert "List · 2 of 3 left · <time" in main and "Note · <time" in main and ">Today</time> · #cooking" in main
    assert "Recently changed" in main

    lists = me.get("/search/?type=lists").content.decode().split('id="main"')[1]
    assert "Groceries" in lists and "New note" not in lists and "1 result" in lists
    notes_ = me.get("/search/?type=notes").content.decode().split('id="main"')[1]
    assert "Groceries" not in notes_ and "New note" in notes_ and "Old note" in notes_
    week = me.get("/search/?changed=week").content.decode().split('id="main"')[1]
    assert "New note" in week and "Groceries" in week and "Old note" not in week
    month = me.get("/search/?changed=month").content.decode().split('id="main"')[1]
    assert "Old note" not in month
    # Lists have no tags, so a tag leaves them out.
    tagged = me.get("/search/?tag=cooking").content.decode().split('id="main"')[1]
    assert "New note" in tagged and "Groceries" not in tagged


def test_search_sorted_by_recent(me, aaron):
    older = note(aaron, "Pack older.md", "x")
    File.objects.filter(pk=older.pk).update(updated_at=timezone.now() - datetime.timedelta(days=3))
    services.create_list(aaron, "Packing")
    note(aaron, "Pack newer.md", "x")
    best = me.get("/search/?q=pack").content.decode().split('id="main"')[1]
    assert best.index("Packing") < best.index("Pack newer")  # a list named for the words leads
    recent = me.get("/search/?q=pack&sort=recent").content.decode().split('id="main"')[1]
    assert recent.index("Pack newer") < recent.index("Packing") < recent.index("Pack older")


# --- today and tags --------------------------------------------------------------------


def test_today_opens_todays_daily_note(me, aaron):
    now = timezone.localdate()
    daily = note(aaron, f"Daily/{now:%Y-%m-%d}.md")
    assert me.get("/today")["Location"] == f"/n/{daily.id}/"


def test_today_follows_the_daily_notes_settings(me, aaron, settings):
    settings.DAILY_NOTES_FORMAT = "DD-MM-YYYY"
    now = timezone.localdate()
    daily = note(aaron, f"{now:%d-%m-%Y}.md")
    assert me.get("/today")["Location"] == f"/n/{daily.id}/"


def test_no_note_today_makes_one_from_the_template(me, aaron):
    note(aaron, "daily.md", "# {{date:dddd}}\n#template\n")
    now = timezone.localdate()
    location = me.get("/today")["Location"]
    made = File.objects.get(owner=aaron, name=f"{now:%Y-%m-%d}.md", deleted_at__isnull=True)
    # Just made, so it opens to write; after that, to read.
    assert location == f"/n/{made.id}/?edit=1" and made.path == f"{now:%Y-%m-%d}.md"
    assert get_store().get(made.storage_key).decode() == f"# {now:%A}\n"
    assert me.get("/today")["Location"] == f"/n/{made.id}/"  # once


def test_tags_page_counts_notes(me, aaron, avery):
    note(aaron, "a.md", "#project #idea")
    note(aaron, "b.md", "#Project")
    note(avery, "c.md", "#secret")
    page = me.get("/tags/").content.decode()
    assert 'href="/search/?tag=project"' in page
    assert "#Project" in page or "#project" in page
    assert "2 notes" in page
    assert "secret" not in page
    assert page.index("project") < page.index("idea")  # most used first


# --- folders, notes, and the sidebar tree ------------------------------------------------


def test_daily_notes_read_as_dates_newest_first(me, aaron, avery):
    sharing.create_folder(aaron, "Journal", usernames=["avery"])
    note(aaron, "Journal/2026-11-05.md")
    note(aaron, "Journal/2026-11-06.md")
    page = me.get("/shared/?path=Shared/aaron/Journal").content.decode()
    main = page.split('id="main"')[1]
    assert main.index("Friday, Nov 6") < main.index("Thursday, Nov 5")


def sidebar(page: str) -> str:
    return page.split('id="sidebar"')[1].split("</nav>")[0]


def section(page: str, name: str) -> str:
    """One of the sidebar's sections: pinned, recent or shared."""
    return page.split(f'data-section="{name}"')[1].split("</details>")[0]


def test_home_offers_todays_note_once(me, aaron):
    """Pinned, today's note is a tile; the shortcut would say it twice."""
    from apps.files import pins

    note(aaron, "Plan.md")
    shortcuts = lambda: me.get("/").content.decode().split('class="shortcuts"')[1].split("</nav>")[0]  # noqa: E731
    # Pinned, as it is for a new account: the tile only.
    page = me.get("/").content.decode()
    assert "Today&#x27;s note" not in shortcuts()
    assert page.split('class="quick"')[1].count("Today&#x27;s note") == 1
    # Unpinned: the shortcut is the way to it.
    pins.set_pins(aaron, [])
    assert "Today&#x27;s note" in shortcuts()


def test_the_sidebar_and_the_bar(me, aaron):
    plan = note(aaron, "Projects/Gerald/Plan.md")
    page = me.get(f"/n/{plan.id}/").content.decode()
    side = sidebar(page)
    assert "Projects" not in side and "?path=" not in side  # no folders
    assert "Plan" in section(page, "recent") and "Show more" not in side  # one note, so no cap
    places = side.split('class="frame-places"')[1].split("</div>")[0]
    for url in ("/", "/today", "/notes/", "/lists/"):
        assert f'href="{url}"' in places, url
    # The account popover links to unified Settings, Recently deleted, and Log out.
    for url in ("/settings/", "/deleted", "/logout/"):
        assert url in side, url
    assert 'class="frame-popover"' in side
    assert 'data-theme-choice="light"' in side
    bar = page.split('class="bottombar"')[1].split("</nav>")[0]
    assert 'href="/notes/" aria-current="page"' in bar  # a note is on the Notes tab
    for name in ("Home", "Notes", "Lists", "Browse"):
        assert f"<span>{name}</span>" in bar, name
    assert "<span>Search</span>" not in bar  # in Browse, and on Home
    assert 'data-new-open' in bar and 'id="new-sheet"' in page
    assert 'href="/" aria-current' not in bar


def test_someone_with_only_lists_gets_home_and_lists(me, aaron):
    services.create_list(aaron, "Groceries")
    places = sidebar(me.get("/").content.decode()).split('class="frame-places"')[1].split("</div>")[0]
    assert 'href="/lists/"' in places and 'href="/"' in places
    assert 'href="/today"' not in places and 'href="/notes/"' not in places


def test_a_list_page_has_no_bar_to_clear(me, aaron):
    """A list's add box takes the bar's place on a phone (one +, Back to
    leave); the bar is still in the page, hidden by .has-add-bar."""
    state = services.create_list(aaron, "Groceries")
    page = me.get(f"/l/{state.file.id}/").content.decode()
    assert 'class="has-add-bar"' in page and "data-add-bar" in page and "data-back" in page


def test_tab_pages_have_no_back(me):
    # Notes, Lists and Shared are reached from the bar; Back there went
    # somewhere different each time.
    for url in ("/notes/", "/lists/", "/shared/"):
        page = me.get(url).content.decode()
        topbar = page.split('class="topbar"')[1].split("</div>")[0]
        assert "data-back" not in topbar, url


def test_the_sidebar_has_pinned_recent_and_shared(me, aaron, avery):
    sharing.create_folder(aaron, "Household", usernames=["avery"])
    secret = note(aaron, "Household/Secret.md", "---\ntitle: Secret plan\n---\n")
    theirs = services.create_list(avery, "Their list")
    sharing.share(avery, theirs.file, "aaron", "edit")
    mine = services.create_list(aaron, "Groceries")
    plan = note(aaron, "Plan.md")

    page = me.get("/").content.decode()
    assert "Pinned" not in sidebar(page)  # nothing pinned, no section
    recent, shared_ = section(page, "recent"), section(page, "shared")
    # Recent is yours, notes and lists together; shared is everything in Shared/.
    assert "Plan" in recent and "Groceries" in recent
    assert "Secret plan" not in recent and "Their list" not in recent
    assert "Secret plan" in shared_ and "Their list" in shared_ and ">avery<" in shared_

    # Pins are in the order Home has them, and today's note is a place, not a pin.
    from apps.files import pins

    pins.set_pins(aaron, [str(mine.file.id), pins.TODAY, str(plan.id)])
    pinned = section(me.get("/").content.decode(), "pinned")
    assert pinned.index("Groceries") < pinned.index("Plan") and "Today" not in pinned

    # Where you are is marked, wherever it's listed.
    for url in (f"/n/{plan.id}/", f"/l/{mine.file.id}/", f"/n/{secret.id}/"):
        assert f'href="{url}" aria-current="page"' in sidebar(me.get(url).content.decode()), url


def test_the_sidebar_caps_recent_and_shared(me, aaron, avery):
    for i in range(13):
        made = note(aaron, f"N{i:02d}.md", "---\ntitle: Note 12\n---\n" if i == 12 else "x")
        File.objects.filter(pk=made.pk).update(updated_at=timezone.now() - datetime.timedelta(days=13 - i))
    recent = section(me.get("/").content.decode(), "recent")
    assert "Note 12" in recent and "N00" not in recent
    assert recent.index("Note 12") < recent.index("N11")
    assert 'href="/search/">Show more' in recent

    # A list shared with you is under Shared, not Recent.
    theirs = services.create_list(avery, "Their list")
    sharing.share(avery, theirs.file, "aaron", "edit")
    assert "Their list" not in section(me.get("/").content.decode(), "recent")

    # A list changed today goes to the top of Recent, past the notes.
    state = services.create_list(aaron, "List 12")
    File.objects.filter(pk=state.file.pk).update(updated_at=timezone.now())
    recent = section(me.get("/").content.decode(), "recent")
    assert recent.index("List 12") < recent.index("Note 12")
    main = me.get("/lists/").content.decode().split('id="main"')[1]
    assert "List 12" in main


def test_the_notes_tab_is_flat_newest_first(me, aaron):
    older = note(aaron, "Projects/Gerald/Plan.md")
    File.objects.filter(pk=older.pk).update(updated_at=timezone.now() - datetime.timedelta(days=2))
    note(aaron, "Inbox.md")
    main = me.get("/notes/").content.decode().split('id="main"')[1]
    assert main.index("Inbox") < main.index("Plan") and "Projects" not in main and "Gerald" not in main
    assert me.get("/notes/?path=Projects")["Location"] == "/shared/?path=Projects"


def test_note_page_has_an_outline(me, aaron):
    doc = note(aaron, "Spec.md", "# Spec\n## Goals\ntext\n## Plan\n### Week 1\n")
    page = me.get(f"/n/{doc.id}/").content.decode()
    assert 'href="#goals"' in page and 'href="#week-1"' in page and "On this page" in page


@pytest.mark.parametrize(
    "path,title,expected",
    [
        ("Daily/2026/11/06.md", "06", "Friday, Nov 6"),
        ("Journal/2026-11-06.md", "2026-11-06", "Friday, Nov 6"),
        ("Daily/2019/03/04.md", "04", "Monday, Mar 4, 2019"),
        ("Daily/2026/11/06.md", "A big day", "A big day"),  # a real title wins
        ("Daily/2026/13/40.md", "40", "40"),
        ("Projects/Plan.md", "Plan", "Plan"),
    ],
)
def test_display_titles(path, title, expected, monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda: datetime.date(2026, 11, 7))
    assert display_title(path, title) == expected


# --- installable -----------------------------------------------------------------------


def test_manifest(client, db):
    resp = client.get("/manifest.webmanifest")
    assert resp["Content-Type"] == "application/manifest+json"
    data = resp.json()
    assert data["display"] == "standalone" and data["start_url"] == "/"
    assert any(i.get("purpose") == "maskable" for i in data["icons"])


def test_service_worker_is_served_at_the_root(client, db):
    resp = client.get("/sw.js")
    assert resp["Content-Type"].startswith("text/javascript")
    assert resp["Service-Worker-Allowed"] == "/" and resp["Cache-Control"] == "no-cache"
    body = resp.content.decode()
    assert "/static/" in body and "You're offline" in body


# --- folders: one level at a time ------------------------------------------------------


@pytest.fixture
def nested(aaron):
    User.objects.create_user("rosa")
    projects = sharing.create_folder(aaron, "Projects", usernames=["rosa"], role="read")
    vtodo = sharing.create_folder(aaron, "vTodo", parent=projects)
    sharing.create_folder(aaron, "vJournal", parent=projects)
    services.create_list(aaron, "Launch checklist", folder=vtodo)
    note(aaron, "Projects/vJournal/Spec.md")
    note(aaron, "Projects/Ideas.md")
    return projects, vtodo


def test_the_lists_tab_shows_every_list_of_yours_flat(me, nested):
    main = me.get("/lists/").content.decode().split('id="main"')[1]
    assert "Launch checklist" in main and "Projects" not in main


def test_the_picker_offers_top_level_folders(me, nested):
    page = me.get("/new").content.decode()
    assert ">Shared/aaron/Projects</option>" in page and "Projects/vTodo" not in page


def test_new_list_here_preselects_a_deeper_folder(me, nested):
    _, vtodo = nested
    page = me.get(f"/new?folder={vtodo.id}").content.decode()
    assert f'<option value="{vtodo.id}" selected>Shared/aaron/Projects/vTodo</option>' in page


def test_a_folder_shows_its_subfolders_lists_and_notes(me, nested):
    page = me.get("/shared/?path=Shared/aaron/Projects").content.decode()
    main = page.split('id="main"')[1]
    assert "?path=Shared%2Faaron%2FProjects%2FvTodo" in main
    assert "1 list" in main and "1 note" in main  # what's inside each subfolder
    assert "Ideas" in main and "Launch checklist" not in main  # only this level
    assert "New here" in main and "Share…" in main
    deeper = me.get("/shared/?path=Shared/aaron/Projects/vTodo").content.decode().split('id="main"')[1]
    assert "Launch checklist" in deeper


def test_an_empty_folder_opens(me, aaron, avery):
    household = sharing.create_folder(aaron, "Household", usernames=["avery"])
    page = me.get("/shared/?path=Shared/aaron/Household").content.decode()
    assert "Nothing in Household yet" in page and f"/new?folder={household.id}" in page


def test_a_folder_shared_to_view_has_no_add_or_share(client, aaron, avery, nested):
    projects, _ = nested
    sharing.share(aaron, projects, "avery", "read")
    client.force_login(avery)
    page = client.get("/shared/?path=Shared/aaron/Projects").content.decode()
    main = page.split('id="main"')[1].split("</main>")[0]
    assert "Ideas" in main and "New list" not in main and "Share…" not in main


def test_someone_elses_folder_is_404(client, avery, nested):
    client.force_login(avery)
    assert client.get("/shared/?path=Shared/aaron/Projects").status_code == 404


# --- hidden files -------------------------------------------------------------------


def test_underscore_names_stay_out_of_what_the_app_lists(me, aaron):
    """A tool's own notes and lists ("_agent state") open by link but aren't
    listed: not in the drawer, the Notes or Lists page, search, or tags."""
    hidden_note = note(aaron, "_agent state.md", "# Agent state\n\nsecret-ish #robots\n")
    hidden_list = services.create_list(aaron, "_queue")
    note(aaron, "Plan.md", "# Plan\n\nsecret-ish\n")
    services.create_list(aaron, "Groceries")
    for url in ("/", "/notes/", "/lists/", "/search/", "/search/?q=secret-ish", "/search/?q=queue", "/tags/"):
        page = me.get(url).content.decode()
        assert "Agent state" not in page and "_queue" not in page, url
        assert "robots" not in page, url
    assert "Plan" in me.get("/notes/").content.decode()
    assert "Groceries" in me.get("/lists/").content.decode()
    assert me.get(f"/n/{hidden_note.id}/").status_code == 200
    assert me.get(f"/l/{hidden_list.file.id}/").status_code == 200


def test_the_app_switcher_goes_to_vtodo(me, settings):
    settings.VTODO_URL = "https://vtodo.example.test/"
    switcher = sidebar(me.get("/").content.decode()).split('class="app-switcher"')[1].split("</details>")[0]
    assert 'href="https://vtodo.example.test/"' in switcher and ">vTodo<" in switcher
    assert 'href="/" aria-current="true"' in switcher  # vJournal, where you are
    # The other app opens in a new tab, so you keep your place here.
    assert 'href="https://vtodo.example.test/" target="_blank" rel="noopener"' in switcher
    # With nowhere to switch to, no switcher.
    settings.VTODO_URL = "/"
    assert "app-switcher" not in me.get("/").content.decode()
