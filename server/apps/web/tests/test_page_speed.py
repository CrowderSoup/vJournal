"""What keeps pages quick with an imported vault: the frame doesn't read
every note, a request reads what's visible once, the Shared tab doesn't ask
the database once per folder, and text goes out compressed.

Production Postgres is a managed cluster across the network, so every
query is a round trip, and every note read is a row built in Python."""

import gzip

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.files import notes, services, sharing
from apps.files.models import Folder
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


def note(owner, path, data="x"):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, data.encode(), author=owner, ops=[{"op": "import"}])


@pytest.fixture
def reads(monkeypatch):
    """Every visible_files read that reaches the database: (kinds, shared_only)."""
    seen = []
    real = sharing._visible_files

    def spy(user, kinds=(), *, shared_only=False):
        seen.append((tuple(sorted(kinds)), shared_only))
        return real(user, kinds, shared_only=shared_only)

    monkeypatch.setattr(sharing, "_visible_files", spy)
    return seen


def test_the_frame_reads_only_whats_shared_not_the_vault(me, aaron, reads):
    for i in range(30):
        note(aaron, f"Note {i}.md")
    lst = services.create_list(aaron, "Groceries")

    page = me.get(f"/l/{lst.file.id}/").content.decode()

    assert "Note 29" in page  # Recent still shows your newest
    assert reads == [(("list", "note"), True)]


def test_recent_is_your_newest_twelve_without_hidden_or_shared(me, aaron, avery):
    for i in range(14):
        note(aaron, f"Note {i}.md")
    note(aaron, "_tool.md")
    sharing.create_folder(aaron, "Family", usernames=["avery"])
    note(aaron, "Family/Trip.md")

    page = me.get("/lists/").content.decode()
    recent = page.split("<summary>Recent</summary>")[1].split("</details>")[0]

    assert "_tool" not in recent
    # The newest twelve: Trip is newer than all of them, but it's under Shared.
    assert "Note 13" in recent and "Note 2" in recent and ">Note 1<" not in recent
    assert "Trip" not in recent


def test_has_notes_counts_only_notes_you_can_see(me, aaron, avery):
    note(aaron, "_tool.md")
    assert "/today" not in me.get("/lists/").content.decode()

    family = Folder.objects.create(owner=avery, name="Family")
    note(avery, "Family/Plan.md")
    sharing.share(avery, family, "aaron", "read")
    assert "/today" in me.get("/lists/").content.decode()


def test_a_note_page_reads_the_vault_once(me, aaron, reads):
    first = note(aaron, "First.md", "[[Second]]")
    note(aaron, "Second.md", "back to [[First]]")

    assert me.get(f"/n/{first.id}/").status_code == 200
    vault = [r for r in reads if not r[1]]
    assert len(vault) == 1


def test_search_reads_the_vault_once(me, aaron, reads):
    note(aaron, "Plan.md", "#trip lorem")

    assert me.get("/search/?q=lorem").status_code == 200
    assert len([r for r in reads if not r[1]]) <= 2  # notes+files, and lists


def test_a_change_during_a_request_is_read_again(aaron, rf):
    request = rf.get("/")
    request.user = aaron
    seen = []

    def view(request):
        seen.append(len(sharing.visible_files(aaron, kinds=("note",))))
        note(aaron, "New.md")
        seen.append(len(sharing.visible_files(aaron, kinds=("note",))))
        from django.http import HttpResponse

        return HttpResponse()

    sharing.RequestMemoMiddleware(view)(request)
    assert seen == [0, 1]


def test_the_shared_tab_asks_once_however_many_folders(me, aaron, avery):
    def queries():
        with CaptureQueriesContext(connection) as ctx:
            assert me.get("/shared/").status_code == 200
        return len(ctx.captured_queries)

    def add_folders(start, n):
        for i in range(start, start + n):
            folder = Folder.objects.create(owner=aaron, name=f"Shared {i}")
            sharing.share(aaron, folder, "avery", "read")

    add_folders(0, 2)
    few = queries()
    add_folders(2, 10)
    assert queries() == few


def test_pages_and_json_are_gzipped(me, aaron):
    services.create_list(aaron, "Groceries")

    response = me.get("/lists/", headers={"Accept-Encoding": "gzip"})

    assert response["Content-Encoding"] == "gzip"
    assert b"Groceries" in gzip.decompress(response.content)


def test_event_streams_are_not_gzipped(rf):
    from django.http import StreamingHttpResponse

    from apps.web.compression import TextGZipMiddleware

    request = rf.get("/", headers={"Accept-Encoding": "gzip"})
    stream = StreamingHttpResponse(iter([b"data: 1\n\n"]), content_type="text/event-stream")

    response = TextGZipMiddleware(lambda r: stream)(request)

    assert not response.has_header("Content-Encoding")
