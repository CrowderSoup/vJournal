import io
import os
import tarfile

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.files import notefmt, services, sharing
from apps.files.models import File, Folder, Link, NoteMeta, Revision, Tag
from apps.files.storage import get_store
from apps.files.vault import VaultError, import_vault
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
    return next(f for f in File.objects.filter(owner=owner, **filters) if f.path == path)


def objects_on_disk(owner):
    """Every object in the local store for this owner's files."""
    return sorted(
        str(p.relative_to(settings.FILE_STORE_DIR))
        for f in File.objects.filter(owner=owner)
        for p in (settings.FILE_STORE_DIR / "files" / str(f.id)).glob("*")
    )


def test_import_creates_notes_attachments_and_folders(aaron, vault):
    report = import_vault(vault, aaron)

    assert report.created == [
        "Home.md",
        "Old encoding.md",
        "Projects/Plan.md",
        "Projects/assets/diagram.png",
        "Projects/spec.pdf",
    ]
    assert report.skipped == [] and report.deleted == []
    kinds = {f.path: f.kind for f in File.objects.filter(owner=aaron)}
    assert kinds == {
        "Home.md": "note",
        "Old encoding.md": "note",
        "Projects/Plan.md": "note",
        "Projects/assets/diagram.png": "attachment",
        "Projects/spec.pdf": "attachment",
    }
    assert sorted(f.path for f in Folder.objects.filter(owner=aaron)) == ["Projects", "Projects/assets"]


def test_contents_are_stored_byte_for_byte(aaron, vault):
    import_vault(vault, aaron)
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
    import_vault(vault, aaron)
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
    import_vault(vault, aaron)
    files = {f.id: (f.revision, f.updated_at) for f in File.objects.filter(owner=aaron)}
    revisions = list(Revision.objects.values_list("pk", flat=True))
    links = list(Link.objects.values_list("pk", "target_id"))
    tags = list(Tag.objects.values_list("pk", flat=True))
    objects = objects_on_disk(aaron)

    # Touch every file without changing it.
    for path in vault.rglob("*"):
        if path.is_file():
            os.utime(path)
    report = import_vault(vault, aaron)

    assert (report.created, report.updated, report.restored, report.deleted) == ([], [], [], [])
    assert (report.unchanged, report.reindexed, report.links_changed) == (5, 0, 0)
    assert {f.id: (f.revision, f.updated_at) for f in File.objects.filter(owner=aaron)} == files
    assert list(Revision.objects.values_list("pk", flat=True)) == revisions
    assert list(Link.objects.values_list("pk", "target_id")) == links
    assert list(Tag.objects.values_list("pk", flat=True)) == tags
    assert objects_on_disk(aaron) == objects


def test_a_changed_file_gets_a_new_revision(aaron, vault):
    import_vault(vault, aaron)
    write(vault, "Projects/Plan.md", b"# Plan\n#project #new\n")
    write(vault, "Projects/assets/diagram.png", PNG + b"more")

    report = import_vault(vault, aaron)

    assert report.updated == ["Projects/Plan.md", "Projects/assets/diagram.png"]
    assert report.unchanged == 3
    plan = by_path(aaron, "Projects/Plan.md")
    assert plan.revision == 2
    assert get_store().get(plan.storage_key) == b"# Plan\n#project #new\n"
    first = Revision.objects.get(file=plan, number=1)
    assert get_store().get(first.storage_key) == b"# Plan\n## Goals\n#project\n"  # history kept
    assert NoteMeta.objects.get(file=plan).revision == 2
    assert sorted(Tag.objects.filter(file=plan).values_list("name", flat=True)) == ["new", "project"]
    assert by_path(aaron, "Projects/assets/diagram.png").revision == 2
    assert by_path(aaron, "Home.md").revision == 1


def test_updated_at_is_the_vault_modified_time(aaron, vault):
    old = 1_700_000_000  # 2023-11-14
    os.utime(vault / "Home.md", (old, old))
    import_vault(vault, aaron)
    home = by_path(aaron, "Home.md")
    assert home.updated_at.timestamp() == old

    # Touched but unchanged: stays put. Changed: takes the new time.
    os.utime(vault / "Home.md", (old + 100, old + 100))
    write(vault, "Projects/Plan.md", b"# Plan v2\n")
    newer = 1_750_000_000
    os.utime(vault / "Projects/Plan.md", (newer, newer))
    import_vault(vault, aaron)
    assert by_path(aaron, "Home.md").updated_at.timestamp() == old
    assert by_path(aaron, "Projects/Plan.md").updated_at.timestamp() == newer


def test_files_imported_with_the_import_time_get_their_vault_time_back(aaron, vault):
    import_vault(vault, aaron)
    File.objects.update(updated_at=timezone.now())  # as imported before this rule
    import_vault(vault, aaron)
    disk = (vault / "Home.md").stat().st_mtime
    assert abs(by_path(aaron, "Home.md").updated_at.timestamp() - disk) < 0.001


