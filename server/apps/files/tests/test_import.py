import io
import os
import tarfile

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.files import editing, services, sharing
from apps.files import tags
from apps.files.importing import CantImport, import_folder
from apps.files.models import File, Folder, Link, NoteMeta, Revision, Tag
from apps.files.storage import get_store
from apps.users.models import User

HOME = (
    "---\r\n"
    "tags: [daily, Plans]\r\n"
    "custom: {a: 1}\r\n"
    "---\r\n"
    "# Home  \r\n"
    "See [[Plan]], [[Plan#Goals|the goals]] and ![[diagram.png]]. #inbox\r\n"
    "> [!warning] Callouts stay\r\n"
    "> as written. [[Missing note]]\r\n"
    "```dataview\r\n"
    'TABLE file.mtime FROM #daily WHERE contains(file.name, "[[x]]")\r\n'
    "```\r\n"
    "%% a comment %%\r\n"
    "trailing   "
).encode()
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe"
NOT_UTF8 = b"# Latin-1 \xe9t\xe9 #tag\n"


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Notes"
    files = {
        "Home.md": HOME,
        "Projects/Plan.md": b"# Plan\n## Goals\n#project\n",
        "Projects/assets/diagram.png": PNG,
        "Projects/spec.pdf": b"%PDF-1.7 fake",
        "Old encoding.md": NOT_UTF8,
        ".obsidian/workspace.json": b"{}",
        ".trash/Deleted.md": b"gone",
        "Projects/.hidden.md": b"hidden",
        ".DS_Store": b"junk",
    }
    for path, data in files.items():
        write(root, path, data)
    return root


def write(root, path, data):
    full = root / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)


def by_path(owner, path, **filters):
    """The file imported from `path`: by its name, since folders are
    flattened on the way in and names are unique."""
    return next(f for f in File.objects.filter(owner=owner, **filters) if f.name == path.rsplit("/", 1)[-1])


def objects_on_disk(owner):
    """Every object in the local store for this owner's files."""
    return sorted(
        str(p.relative_to(settings.FILE_STORE_DIR))
        for f in File.objects.filter(owner=owner)
        for p in (settings.FILE_STORE_DIR / "files" / str(f.id)).glob("*")
    )


def test_import_creates_notes_and_attachments_without_folders(aaron, vault):
    report = import_folder(vault, aaron)

    assert report.created == [
        "Home.md",
        "Old encoding.md",
        "Projects/Plan.md",
        "Projects/assets/diagram.png",
        "Projects/spec.pdf",
    ]
    assert report.skipped == []
    kinds = {f.path: f.kind for f in File.objects.filter(owner=aaron)}
    assert kinds == {
        "Home.md": "note",
        "Old encoding.md": "note",
        "Plan.md": "note",
        "diagram.png": "attachment",
        "spec.pdf": "attachment",
    }
    # Folders are only for sharing: what was in one is tagged with its path.
    assert not Folder.objects.exists()
    plan = by_path(aaron, "Plan.md")
    assert get_store().get(plan.storage_key) == b"---\ntags:\n  - projects\n---\n# Plan\n## Goals\n#project\n"
    assert [r.ops for r in plan.revisions.order_by("number")] == [
        [{"op": "import"}],
        [{"op": "flatten", "tags": ["projects"]}],
    ]
    assert tags.stored(by_path(aaron, "diagram.png")) == ["projects/assets"]
    assert tags.stored(by_path(aaron, "spec.pdf")) == ["projects"]


def test_contents_are_stored_byte_for_byte(aaron, vault):
    import_folder(vault, aaron)
    for path, data in [
        ("Home.md", HOME),
        ("Old encoding.md", NOT_UTF8),
        ("Projects/assets/diagram.png", PNG),
        ("Projects/spec.pdf", b"%PDF-1.7 fake"),
    ]:
        file = by_path(aaron, path)
        assert get_store().get(file.storage_key) == data
        revision = Revision.objects.get(file=file)
        assert (revision.number, revision.size, revision.author) == (1, len(data), aaron)
        assert revision.ops == [{"op": "import"}]


