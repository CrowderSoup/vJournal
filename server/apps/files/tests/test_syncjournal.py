"""Native journal hooks: source services, bulk imports, direct/admin ORM and rollback."""

import pytest

from apps.files import editing, item_notes, notes, services, sharing
from apps.files.models import ChangeLog, File, Folder, Share, SyncClock, SyncFileState
from apps.files.syncjournal import sync_atomic
from apps.users.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings, db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def users():
    return User.objects.create_user("aaron-test"), User.objects.create_user(
        "avery-test"
    )


def old_note(owner, path, text):
    """A note in folders nobody shares, as notes were before folders went
    away: folder structure is still in the data until flatten_folders runs."""
    *parents, name = path.split("/")
    folder = None
    with sync_atomic():
        for part in parents:
            folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
        file = notes.create_file(owner, folder, name, text.encode(), author=owner, ops=[editing.CREATE_OP])
    return editing.NoteState(file=file, path=file.path, text=text)


def images(user):
    return list(ChangeLog.objects.filter(user=user).values_list("metadata", flat=True))


def test_content_create_edit_and_metadata_mutations(users):
    a, _ = users
    note = old_note(a, "Projects/Plan.md", "one\n")
    assert images(a)[-1]["revision"] == 1
    assert images(a)[-1]["role"] == "owner"
    editing.update_note(a, note.file.id, "two\n", base_revision=1)
    editing.move_note(a, note.file.id, "Moved.md")
    # A rename takes it out of the old unshared folder, which never showed.
    assert images(a)[-1]["path"] == "Notes/Moved.md"
    assert images(a)[-1]["revision"] == 2
    editing.delete_note(a, note.file.id)
    assert images(a)[-1]["deleted"]
    assert images(a)[-1]["revision"] == 2
    editing.restore_note(a, note.file.id)
    assert not images(a)[-1]["deleted"]
    assert images(a)[-1]["revision"] == 2
    assert all(c.seq == c.metadata["version"] for c in ChangeLog.objects.all())
    seqs = list(ChangeLog.objects.values_list("seq", flat=True))
    assert seqs == list(range(1, SyncClock.objects.get(pk=1).watermark + 1))


def test_direct_bulk_folder_rename_tracks_descendants(users):
    a, b = users
    note = old_note(a, "Old/Sub/Note.md", "hello")
    Share.objects.create(folder=Folder.objects.get(owner=a, name="Old"), user=b, role="read")
    Folder.objects.filter(owner=a, name="Old").update(name="New")
    assert images(a)[-1]["path"] == "Shared/aaron-test/New/Sub/Note.md"
    assert images(a)[-1]["revision"] == 1
    file = File.objects.get(pk=note.file.id)
    file.name = "Renamed.md"
    File.objects.bulk_update([file], ["name"])
    assert images(a)[-1]["path"] == "Shared/aaron-test/New/Sub/Renamed.md"
    assert images(b)[-1]["path"] == "Shared/aaron-test/New/Sub/Renamed.md"


def test_inherited_share_and_revoke_keep_recipient_marker(users):
    a, b = users
    note = old_note(a, "SharedFolder/Note.md", "private")
    folder = Folder.objects.get(owner=a, name="SharedFolder")
    Share.objects.create(folder=folder, user=b, role="read")
    assert images(b)[-1]["path"] == "Shared/aaron-test/SharedFolder/Note.md"
    assert images(b)[-1]["role"] == "read"
    Share.objects.filter(folder=folder, user=b).update(role="edit")
    assert images(b)[-1]["role"] == "edit"
    Share.objects.filter(folder=folder, user=b).delete()
    assert images(b)[-1]["role"] == "revoked"
    assert (
        SyncFileState.objects.get(user=b, file_id=note.file.id).metadata["role"]
        == "revoked"
    )


def test_the_last_unshare_moves_the_folders_files_for_the_owner(users):
    a, b = users
    home = sharing.create_folder(a, "Household", usernames=[b.username])
    note = editing.create_note(a, "Shared/aaron-test/Household/Chores.md", "x\n")
    assert images(a)[-1]["path"] == "Shared/aaron-test/Household/Chores.md"
    sharing.unshare(a, home, b.username)
    state = SyncFileState.objects.get(user=a, file_id=note.file.id).metadata
    assert (state["path"], state["revision"]) == ("Notes/Chores.md", 2)  # moved, and tagged
    assert SyncFileState.objects.get(user=b, file_id=note.file.id).metadata["role"] == "revoked"
    assert all(c.seq == c.metadata["version"] for c in ChangeLog.objects.all())


