import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import editing, notes, sharing
from apps.files.models import File, Folder, Link, NoteMeta, Tag
from apps.files.services import Conflict
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def text_of(file_id) -> str:
    file = File.objects.get(pk=file_id)
    return get_store().get(file.storage_key).decode()


def ops_of(file_id) -> list:
    return [ops for (ops,) in File.objects.get(pk=file_id).revisions.values_list("ops")]


# --- create -------------------------------------------------------------------------


def test_create_adds_md(aaron):
    state = editing.create_note(aaron, "Garden", "# Garden\n#idea\n")
    assert (state.path, state.revision, state.text) == ("Garden.md", 1, "# Garden\n#idea\n")
    assert state.file.kind == File.Kind.NOTE and state.file.owner == aaron and state.file.folder is None
    assert list(Tag.objects.filter(file=state.file).values_list("name", flat=True)) == ["idea"]
    assert ops_of(state.file.id) == [[{"op": "create"}]]


def test_create_keeps_an_existing_md_and_normalizes_line_endings(aaron):
    state = editing.create_note(aaron, "Inbox.MD", "one\r\ntwo\r\n")
    assert state.path == "Inbox.MD"
    assert text_of(state.file.id) == "one\ntwo\n"


def test_a_taken_name_gets_a_number(aaron):
    editing.create_note(aaron, "Plan", "")
    assert editing.create_note(aaron, "plan.md", "again").path == "plan 2.md"
    # Anywhere: names are unique across folders, ignoring case.
    assert editing.create_note(aaron, "PLAN", "").path == "PLAN 3.md"
    assert editing.create_note(aaron, "Plan 2", "").path == "Plan 4.md"


def test_names_cant_have_characters_windows_refuses(aaron):
    for bad in ("Soup: the recipe", "Why?", 'A "quote"', "a|b", "a*b", "a<b>"):
        with pytest.raises(ValidationError, match="contain any of"):
            editing.create_note(aaron, bad, "")


def test_create_reuses_the_path_of_a_deleted_note(aaron):
    first = editing.create_note(aaron, "Plan", "old")
    editing.delete_note(aaron, first.file.id)
    second = editing.create_note(aaron, "Plan", "new")
    assert second.file.id != first.file.id


def test_folders_are_only_for_sharing(aaron):
    with pytest.raises(ValidationError, match="tag it #projects/ideas"):
        editing.create_note(aaron, "Projects/Ideas/Garden", "")
    with pytest.raises(ValidationError, match="no shared folder"):
        editing.create_note(aaron, "Shared/aaron/Projects/Garden", "")
    Folder.objects.create(owner=aaron, name="Projects")  # an old unshared folder
    with pytest.raises(ValidationError):
        editing.create_note(aaron, "Projects/Garden", "")
    assert not File.objects.exists()
    # Notes/ is the native app's name for the top level.
    assert editing.create_note(aaron, "Notes/Garden", "").path == "Garden.md"


@pytest.mark.parametrize("path", ["", "/", "Projects/", "a/../b\\", "Shared/avery", "Shared/avery/Plan"])
def test_create_refuses_bad_paths(aaron, avery, path):
    with pytest.raises(ValidationError):
        editing.create_note(aaron, path, "")


def test_create_resolves_links_both_ways(aaron):
    home = editing.create_note(aaron, "Home", "See [[Plan]].\n")
    link = Link.objects.get(source=home.file)
    assert link.target is None
    plan = editing.create_note(aaron, "Plan", "Back to [[Home]].\n")
    link.refresh_from_db()
    assert link.target_id == plan.file.id
    assert Link.objects.get(source=plan.file).target_id == home.file.id


def test_create_in_a_folder_shared_for_editing_belongs_to_the_owner(aaron, avery):
    trips = Folder.objects.create(owner=aaron, name="Trips")
    sharing.share(aaron, trips, "avery", "edit")
    state = editing.create_note(avery, "Shared/aaron/Trips/Japan/Packing", "- passport\n")
    assert state.file.owner == aaron
    assert state.file.path == "Trips/Japan/Packing.md"
    assert state.path == "Shared/aaron/Trips/Japan/Packing.md"
    assert state.file.revisions.get().author == avery


