import pytest

from apps.files import notes, reading, sharing
from apps.files.models import File, Folder
from apps.files.paths import PathNotFound
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def note(owner, path, data):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    data = data.encode() if isinstance(data, str) else data
    # number=False: two of these share a name (Plan), the way notes did
    # before names were unique. Links still have to resolve among them.
    return notes.create_file(owner, folder, name, data, author=owner, ops=[{"op": "import"}], number=False)


PLAN = (
    "---\ntitle: The plan\ntags: [project]\n---\n"
    "# Plan\nSee [[Home]], [[Personal/Secret|a secret]], ![[diagram.png]] and [[Nowhere]].\n"
)


@pytest.fixture
def vault(aaron):
    note(aaron, "Home.md", "# Home\nStart with [[Projects/Plan]].\nAlso [[Projects/Plan#Goals|the goals]] and [[Plan]] again.\n")
    note(aaron, "Projects/Plan.md", PLAN)
    note(aaron, "Projects/diagram.png", b"\x89PNG")
    note(aaron, "Personal/Secret.md", "Links to [[Projects/Plan]] too. #private\n")
    note(aaron, "Archive/Plan.md", "# An older plan\n")
    notes.resolve_links(aaron)
    return aaron


# --- finding a note -----------------------------------------------------------------


@pytest.mark.parametrize(
    "ref",
    ["Projects/Plan.md", "Projects/Plan", "projects/plan", "/Projects/Plan.md", "[[Projects/Plan]]", "![[Projects/Plan#Goals|x]]"],
)
def test_a_note_by_path_or_link(vault, ref):
    assert reading.read_note(vault, ref)["path"] == "Projects/Plan.md"


def test_a_bare_name_resolves_like_obsidian(vault):
    # Two notes called Plan: the shorter path wins, as in Obsidian.
    assert reading.read_note(vault, "Plan")["path"] == "Archive/Plan.md"
    assert reading.read_note(vault, "[[Secret]]")["path"] == "Personal/Secret.md"


def test_a_note_by_id(vault):
    plan = File.objects.get(owner=vault, name="Plan.md", folder__name="Projects")
    assert reading.read_note(vault, str(plan.id))["path"] == "Projects/Plan.md"


@pytest.mark.parametrize("ref", ["Nowhere", "", "Projects/diagram.png", "Projects", "[[]]"])
def test_not_a_note_is_not_found(vault, ref):
    with pytest.raises(PathNotFound):
        reading.read_note(vault, ref)


def test_an_attachment_id_is_not_a_note(vault):
    png = File.objects.get(name="diagram.png")
    with pytest.raises(PathNotFound):
        reading.read_note(vault, str(png.id))


def test_deleted_notes_are_not_found(vault):
    notes.mark_deleted(File.objects.get(name="Secret.md"))
    with pytest.raises(PathNotFound):
        reading.read_note(vault, "Personal/Secret")


# --- reading ------------------------------------------------------------------------


def test_read_note_has_the_text_and_what_it_holds(vault):
    data = reading.read_note(vault, "Projects/Plan")
    assert data["text"] == PLAN
    assert data["title"] == "The plan"
    assert data["frontmatter"] == {"title": "The plan", "tags": ["project"]}
    assert data["tags"] == ["project"]
    assert data["role"] == "owner"
    assert [(link["target"], link["path"], link["alias"], link["embed"]) for link in data["links"]] == [
        ("Home", "Home.md", "", False),
        ("Personal/Secret", "Personal/Secret.md", "a secret", False),
        ("diagram.png", "Projects/diagram.png", "", True),
        ("Nowhere", None, "", False),
    ]


def test_bytes_that_arent_utf8_still_read(aaron):
    note(aaron, "Latin.md", b"caf\xe9\n")
    assert reading.read_note(aaron, "Latin")["text"] == "caf�\n"
    assert get_store().get(File.objects.get(name="Latin.md").storage_key) == b"caf\xe9\n"


def test_someone_elses_notes_are_not_found(vault, avery):
    with pytest.raises(PathNotFound):
        reading.read_note(avery, "Shared/aaron/Projects/Plan")
    with pytest.raises(PathNotFound):
        reading.read_note(avery, str(File.objects.get(name="Home.md").id))
    with pytest.raises(PathNotFound):
        reading.backlinks(avery, "Shared/aaron/Home")


def test_shared_folders_share_their_notes(vault, avery):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects"), "avery", "read")
    data = reading.read_note(avery, "Plan")
    assert data["path"] == "Shared/aaron/Projects/Plan.md"
    assert data["role"] == "read"
    paths = {link["target"]: link["path"] for link in data["links"]}
    # Links to things avery can't open read as unresolved, so they don't leak.
    assert paths == {
        "Home": None,
        "Personal/Secret": None,
        "diagram.png": "Shared/aaron/Projects/diagram.png",
        "Nowhere": None,
    }


# --- backlinks ----------------------------------------------------------------------


def test_backlinks_list_each_linking_note_with_context(vault):
    data = reading.backlinks(vault, "Projects/Plan")
    assert data["note"] == "Projects/Plan.md"
    assert data["more"] is False
    assert [(b["path"], b["title"]) for b in data["backlinks"]] == [
        ("Home.md", "Home"),
        ("Personal/Secret.md", "Secret"),
    ]
    home = data["backlinks"][0]["links"]
    assert [(link["context"], link["subpath"], link["alias"]) for link in home] == [
        ("Start with [[Projects/Plan]].", "", ""),
        ("Also [[Projects/Plan#Goals|the goals]] and [[Plan]] again.", "Goals", "the goals"),
    ]
    # The bare [[Plan]] is the shorter path's, as in Obsidian.
    assert [b["path"] for b in reading.backlinks(vault, "Archive/Plan")["backlinks"]] == ["Home.md"]


def test_backlinks_only_from_notes_you_can_open(vault, avery):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Personal"), "avery", "read")
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects"), "avery", "read")
    data = reading.backlinks(avery, "Shared/aaron/Projects/Plan")
    assert [b["path"] for b in data["backlinks"]] == ["Shared/aaron/Personal/Secret.md"]


def test_backlinks_leave_out_deleted_notes_and_self_links(vault):
    note(vault, "Self.md", "# Top\nBack to [[#Top]] and [[Self]].\n")
    notes.resolve_links(vault)
    assert reading.backlinks(vault, "Self")["backlinks"] == []
    notes.mark_deleted(File.objects.get(name="Home.md"))
    assert [b["path"] for b in reading.backlinks(vault, "Projects/Plan")["backlinks"]] == ["Personal/Secret.md"]


def test_backlinks_are_capped(vault, monkeypatch):
    monkeypatch.setattr(reading, "MAX_BACKLINKS", 1)
    data = reading.backlinks(vault, "Projects/Plan")
    assert len(data["backlinks"]) == 1
    assert data["more"] is True


def test_long_lines_are_trimmed_around_the_link(aaron):
    note(aaron, "Target.md", "x")
    note(aaron, "Long.md", "a " * 300 + "[[Target]]" + " b" * 300)
    notes.resolve_links(aaron)
    (context,) = [link["context"] for link in reading.backlinks(aaron, "Target")["backlinks"][0]["links"]]
    assert "[[Target]]" in context
    assert context.startswith("…") and context.endswith("…")
    assert len(context) <= reading.CONTEXT_CHARS + 2


def test_get_many_keeps_order(aaron):
    files = [note(aaron, f"N{i}.md", f"note {i}") for i in range(12)]
    assert get_store().get_many([f.storage_key for f in files]) == [f"note {i}".encode() for i in range(12)]
    assert get_store().get_many([]) == []