def test_list_note_inherited_share_disappears_when_list_deleted(users):
    a, b = users
    lst = services.create_list(a, "Camping")
    lst = services.edit_list(a, lst.file.id, [{"op": "add", "text": "Tent"}])
    Share.objects.create(file=lst.file, user=b, role="edit")
    note = item_notes.note_for_item(a, lst.file.id, lst.doc.items[0].id)
    assert SyncFileState.objects.get(user=b, file_id=note.id).metadata["role"] == "edit"
    services.delete_list(a, lst.file.id)
    assert (
        SyncFileState.objects.get(user=b, file_id=note.id).metadata["role"] == "revoked"
    )
    services.restore_list(a, lst.file.id)
    state = SyncFileState.objects.get(user=b, file_id=note.id).metadata
    assert (state["role"], state["path"]) == ("edit", "Shared/aaron-test/Tent.md")
    # Taking the list: line out of the note takes it away from b.
    editing.update_note(a, note.id, "just mine\n", base_revision=note.revision)
    assert SyncFileState.objects.get(user=b, file_id=note.id).metadata["role"] == "revoked"


def test_rollback_never_advances_watermark_or_publishes_image(users):
    a, _ = users
    before = SyncClock.objects.get(pk=1).watermark
    with pytest.raises(RuntimeError):
        with sync_atomic():
            editing.create_note(a, "Rollback.md", "must not appear")
            raise RuntimeError("rollback")
    assert SyncClock.objects.get(pk=1).watermark == before
    assert not File.objects.filter(name="Rollback.md").exists()
    assert not ChangeLog.objects.exists()


def test_folder_import_uses_same_hooks(users, tmp_path):
    from apps.files.importing import import_folder

    a, _ = users
    (tmp_path / "Imported.md").write_text("one")
    import_folder(tmp_path, a)
    assert images(a)[-1]["path"] == "Notes/Imported.md"


@pytest.mark.django_db(transaction=True)
def test_postgres_watermark_never_passes_an_uncommitted_lower_sequence(settings):
    from queue import SimpleQueue
    from threading import Event, Thread

    from django.db import connection, connections

    from apps.files.syncjournal import reconcile

    if connection.vendor != "postgresql":
        pytest.skip("needs real PostgreSQL row locks")
    SyncClock.objects.get_or_create(pk=1)
    user = User.objects.create_user("clock-concurrency")
    a_allocated, b_started, b_wrote, release = Event(), Event(), Event(), Event()
    errors = SimpleQueue()

    def writer_a():
        try:
            with sync_atomic() as clock:
                editing.create_note(user, "A.md", "a")
                reconcile(clock)
                a_allocated.set()
                assert release.wait(10)
        except BaseException as e:
            errors.put(e)
        finally:
            connections.close_all()

    def writer_b():
        try:
            b_started.set()
            editing.create_note(user, "B.md", "b")
            b_wrote.set()
        except BaseException as e:
            errors.put(e)
        finally:
            connections.close_all()

    a = Thread(target=writer_a)
    b = Thread(target=writer_b)
    a.start()
    try:
        assert a_allocated.wait(10)
        b.start()
        assert b_started.wait(10)
        assert not b_wrote.wait(0.2)
        assert SyncClock.objects.get(pk=1).watermark == 0
        assert not ChangeLog.objects.filter(user=user).exists()
    finally:
        release.set()
        a.join(10)
        if b.ident is not None:
            b.join(10)
    assert not a.is_alive() and not b.is_alive()
    if not errors.empty():
        raise errors.get()
    assert list(ChangeLog.objects.filter(user=user).values_list("seq", flat=True)) == [
        1,
        2,
    ]
    assert SyncClock.objects.get(pk=1).watermark == 2


@pytest.fixture
def store_reads(monkeypatch):
    from apps.files.storage import get_store

    keys = []
    cls = type(get_store())
    original = cls.get

    def counting(self, key):
        keys.append(key)
        return original(self, key)

    monkeypatch.setattr(cls, "get", counting)
    return keys


def seed_vault(owner, recipient, settings, notes=150, lists=30):
    """A vault built while native sync was off, as production's was."""
    settings.NATIVE_SYNC_ENABLED = False
    for i in range(notes):
        old_note(owner, f"Team/N{i}.md", f"note {i}\n")
    for i in range(lists):
        lst = services.create_list(owner, f"List {i}")
        services.edit_list(owner, lst.file.id, [{"op": "add", "text": "Milk"}])
    Share.objects.create(
        folder=Folder.objects.get(owner=owner, name="Team"), user=recipient, role="read"
    )
    settings.NATIVE_SYNC_ENABLED = True


def test_a_write_reconciles_only_what_it_touched(
    users, settings, django_assert_max_num_queries, store_reads
):
    from django.core.management import call_command

    a, b = users
    seed_vault(a, b, settings)
    call_command("reconcile_native_sync", verbosity=0)
    assert SyncFileState.objects.filter(user=a).count() == 180
    assert SyncFileState.objects.filter(user=b).count() == 150
    note = File.objects.get(owner=a, name="N7.md")
    store_reads.clear()
    with django_assert_max_num_queries(60):
        editing.update_note(a, note.id, "edited\n", base_revision=1)
    # Only the edited note's own bytes, never every list's for its title.
    assert all(str(note.id) in key for key in store_reads)
    assert [c.file_id for c in ChangeLog.objects.order_by("-seq")[:2]] == [note.id] * 2