def test_a_missing_file_is_soft_deleted_and_comes_back(aaron, vault):
    import_vault(vault, aaron)
    plan = by_path(aaron, "Projects/Plan.md")
    home = by_path(aaron, "Home.md")
    (vault / "Projects/Plan.md").unlink()

    report = import_vault(vault, aaron)

    assert report.deleted == ["Projects/Plan.md"]
    plan.refresh_from_db()
    assert plan.deleted_at is not None
    assert get_store().get(plan.storage_key) == b"# Plan\n## Goals\n#project\n"  # object kept
    assert Revision.objects.filter(file=plan).count() == 1
    # Links to it are kept, unresolved.
    assert list(Link.objects.filter(source=home, target_path="Plan").values_list("target_id", flat=True)) == [
        None,
        None,
    ]

    # Back with the same bytes: restored, no new revision, links work again.
    write(vault, "Projects/Plan.md", b"# Plan\n## Goals\n#project\n")
    report = import_vault(vault, aaron)
    assert (report.restored, report.created) == (["Projects/Plan.md"], [])
    plan.refresh_from_db()
    assert (plan.deleted_at, plan.revision) == (None, 1)
    assert set(Link.objects.filter(source=home, target_path="Plan").values_list("target_id", flat=True)) == {plan.id}

    # Gone and back changed: restored with a new revision.
    (vault / "Projects/Plan.md").unlink()
    import_vault(vault, aaron)
    write(vault, "Projects/Plan.md", b"# Plan v2\n")
    import_vault(vault, aaron)
    plan.refresh_from_db()
    assert (plan.deleted_at, plan.revision) == (None, 2)
    assert File.objects.filter(owner=aaron, name="Plan.md").count() == 1


def test_a_deleted_folder_deletes_what_was_in_it(aaron, vault):
    import_vault(vault, aaron)
    for path in ("Projects/assets/diagram.png", "Projects/spec.pdf", "Projects/Plan.md", "Projects/.hidden.md"):
        (vault / path).unlink()
    (vault / "Projects/assets").rmdir()
    (vault / "Projects").rmdir()

    report = import_vault(vault, aaron)

    assert report.deleted == ["Projects/Plan.md", "Projects/assets/diagram.png", "Projects/spec.pdf"]
    assert File.objects.filter(owner=aaron, deleted_at__isnull=True).count() == 2


def test_an_empty_vault_is_refused(aaron, vault, tmp_path):
    import_vault(vault, aaron)
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(VaultError, match="found no files"):
        import_vault(empty, aaron)
    assert File.objects.filter(owner=aaron, deleted_at__isnull=True).count() == 5

    report = import_vault(empty, aaron, allow_empty=True)
    assert len(report.deleted) == 5


def test_a_missing_folder_is_refused(aaron, tmp_path):
    with pytest.raises(VaultError, match="isn't a folder"):
        import_vault(tmp_path / "nope", aaron)


def test_dry_run_writes_nothing(aaron, vault):
    report = import_vault(vault, aaron, dry_run=True)
    assert len(report.created) == 5
    assert not File.objects.exists() and not Folder.objects.exists()

    import_vault(vault, aaron)
    write(vault, "Projects/Plan.md", b"changed")
    (vault / "Home.md").unlink()
    report = import_vault(vault, aaron, dry_run=True)
    assert (report.updated, report.deleted) == (["Projects/Plan.md"], ["Home.md"])
    assert by_path(aaron, "Projects/Plan.md").revision == 1
    assert by_path(aaron, "Home.md").deleted_at is None


def test_lists_are_never_touched(aaron, vault):
    groceries = services.create_list(aaron, "Groceries")
    write(vault, "Groceries.list", b"---\ntype: list\ntitle: Other\n---\n")

    report = import_vault(vault, aaron)

    assert ("Groceries.list", "a .list file (lists live in vJournal)") in report.skipped
    groceries.file.refresh_from_db()
    assert (groceries.file.deleted_at, groceries.file.revision) == (None, 1)
    assert "title: Groceries" in get_store().get(groceries.file.storage_key).decode()
    # And the vault doesn't show up where lists do.
    assert [e.path for e in sharing.visible_files(aaron)] == ["Groceries.list"]


def test_a_path_taken_by_a_list_is_skipped(aaron, vault):
    home = sharing.create_folder(aaron, "Household")
    state = services.create_list(aaron, "Plan", folder=home)
    File.objects.filter(pk=state.file.id).update(name="Plan.md")  # lists always end .list; force the clash
    write(vault, "Household/Plan.md", b"# a note")

    report = import_vault(vault, aaron)

    assert ("Household/Plan.md", "a list in vJournal already has this path") in report.skipped
    assert by_path(aaron, "Household/Plan.md").kind == "list"