def test_links_tags_and_frontmatter_are_indexed(aaron, vault):
    import_folder(vault, aaron)
    home = by_path(aaron, "Home.md")
    plan = by_path(aaron, "Projects/Plan.md")
    diagram = by_path(aaron, "Projects/assets/diagram.png")

    assert NoteMeta.objects.get(file=home).frontmatter == {"tags": ["daily", "Plans"], "custom": {"a": 1}}
    assert [(l.target_path, l.subpath, l.alias, l.embed, l.target_id) for l in Link.objects.filter(source=home)] == [
        ("Plan", "", "", False, plan.id),
        ("Plan", "Goals", "the goals", False, plan.id),
        ("diagram.png", "", "", True, diagram.id),
        # Unresolved links are kept, with nothing to point at.
        ("Missing note", "", "", False, None),
    ]
    assert {(t.name, t.key, t.in_frontmatter, t.in_body) for t in Tag.objects.filter(file=home)} == {
        ("daily", "daily", True, False),  # #daily in the Dataview block doesn't count
        ("Plans", "plans", True, False),
        ("inbox", "inbox", False, True),
    }
    assert [t.name for t in Tag.objects.filter(file=by_path(aaron, "Old encoding.md"))] == ["tag"]
    # Attachments aren't parsed.
    assert not NoteMeta.objects.filter(file=diagram).exists()


def test_running_twice_writes_nothing(aaron, vault):
    import_folder(vault, aaron)
    revisions = Revision.objects.count()

    report = import_folder(vault, aaron)

    assert (report.created, report.skipped, report.unchanged) == ([], [], 5)
    assert Revision.objects.count() == revisions


def test_updated_at_is_the_folder_modified_time(aaron, vault):
    os.utime(vault / "Projects/Plan.md", (1_700_000_000, 1_700_000_000))
    import_folder(vault, aaron)
    assert by_path(aaron, "Projects/Plan.md").updated_at.timestamp() == 1_700_000_000


def test_it_never_changes_or_deletes_what_vjournal_has(aaron, vault):
    import_folder(vault, aaron)
    plan = by_path(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "edited in vJournal\n", base_revision=plan.revision)
    write(vault, "Projects/Plan.md", b"edited in the folder\n")
    (vault / "Home.md").unlink()

    report = import_folder(vault, aaron)

    # The folder's different version comes in beside it, numbered.
    assert report.renamed == ["Projects/Plan.md -> Projects/Plan 2.md"]
    assert get_store().get(by_path(aaron, "Projects/Plan.md").storage_key) == b"edited in vJournal\n"
    assert get_store().get(by_path(aaron, "Projects/Plan 2.md").storage_key) == (
        b"---\ntags:\n  - projects\n---\nedited in the folder\n"
    )
    assert by_path(aaron, "Home.md").deleted_at is None
    # And running it again doesn't bring it in a third time.
    assert import_folder(vault, aaron).created == []


def test_old_daily_notes_come_in_named_by_date(aaron, tmp_path):
    root = tmp_path / "Vault"
    write(root, "Daily/2026/11/10.md", b"# Tuesday\n")
    write(root, "Dreams/2026-11-10.md", b"Date: [[Daily/2026/11/10|2026-11-10]]\n")

    report = import_folder(root, aaron)

    # The daily note keeps its date; the dream note takes its folder's name.
    assert report.renamed == [
        "Daily/2026/11/10.md -> Daily/2026-11-10.md",
        "Dreams/2026-11-10.md -> Dreams/Dreams 2026-11-10.md",
    ]
    dream = by_path(aaron, "Dreams/Dreams 2026-11-10.md")
    assert get_store().get(dream.storage_key) == b"---\ntags:\n  - dreams\n---\nDate: [[2026-11-10|2026-11-10]]\n"
    daily = dream.links_out.get().target
    assert daily.path == "2026-11-10.md"
    assert get_store().get(daily.storage_key) == b"---\ntags:\n  - daily\n---\n# Tuesday\n"


def test_a_missing_folder_is_refused(aaron, tmp_path):
    with pytest.raises(CantImport, match="isn't a folder"):
        import_folder(tmp_path / "nope", aaron)


def test_dry_run_writes_nothing(aaron, vault):
    report = import_folder(vault, aaron, dry_run=True)
    assert len(report.created) == 5
    assert not File.objects.exists() and not Folder.objects.exists()