def test_create_in_a_read_only_shared_folder_is_refused(aaron, avery):
    trips = Folder.objects.create(owner=aaron, name="Trips")
    sharing.share(aaron, trips, "avery", "read")
    with pytest.raises(PermissionDenied):
        editing.create_note(avery, "Shared/aaron/Trips/Packing", "")
    with pytest.raises(PermissionDenied):
        editing.create_note(avery, "Shared/aaron/Trips/Japan/Packing", "")
    assert not Folder.objects.filter(name="Japan").exists()


def test_create_in_someone_elses_unshared_folder_looks_like_nothing_is_there(aaron, avery):
    Folder.objects.create(owner=aaron, name="Private")
    for path in ("Shared/aaron/Private/Note", "Shared/aaron/Nope/Note"):
        with pytest.raises(PermissionDenied):
            editing.create_note(avery, path, "")
    assert not File.objects.exists()


def test_create_refuses_huge_notes(aaron):
    with pytest.raises(ValidationError):
        editing.create_note(aaron, "Dump", "x" * (editing.MAX_NOTE_BYTES + 1))


# --- update -------------------------------------------------------------------------


def test_update_needs_the_current_revision(aaron):
    state = editing.create_note(aaron, "Plan", "v1\n")
    updated = editing.update_note(aaron, state.file.id, "v2 #new\n", base_revision=1)
    assert (updated.revision, updated.changed) == (2, True)
    assert text_of(state.file.id) == "v2 #new\n"
    assert NoteMeta.objects.get(file=state.file).revision == 2
    assert list(Tag.objects.filter(file=state.file).values_list("name", flat=True)) == ["new"]

    with pytest.raises(Conflict) as caught:
        editing.update_note(aaron, state.file.id, "stale\n", base_revision=1)
    assert caught.value.current_revision == 2
    assert text_of(state.file.id) == "v2 #new\n"


def test_update_with_the_same_text_makes_no_revision(aaron):
    state = editing.create_note(aaron, "Plan", "same\n")
    result = editing.update_note(aaron, state.file.id, "same\r\n", base_revision=1)
    assert (result.changed, result.revision) == (False, 1)


def test_update_relinks(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    home = editing.create_note(aaron, "Home", "nothing yet\n")
    editing.update_note(aaron, home.file.id, "See [[Plan]].\n", base_revision=1)
    assert Link.objects.get(source=home.file).target_id == plan.file.id


def test_update_by_an_editor_and_a_reader(aaron, avery):
    trips = Folder.objects.create(owner=aaron, name="Trips")
    sharing.share(aaron, trips, "avery", "read")
    state = editing.create_note(aaron, "Shared/aaron/Trips/Plan", "v1\n")
    with pytest.raises(PermissionDenied):
        editing.update_note(avery, state.file.id, "mine\n", base_revision=1)
    sharing.share(aaron, state.file.folder, "avery", "edit")
    result = editing.update_note(avery, state.file.id, "ours\n", base_revision=1)
    assert result.path == "Shared/aaron/Trips/Plan.md"
    assert result.file.owner == aaron
    assert result.file.revisions.get(number=2).author == avery


def test_update_by_a_stranger_looks_like_nothing_is_there(aaron, avery):
    state = editing.create_note(aaron, "Plan", "")
    with pytest.raises(File.DoesNotExist):
        editing.update_note(avery, state.file.id, "hi", base_revision=1)


def test_update_only_works_on_notes(aaron):
    from apps.files import services

    groceries = services.create_list(aaron, "Groceries")
    with pytest.raises(File.DoesNotExist):
        editing.update_note(aaron, groceries.file.id, "hi", base_revision=1)


# --- append -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "before, added, after",
    [
        ("", "- first", "- first\n"),
        ("# Today\n", "- coffee", "# Today\n- coffee\n"),
        ("# Today", "\n- coffee\n\n", "# Today\n- coffee\n"),
        ("# Today\n\n\n", "line one\nline two", "# Today\nline one\nline two\n"),
    ],
)
def test_append_adds_lines_at_the_end(aaron, before, added, after):
    state = editing.create_note(aaron, "Today", before)
    result = editing.append_to_note(aaron, state.file.id, added)
    assert result.text == after == text_of(state.file.id)
    assert ops_of(state.file.id)[-1] == [{"op": "append"}]


