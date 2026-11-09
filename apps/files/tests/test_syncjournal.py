"""Native journal hooks: source services, bulk imports, direct/admin ORM and rollback."""
import pytest
from apps.files import editing, services, item_notes
from apps.files.models import ChangeLog, File, Folder, Share, SyncClock, SyncFileState
from apps.files.syncjournal import sync_atomic
from apps.users.models import User

pytestmark = pytest.mark.django_db

@pytest.fixture(autouse=True)
def enabled(settings,db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)

@pytest.fixture
def users():
    return User.objects.create_user("aaron-test"), User.objects.create_user("avery-test")

def images(user):
    return list(ChangeLog.objects.filter(user=user).values_list("metadata", flat=True))

def test_content_create_edit_and_metadata_mutations(users):
    a, _ = users
    note = editing.create_note(a, "Projects/Plan.md", "one\n")
    assert images(a)[-1]["revision"] == 1
    assert images(a)[-1]["role"] == "owner"
    editing.update_note(a, note.file.id, "two\n", base_revision=1)
    editing.move_note(a, note.file.id, "Projects/Moved.md")
    assert images(a)[-1]["path"] == "Projects/Moved.md"
    assert images(a)[-1]["revision"] == 2
    editing.delete_note(a, note.file.id)
    assert images(a)[-1]["deleted"]
    assert images(a)[-1]["revision"] == 2
    editing.restore_note(a, note.file.id)
    assert not images(a)[-1]["deleted"]
    assert images(a)[-1]["revision"] == 2
    assert all(c.seq==c.metadata["version"] for c in ChangeLog.objects.all())
    seqs=list(ChangeLog.objects.values_list("seq",flat=True))
    assert seqs == list(range(1, SyncClock.objects.get(pk=1).watermark+1))

def test_direct_bulk_folder_rename_tracks_descendants(users):
    a, _ = users
    note=editing.create_note(a,"Old/Sub/Note.md","hello")
    Folder.objects.filter(owner=a,name="Old").update(name="New")
    assert images(a)[-1]["path"] == "New/Sub/Note.md"
    assert images(a)[-1]["revision"] == 1
    file=File.objects.get(pk=note.file.id)
    file.name="Renamed.md"
    File.objects.bulk_update([file],["name"])
    assert images(a)[-1]["path"] == "New/Sub/Renamed.md"

def test_inherited_share_and_revoke_keep_recipient_marker(users):
    a,b=users
    note=editing.create_note(a,"SharedFolder/Note.md","private")
    folder=Folder.objects.get(owner=a,name="SharedFolder")
    Share.objects.create(folder=folder,user=b,role="read")
    assert images(b)[-1]["path"] == "Shared/aaron-test/SharedFolder/Note.md"
    assert images(b)[-1]["role"] == "read"
    Share.objects.filter(folder=folder,user=b).update(role="edit")
    assert images(b)[-1]["role"] == "edit"
    Share.objects.filter(folder=folder,user=b).delete()
    assert images(b)[-1]["role"] == "revoked"
    assert SyncFileState.objects.get(user=b,file_id=note.file.id).metadata["role"] == "revoked"

def test_list_note_inherited_share_disappears_when_list_deleted(users):
    a,b=users
    lst=services.create_list(a,"Camping")
    lst=services.edit_list(a,lst.file.id,[{"op":"add","text":"Tent"}])
    Share.objects.create(file=lst.file,user=b,role="edit")
    note=item_notes.note_for_item(a,lst.file.id,lst.doc.items[0].id)
    assert SyncFileState.objects.get(user=b,file_id=note.id).metadata["role"] == "edit"
    services.delete_list(a,lst.file.id)
    assert SyncFileState.objects.get(user=b,file_id=note.id).metadata["role"] == "revoked"

def test_rollback_never_advances_watermark_or_publishes_image(users):
    a,_=users
    before=SyncClock.objects.get(pk=1).watermark
    with pytest.raises(RuntimeError):
        with sync_atomic():
            editing.create_note(a,"Rollback.md","must not appear")
            raise RuntimeError("rollback")
    assert SyncClock.objects.get(pk=1).watermark == before
    assert not File.objects.filter(name="Rollback.md").exists()
    assert not ChangeLog.objects.exists()

def test_vault_import_delete_uses_same_hooks(users,tmp_path):
    from apps.files.vault import import_vault
    a,_=users
    (tmp_path/"Imported.md").write_text("one")
    import_vault(tmp_path,a)
    assert images(a)[-1]["path"] == "Imported.md"
    (tmp_path/"Imported.md").unlink()
    import_vault(tmp_path,a,allow_empty=True)
    assert images(a)[-1]["deleted"]