def test_a_list_already_in_vjournal_is_never_touched(aaron, vault):
    groceries = services.create_list(aaron, "Groceries")
    write(vault, "Groceries.list", b"---\ntype: list\ntitle: Other\n---\n")

    report = import_folder(vault, aaron)

    # The incoming list is a different one, so it gets a number.
    assert "Groceries.list -> Groceries 2.list" in report.renamed
    groceries.file.refresh_from_db()
    assert (groceries.file.deleted_at, groceries.file.revision) == (None, 1)
    assert "title: Groceries" in get_store().get(groceries.file.storage_key).decode()
    # And the imported notes don't show up where lists do.
    assert [e.path for e in sharing.visible_files(aaron)] == ["Groceries 2.list", "Groceries.list"]


LIST_MD = b"---\ntype: list\ntitle: Packing\n---\n- [ ] Tent ^a1b2c3\n## Clothes\n- [x] Socks ^d4e5f6\n"


def test_markdown_lists_come_in_as_lists(aaron, tmp_path):
    root = tmp_path / "Export"
    write(root, "Packing.md", LIST_MD)
    write(root, "Trips/Hand made.md", b"---\ntype: list\ntitle: Hand made\n---\n- [ ] Rope\n")
    write(root, "Not a list.md", b"---\ntype: list\n---\nJust prose about lists.\n")
    write(root, "Trip.md", b"Bring the [[Packing]] list and [[Trips/Hand made]].\n")

    report = import_folder(root, aaron)

    packing = File.objects.get(owner=aaron, name="Packing.list")
    assert packing.kind == File.Kind.LIST and packing.folder is None
    assert get_store().get(packing.storage_key) == LIST_MD  # ids and bytes kept
    state = services.get_list(aaron, packing.id)
    assert [(i.text, i.checked, i.id) for i in state.doc.items] == [("Tent", False, "a1b2c3"), ("Socks", True, "d4e5f6")]
    # A hand-written list gets item ids, and moves to the top level.
    hand = File.objects.get(owner=aaron, name="Hand made.list")
    assert hand.folder is None
    assert services.get_list(aaron, hand.id).doc.items[0].id
    # Prose that only says it's a list stays a note.
    assert File.objects.get(owner=aaron, name="Not a list.md").kind == File.Kind.NOTE
    # Links to lists keep working: a list that left its folder is linked by name.
    trip = File.objects.get(owner=aaron, name="Trip.md")
    assert get_store().get(trip.storage_key) == b"Bring the [[Packing]] list and [[Hand made]].\n"
    assert "Packing.md" in report.created and not report.skipped

    # Safe to run twice, hand-written lists included.
    again = import_folder(root, aaron)
    assert (again.created, again.unchanged) == ([], 4)


def test_a_path_taken_by_a_list_is_skipped(aaron, vault):
    home = Folder.objects.create(owner=aaron, name="Household")
    state = services.create_list(aaron, "Plan")
    File.objects.filter(pk=state.file.id).update(name="Plan.md", folder=home)  # lists always end .list; force the clash
    write(vault, "Household/Plan.md", b"# a note")

    report = import_folder(vault, aaron)

    assert ("Household/Plan.md", "a list in vJournal already has this path") in report.skipped
    assert by_path(aaron, "Household/Plan.md").kind == "list"


def test_symlinks_are_skipped(aaron, vault):
    target = vault / "Projects/spec.pdf"
    moved = vault.parent / "spec.pdf"
    target.rename(moved)
    target.symlink_to(moved)

    report = import_folder(vault, aaron)

    assert ("Projects/spec.pdf", "a symlink") in report.skipped
    assert not File.objects.filter(name="spec.pdf").exists()


def test_names_vjournal_cant_store_are_skipped(aaron, vault):
    write(vault, "Projects/back\\slash.md", b"x")
    report = import_folder(vault, aaron)
    assert [path for path, _ in report.skipped] == ["Projects/back\\slash.md"]