def test_full_reconcile_bootstraps_once_then_records_nothing(users, settings):
    from django.core.management import call_command

    a, b = users
    seed_vault(a, b, settings, notes=5, lists=2)
    call_command("reconcile_native_sync", verbosity=0)
    first = SyncClock.objects.get(pk=1).watermark
    assert first == 7 + 5  # a sees 7 files, b the 5 shared notes
    call_command("reconcile_native_sync", verbosity=0)
    assert SyncClock.objects.get(pk=1).watermark == first


def test_deleting_a_folder_revokes_its_files_for_recipients(users):
    a, b = users
    note = old_note(a, "Box/Inner/Note.md", "x")
    box = Folder.objects.get(owner=a, name="Box")
    Share.objects.create(folder=box, user=b, role="read")
    assert SyncFileState.objects.get(user=b, file_id=note.file.id).metadata["role"] == "read"
    box.delete()
    assert SyncFileState.objects.get(user=b, file_id=note.file.id).metadata["role"] == "revoked"
    assert SyncFileState.objects.get(user=a, file_id=note.file.id).metadata["role"] == "revoked"


def test_queryset_update_that_changes_its_own_filter_still_reconciles(users):
    a, b = users
    note = old_note(a, "Here/Note.md", "x")
    there = Folder.objects.create(owner=a, name="There")
    Share.objects.create(folder=there, user=b, role="read")
    File.objects.filter(folder__name="Here").update(folder=there)
    assert SyncFileState.objects.get(user=b, file_id=note.file.id).metadata["path"] == (
        "Shared/aaron-test/There/Note.md"
    )


def test_reconciled_images_match_the_slow_path(users):
    """The batched roles and paths agree with permissions.grant_role and
    paths.display_path for every image, across owners, folder shares,
    direct shares, nested folders and list item notes."""
    from apps.files import permissions
    from apps.files.syncjournal import metadata

    a, b = users
    c = User.objects.create_user("third-test")
    old_note(a, "Top/Mid/Deep/Note.md", "x")
    old_note(a, "Top/Other.md", "y")
    loose = editing.create_note(a, "Loose.md", "z")
    Share.objects.create(folder=Folder.objects.get(owner=a, name="Mid"), user=b, role="read")
    Share.objects.create(folder=Folder.objects.get(owner=a, name="Top"), user=b, role="edit")
    Share.objects.create(file=loose.file, user=c, role="read")
    lst = services.create_list(a, "Camp")
    lst = services.edit_list(a, lst.file.id, [{"op": "add", "text": "Tent"}])
    Share.objects.create(file=lst.file, user=c, role="edit")
    item_notes.note_for_item(a, lst.file.id, lst.doc.items[0].id)
    states = list(SyncFileState.objects.all())
    assert len(states) > 8
    for state in states:
        file = File.objects.get(pk=state.file_id)
        role = permissions.grant_role(state.user, file)
        expected = metadata(state.user, file, role=role, version=state.metadata["version"])
        assert state.metadata == expected, (state.user.username, file.path)
    # And nobody who can see a file is missing its image.
    for user in (a, b, c):
        for file in File.objects.all():
            if permissions.grant_role(user, file) is not None:
                assert SyncFileState.objects.filter(user=user, file_id=file.id).exists(), (
                    user.username,
                    file.path,
                )


def _img(**over):
    base = {"version": 1, "id": "x", "path": "Plan.md", "kind": "note", "title": "Plan",
            "revision": 1, "content_hash": "h", "modified_at": 0, "role": "owner", "deleted": False}
    return {**base, **over}


@pytest.mark.parametrize(
    "old, new, op",
    [
        (None, _img(), "create"),
        (None, _img(deleted=True), "delete"),
        (None, None, None),
        (_img(), _img(), None),
        (_img(), _img(revision=2), "update"),
        (_img(), _img(path="Moved.md"), "move"),
        (_img(), _img(role="read"), "share_change"),
        (_img(), _img(deleted=True), "delete"),
        (_img(deleted=True), _img(), "update"),  # restored
        (_img(), None, "share_change"),  # access lost
        (_img(role="revoked"), None, None),  # already told
        (_img(role="revoked"), _img(), "share_change"),  # access back
    ],
)
def test_transition_table(old, new, op):
    from apps.files.syncjournal import transition

    step = transition(old, new)
    assert (step and step[0]) == op
    if new is None and op:
        assert step[1] == {**old, "role": "revoked"}