def test_append_needs_text(aaron):
    state = editing.create_note(aaron, "Today", "x\n")
    with pytest.raises(ValidationError):
        editing.append_to_note(aaron, state.file.id, "  \n")


def test_append_doesnt_need_a_base_revision(aaron):
    state = editing.create_note(aaron, "Today", "")
    editing.append_to_note(aaron, state.file.id, "one")
    editing.append_to_note(aaron, state.file.id, "two")
    assert text_of(state.file.id) == "one\ntwo\n"


def test_append_by_a_reader_is_refused(aaron, avery):
    state = editing.create_note(aaron, "Plan", "")
    sharing.share(aaron, state.file, "avery", "read")
    with pytest.raises(PermissionDenied):
        editing.append_to_note(avery, state.file.id, "hi")


# --- move, delete, restore ----------------------------------------------------------


def test_move_renames_and_relinks(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    home = editing.create_note(aaron, "Home", "[[Plan]]\n")
    moved = editing.move_note(aaron, plan.file.id, "Garden Plan")
    assert moved.path == "Garden Plan.md"
    assert moved.revision == 1  # contents didn't change
    # The link doesn't name the new name, so it stops resolving, as in
    # Obsidian without "update links on rename".
    assert list(Link.objects.filter(source=home.file).values_list("target", flat=True)) == [None]
    editing.move_note(aaron, plan.file.id, "Plan")
    assert Link.objects.filter(source=home.file, target=plan.file).count() == 1


def test_move_into_and_out_of_a_shared_folder(aaron, avery):
    trips = Folder.objects.create(owner=aaron, name="Trips")
    sharing.share(aaron, trips, "avery", "read")
    plan = editing.create_note(aaron, "Plan", "")
    moved = editing.move_note(aaron, plan.file.id, "Shared/aaron/Trips/Plan")
    assert (moved.path, moved.file.folder) == ("Shared/aaron/Trips/Plan.md", trips)
    assert editing.move_note(aaron, plan.file.id, "Plan").path == "Plan.md"
    with pytest.raises(ValidationError):
        editing.move_note(aaron, plan.file.id, "Trips/Plan")


def test_move_to_a_taken_name_gets_a_number(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    editing.create_note(aaron, "Other", "")
    assert editing.move_note(aaron, plan.file.id, "Other").path == "Other 2.md"
    # Moving within its own name doesn't clash with itself.
    assert editing.move_note(aaron, plan.file.id, "Other 2").path == "Other 2.md"


def test_move_to_where_it_is_does_nothing(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    assert editing.move_note(aaron, plan.file.id, "Plan.md").path == "Plan.md"


def test_only_the_owner_moves_or_deletes(aaron, avery):
    trips = Folder.objects.create(owner=aaron, name="Trips")
    sharing.share(aaron, trips, "avery", "edit")
    state = editing.create_note(aaron, "Shared/aaron/Trips/Plan", "")
    with pytest.raises(PermissionDenied):
        editing.move_note(avery, state.file.id, "Shared/aaron/Trips/Renamed")
    with pytest.raises(PermissionDenied):
        editing.delete_note(avery, state.file.id)


def test_cant_move_into_someone_elses_folder(aaron, avery):
    theirs = Folder.objects.create(owner=avery, name="Trips")
    sharing.share(avery, theirs, "aaron", "edit")
    state = editing.create_note(aaron, "Plan", "")
    with pytest.raises(ValidationError):
        editing.move_note(aaron, state.file.id, "Shared/avery/Trips/Plan")


def test_delete_and_restore(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    home = editing.create_note(aaron, "Home", "[[Plan]]\n")
    result = editing.delete_note(aaron, plan.file.id)
    assert result["path"] == "Plan.md"
    assert File.objects.get(pk=plan.file.id).deleted_at is not None
    assert Link.objects.get(source=home.file).target is None
    with pytest.raises(File.DoesNotExist):
        editing.update_note(aaron, plan.file.id, "x", base_revision=1)

    restored = editing.restore_note(aaron, plan.file.id)
    assert restored.file.deleted_at is None
    assert Link.objects.get(source=home.file).target_id == plan.file.id


def test_restore_when_the_path_is_taken(aaron):
    plan = editing.create_note(aaron, "Plan", "")
    editing.delete_note(aaron, plan.file.id)
    editing.create_note(aaron, "Plan", "newer")
    assert editing.restore_note(aaron, plan.file.id).path == "Plan 2.md"


def test_restore_by_someone_else(aaron, avery):
    state = editing.create_note(aaron, "Plan", "")
    editing.delete_note(aaron, state.file.id)
    with pytest.raises(File.DoesNotExist):
        editing.restore_note(avery, state.file.id)
    sharing.share(aaron, state.file, "avery", "edit")
    with pytest.raises(PermissionDenied):
        editing.restore_note(avery, state.file.id)


def test_imported_notes_are_editable(aaron):
    file = notes.create_file(aaron, None, "Old.md", b"from the vault\n", author=aaron, ops=[{"op": "import"}])
    editing.append_to_note(aaron, file.id, "from vJournal")
    assert text_of(file.id) == "from the vault\nfrom vJournal\n"


DAILY = """---
type: daily
---
# Saturday the 7th

## Briefing
- one

### Tasks
- two

## Notes
- earlier

```
## Not a heading
```
## Log

"""


@pytest.mark.parametrize(
    "heading, expected",
    [
        ("Notes", "## Not a heading\n```\n- new\n## Log"),  # the fence is part of the section
        ("## Notes", "## Not a heading\n```\n- new\n## Log"),
        ("Briefing", "### Tasks\n- two\n- new\n\n## Notes"),  # a subsection belongs to its section
        ("Tasks", "### Tasks\n- two\n- new\n\n## Notes"),
        ("Log", "## Log\n- new\n"),
        ("Not a heading", "## Log\n\n## Not a heading\n- new\n"),  # inside a code fence: added at the end
        ("### Ideas", "## Log\n\n### Ideas\n- new\n"),
    ],
)
def test_append_under_a_heading(aaron, heading, expected):
    state = editing.create_note(aaron, "2026-11-07", DAILY)
    result = editing.append_to_note(aaron, state.file.id, "- new", heading=heading)
    assert expected in result.text
    assert result.text.count("- new") == 1


def test_append_under_a_heading_of_the_wrong_level_adds_one(aaron):
    state = editing.create_note(aaron, "Note", "# Notes\nx\n")
    result = editing.append_to_note(aaron, state.file.id, "y", heading="## Notes")
    assert result.text == "# Notes\nx\n\n## Notes\ny\n"


def test_the_database_refuses_a_second_file_with_a_name(aaron):
    from django.db import IntegrityError, transaction

    from apps.files.models import File

    editing.create_note(aaron, "Plan", "")
    with pytest.raises(IntegrityError), transaction.atomic():
        File.objects.create(owner=aaron, name="PLAN.md", kind=File.Kind.NOTE, revision=1)
    # A deleted file doesn't hold its name, and other people have their own.
    plan = File.objects.get(owner=aaron, name="Plan.md")
    editing.delete_note(aaron, plan.id)
    File.objects.create(owner=aaron, name="plan.md", kind=File.Kind.NOTE, revision=1)