def test_links_resolve_the_way_obsidian_does(aaron, tmp_path):
    root = tmp_path / "Vault"
    write(
        root,
        "Home.md",
        b"[[Plan]] [[2024/Plan]] [[Archive/2024/Plan]] [[plan|lower case]] [[spec.pdf]] [[Projects/Plan.md]] "
        b"[[#Top]] [[./Sibling]] [[Later]]",
    )
    write(root, "Sibling.md", b"")
    write(root, "Projects/Plan.md", b"")
    write(root, "Projects/spec.pdf", b"%PDF")
    write(root, "Archive/2024/Plan.md", b"")
    write(root, "Archive/2024/Notes.md", b"[[Plan]] [[../../Sibling]] [[../../../Outside]]")

    import_folder(root, aaron)

    def targets(path):
        source = by_path(aaron, path)
        return [
            (link.target_path, link.target.path if link.target else None) for link in Link.objects.filter(source=source)
        ]

    # Two notes were called Plan. Names are unique, so the one imported
    # second became "Plan 2", and every link that meant it now says so.
    # Links resolved the way Obsidian does before the rename: [[Plan]] meant
    # the shortest path, Projects/Plan.
    assert targets("Home.md") == [
        # Folders are flattened on the way in; links that name one still
        # find the note by name.
        ("Plan 2", "Plan 2.md"),  # was [[Plan]], the shortest path
        ("2024/Plan", "Plan.md"),  # path suffix, kept its name
        ("Archive/2024/Plan", "Plan.md"),  # full path
        ("Plan 2", "Plan 2.md"),  # was [[plan|lower case]]: case doesn't matter
        ("spec.pdf", "spec.pdf"),
        ("Plan 2.md", "Plan 2.md"),  # was [[Projects/Plan.md]]
        ("", "Home.md"),
        ("./Sibling", "Sibling.md"),
        ("Later", None),
    ]
    home = get_store().get(by_path(aaron, "Home.md").storage_key).decode()
    assert "[[Plan 2|lower case]]" in home and "[[Archive/2024/Plan]]" in home
    assert targets("Archive/2024/Notes.md") == [
        ("Plan", "Plan.md"),  # same folder first
        ("../../Sibling", "Sibling.md"),
        ("../../../Outside", None),
    ]

    # The missing note is imported later: the old link resolves without
    # Home.md getting a new revision.
    revision = by_path(aaron, "Home.md").revision
    write(root, "Inbox/Later.md", b"")
    import_folder(root, aaron)
    assert targets("Home.md")[-1] == ("Later", "Later.md")
    assert by_path(aaron, "Home.md").revision == revision


def test_export_includes_notes_and_attachments(aaron, vault, tmp_path):
    import_folder(vault, aaron)
    out = tmp_path / "export.tar.gz"
    call_command("export_files", output=str(out), stderr=io.StringIO())
    with tarfile.open(out) as tar:
        assert tar.extractfile("aaron/diagram.png").read() == PNG
        assert tar.extractfile("aaron/Home.md").read() == HOME


def test_the_command(aaron, vault):
    out, err = io.StringIO(), io.StringIO()
    call_command("import_notes", str(vault), owner="aaron", dry_run=True, stdout=out, stderr=err)
    assert "Dry run, nothing written. created 5," in out.getvalue()
    assert not File.objects.exists()

    out = io.StringIO()
    call_command("import_notes", str(vault), owner="aaron", stdout=out, stderr=err)
    assert out.getvalue().startswith("created 5,")

    with pytest.raises(CommandError, match="no vJournal user"):
        call_command("import_notes", str(vault), owner="nobody", stdout=out, stderr=err)
    with pytest.raises(CommandError, match="isn't a folder"):
        call_command("import_notes", str(vault / "nope"), owner="aaron", stdout=out, stderr=err)


def test_names_other_apps_allow_are_cleaned_and_linked(aaron, tmp_path):
    root = tmp_path / "Vault"
    write(root, "Posts/What is the open web?.md", b"# Open web\n")
    write(root, "Q3: plans/Goals.md", b"# Goals\n")
    write(root, "Index.md", b'See [[What is the open web?]] and [[Posts/What is the open web?|this]].\n')

    report = import_folder(root, aaron)

    assert not report.skipped
    assert "Posts/What is the open web?.md -> Posts/What is the open web.md" in report.renamed
    names = set(File.objects.filter(owner=aaron).values_list("name", flat=True))
    assert names == {"What is the open web.md", "Goals.md", "Index.md"}
    goals = File.objects.get(owner=aaron, name="Goals.md")
    assert Tag.objects.filter(file=goals, name="q3-plans").exists()
    index = File.objects.get(owner=aaron, name="Index.md")
    text = get_store().get(index.storage_key).decode()
    assert text == "See [[What is the open web]] and [[What is the open web|this]].\n"
    assert not Link.objects.filter(source=index, target=None).exists()
    # And it's still safe to run twice.
    assert import_folder(root, aaron).created == []