def test_symlinks_are_skipped_and_never_delete(aaron, vault):
    import_vault(vault, aaron)
    target = vault / "Projects/spec.pdf"
    moved = vault.parent / "spec.pdf"
    target.rename(moved)
    target.symlink_to(moved)

    report = import_vault(vault, aaron)

    assert ("Projects/spec.pdf", "a symlink") in report.skipped
    assert report.deleted == []
    assert by_path(aaron, "Projects/spec.pdf").deleted_at is None


def test_names_vjournal_cant_store_are_skipped(aaron, vault):
    write(vault, "Projects/back\\slash.md", b"x")
    report = import_vault(vault, aaron)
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

    import_vault(root, aaron)

    def targets(path):
        source = by_path(aaron, path)
        return [
            (link.target_path, link.target.path if link.target else None) for link in Link.objects.filter(source=source)
        ]

    assert targets("Home.md") == [
        ("Plan", "Projects/Plan.md"),  # the shortest path
        ("2024/Plan", "Archive/2024/Plan.md"),  # path suffix
        ("Archive/2024/Plan", "Archive/2024/Plan.md"),  # full path
        ("plan", "Projects/Plan.md"),  # case doesn't matter
        ("spec.pdf", "Projects/spec.pdf"),
        ("Projects/Plan.md", "Projects/Plan.md"),
        ("", "Home.md"),
        ("./Sibling", "Sibling.md"),
        ("Later", None),
    ]
    assert targets("Archive/2024/Notes.md") == [
        ("Plan", "Archive/2024/Plan.md"),  # same folder first
        ("../../Sibling", "Sibling.md"),
        ("../../../Outside", None),
    ]

    # The missing note shows up later: the old link resolves without Home.md
    # getting a new revision.
    write(root, "Inbox/Later.md", b"")
    report = import_vault(root, aaron)
    assert report.links_changed == 1
    assert targets("Home.md")[-1] == ("Later", "Inbox/Later.md")
    assert by_path(aaron, "Home.md").revision == 1


def test_a_parser_upgrade_reindexes_without_new_revisions(aaron, vault, monkeypatch):
    import_vault(vault, aaron)
    revisions = Revision.objects.count()
    monkeypatch.setattr(notefmt, "PARSER_VERSION", notefmt.PARSER_VERSION + 1)

    report = import_vault(vault, aaron)

    assert (report.reindexed, report.unchanged) == (3, 2)  # the notes, then the attachments
    assert Revision.objects.count() == revisions
    assert set(NoteMeta.objects.values_list("parser_version", flat=True)) == {notefmt.PARSER_VERSION}
    assert import_vault(vault, aaron).reindexed == 0


def test_export_includes_notes_and_attachments(aaron, vault, tmp_path):
    import_vault(vault, aaron)
    out = tmp_path / "export.tar.gz"
    call_command("export_files", output=str(out), stderr=io.StringIO())
    with tarfile.open(out) as tar:
        assert tar.extractfile("aaron/Projects/assets/diagram.png").read() == PNG
        assert tar.extractfile("aaron/Home.md").read() == HOME


def test_the_command(aaron, vault):
    out, err = io.StringIO(), io.StringIO()
    call_command("import_notes", str(vault), owner="aaron", dry_run=True, stdout=out, stderr=err)
    assert "Dry run, nothing written. created 5," in out.getvalue()
    assert not File.objects.exists()

    out = io.StringIO()
    call_command("import_notes", str(vault), owner="aaron", stdout=out, stderr=err)
    assert out.getvalue().startswith("created 5,")
    (vault / "Home.md").unlink()
    out = io.StringIO()
    call_command("import_notes", str(vault), owner="aaron", stdout=out, stderr=err)
    assert "deleted: Home.md" in out.getvalue()

    with pytest.raises(CommandError, match="no vJournal user"):
        call_command("import_notes", str(vault), owner="nobody", stdout=out, stderr=err)


def test_changes_made_in_vjournal_are_left_for_the_push(aaron, vault):
    from apps.files import editing

    import_vault(vault, aaron)
    plan = by_path(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "edited in vJournal\n", base_revision=plan.revision)
    editing.create_note(aaron, "Ideas/New", "made in vJournal\n")
    write(vault, "Projects/Plan.md", b"edited in the vault\n")

    for _ in range(2):
        report = import_vault(vault, aaron)
        assert report.actions == [] and report.conflicts == []
        assert {p for p, _ in report.skipped} >= {"Projects/Plan.md", "Ideas/New.md"}
        assert report.deleted == []
    assert get_store().get(by_path(aaron, "Projects/Plan.md").storage_key) == b"edited in vJournal\n"
    assert not (vault / "Ideas").exists()
