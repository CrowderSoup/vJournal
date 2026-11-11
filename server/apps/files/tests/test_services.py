import threading

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from apps.files import listfmt, services, sharing
from apps.files.models import File, Folder, Revision, Share
from apps.files.paths import resolve_file
from apps.files.storage import get_store, revision_key
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def groceries(aaron):
    state = services.create_list(aaron, "Groceries")
    return services.edit_list(
        aaron,
        state.file.id,
        [
            {"op": "add", "text": "Bananas", "section": "Produce"},
            {"op": "add", "text": "Milk", "section": "Dairy"},
        ],
    )


def test_create_writes_revision_one(aaron):
    state = services.create_list(aaron, "Groceries")
    file = state.file
    assert (file.name, file.kind, file.revision, file.path) == ("Groceries.list", "list", 1, "Groceries.list")
    assert get_store().get(file.storage_key).decode() == "---\ntype: list\ntitle: Groceries\n---\n"
    assert list(file.revisions.values_list("number", "ops")) == [(1, [{"op": "create"}])]


def test_create_in_a_folder(aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    state = services.create_list(aaron, "Costco / Sams", folder=home)
    assert state.file.path == "Household/Costco - Sams.list"


def test_cannot_create_in_a_folder_nobody_shares(aaron):
    old = Folder.objects.create(owner=aaron, name="Household")  # from before folders went away
    with pytest.raises(ValidationError, match="only for sharing"):
        services.create_list(aaron, "Groceries", folder=old)


def test_cannot_create_in_someone_elses_folder(aaron, avery):
    theirs = Folder.objects.create(owner=avery, name="Mine")
    with pytest.raises(PermissionDenied):
        services.create_list(aaron, "Sneaky", folder=theirs)


def test_edit_makes_a_new_revision_and_keeps_the_old_one(aaron, groceries):
    milk = next(i for i in groceries.doc.items if i.text == "Milk")
    result = services.edit_list(aaron, groceries.file.id, [{"op": "check", "id": milk.id}])
    assert result.changed and result.revision == 3
    old = get_store().get(Revision.objects.get(file=result.file, number=2).storage_key).decode()
    assert f"- [ ] Milk ^{milk.id}" in old
    assert f"- [x] Milk ^{milk.id}" in get_store().get(result.file.storage_key).decode()


def test_get_list_reads_the_current_revision(aaron, groceries):
    state = services.get_list(aaron, groceries.file.id)
    assert state.revision == 2
    assert [i["text"] for i in state.as_dict()["items"]] == ["Bananas", "Milk"]


def test_an_edit_that_changes_nothing_makes_no_revision(aaron, groceries):
    bananas = groceries.doc.items[0]
    services.edit_list(aaron, groceries.file.id, [{"op": "check", "id": bananas.id}])
    again = services.edit_list(aaron, groceries.file.id, [{"op": "check", "id": bananas.id}])
    assert not again.changed and again.revision == 3
    assert Revision.objects.filter(file=groceries.file).count() == 3


def test_stale_base_revision_is_a_conflict(aaron, groceries):
    bananas = groceries.doc.items[0]
    services.edit_list(aaron, groceries.file.id, [{"op": "check", "id": bananas.id}], base_revision=2)
    with pytest.raises(services.Conflict) as err:
        services.edit_list(aaron, groceries.file.id, [{"op": "remove", "id": bananas.id}], base_revision=2)
    assert err.value.current_revision == 3


def test_a_batch_is_all_or_nothing(aaron, groceries):
    bananas = groceries.doc.items[0]
    with pytest.raises(listfmt.ItemNotFound):
        services.edit_list(
            aaron, groceries.file.id, [{"op": "check", "id": bananas.id}, {"op": "check", "id": "gone00"}]
        )
    state = services.get_list(aaron, groceries.file.id)
    assert state.revision == 2 and not state.doc.items[0].checked


def test_delete_hides_the_list_and_keeps_shares_and_revisions(aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    file_id = groceries.file.id
    keys = [revision_key(file_id, number) for number in range(1, groceries.revision + 1)]
    bodies = {key: get_store().get(key) for key in keys}
    rev_rows = list(Revision.objects.filter(file_id=file_id).order_by("number").values_list("number", "ops"))
    share_ids = list(Share.objects.filter(file_id=file_id).values_list("id", flat=True))

    result = services.delete_list(aaron, file_id)

    assert result == {"id": str(file_id), "path": "Groceries.list", "revision": groceries.revision}
    file = File.objects.get(pk=file_id)
    assert file.deleted_at is not None
    assert list(Revision.objects.filter(file_id=file_id).order_by("number").values_list("number", "ops")) == rev_rows
    assert list(Share.objects.filter(file_id=file_id).values_list("id", flat=True)) == share_ids
    for key, body in bodies.items():
        assert get_store().get(key) == body
    with pytest.raises(File.DoesNotExist):
        services.get_list(aaron, file_id)
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, file_id)
    with pytest.raises(File.DoesNotExist):
        services.edit_list(aaron, file_id, [{"op": "clear_checked"}])
    # The name is free for a new list. The deleted one still holds its history.
    created = services.create_list(aaron, "Groceries")
    assert created.file.path == "Groceries.list" and created.file.id != file_id
    assert resolve_file(aaron, "Groceries").id == created.file.id


def test_only_the_owner_can_delete(aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    with pytest.raises(PermissionDenied, match="only the owner"):
        services.delete_list(avery, groceries.file.id)
    assert File.objects.get(pk=groceries.file.id).deleted_at is None


def test_adding_a_list_to_a_shared_folder_does_not_make_you_its_owner(aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    state = services.create_list(avery, "Costco", folder=home)
    with pytest.raises(PermissionDenied, match="only the owner"):
        services.delete_list(avery, state.file.id)
    services.delete_list(aaron, state.file.id)
    assert File.objects.get(pk=state.file.id).deleted_at is not None
    assert get_store().get(revision_key(state.file.id, 1))


def test_a_stranger_deleting_learns_nothing(avery, groceries):
    with pytest.raises(File.DoesNotExist):
        services.delete_list(avery, groceries.file.id)
    assert File.objects.get(pk=groceries.file.id).deleted_at is None


def test_restore_is_owner_only_and_history_survives(aaron, avery, groceries):
    sharing.share(aaron, groceries.file, "avery", "edit")
    file_id = groceries.file.id
    milk = next(i for i in groceries.doc.items if i.text == "Milk")
    rev_rows = list(Revision.objects.filter(file_id=file_id).order_by("number").values_list("number", "ops"))
    old = get_store().get(revision_key(file_id, groceries.revision))
    services.delete_list(aaron, file_id)

    with pytest.raises(PermissionDenied, match="only the owner can restore"):
        services.restore_list(avery, file_id)
    stranger = User.objects.create_user("rosa")
    with pytest.raises(File.DoesNotExist):
        services.restore_list(stranger, file_id)
    assert File.objects.get(pk=file_id).deleted_at is not None

    restored = services.restore_list(aaron, file_id)
    assert restored.file.deleted_at is None
    assert restored.revision == groceries.revision
    assert [i.text for i in restored.doc.items] == ["Bananas", "Milk"]
    assert list(Revision.objects.filter(file_id=file_id).order_by("number").values_list("number", "ops")) == rev_rows
    assert get_store().get(revision_key(file_id, groceries.revision)) == old
    assert Share.objects.filter(file_id=file_id, user=avery, role="edit").exists()
    assert services.get_list(avery, file_id).revision == groceries.revision

    edited = services.edit_list(avery, file_id, [{"op": "check", "id": milk.id}])
    assert edited.revision == groceries.revision + 1
    assert f"- [ ] Milk ^{milk.id}" in old.decode()
    assert Revision.objects.filter(file_id=file_id).count() == groceries.revision + 1


def test_a_folder_editor_cannot_restore(aaron, avery):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    state = services.create_list(aaron, "Groceries", folder=home)
    services.delete_list(aaron, state.file.id)
    with pytest.raises(PermissionDenied, match="only the owner can restore"):
        services.restore_list(avery, state.file.id)
    assert File.objects.get(pk=state.file.id).deleted_at is not None


def test_restore_numbers_a_list_whose_name_was_taken(aaron, groceries):
    file_id = groceries.file.id
    services.delete_list(aaron, file_id)
    new = services.create_list(aaron, "Groceries")
    restored = services.restore_list(aaron, file_id)
    assert restored.file.name == "Groceries 2.list" and restored.file.deleted_at is None
    assert File.objects.get(pk=new.file.id).name == "Groceries.list"


def test_other_people_cant_see_or_edit(avery, groceries):
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, groceries.file.id)
    with pytest.raises(File.DoesNotExist):
        services.edit_list(avery, groceries.file.id, [{"op": "clear_checked"}])


def test_empty_or_oversized_batches_are_rejected(aaron, groceries):
    with pytest.raises(listfmt.ListFormatError):
        services.edit_list(aaron, groceries.file.id, [])
    with pytest.raises(listfmt.ListFormatError):
        services.edit_list(aaron, groceries.file.id, [{"op": "clear_checked"}] * 201)


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs real row locks")
def test_concurrent_edits_to_different_items_both_land():
    """Two people tapping different items at the same moment: neither is lost."""
    aaron = User.objects.create_user("aaron")
    state = services.create_list(aaron, "Groceries")
    adds = [{"op": "add", "text": f"Item {n}"} for n in range(20)]
    state = services.edit_list(aaron, state.file.id, adds)
    ids = [item.id for item in state.doc.items]
    errors = []

    def check(item_id):
        try:
            services.edit_list(aaron, state.file.id, [{"op": "check", "id": item_id}])
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=check, args=(item_id,)) for item_id in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    final = services.get_list(aaron, state.file.id)
    assert all(item.checked for item in final.doc.items)
    assert final.revision == 2 + len(ids)


def test_file_lifecycle_transitions(aaron, groceries):
    file = File.objects.get(pk=groceries.file.id)
    assert file.lifecycle is File.Lifecycle.LIVE
    assert not file.restore()
    assert file.soft_delete()
    when = file.deleted_at
    assert file.is_deleted and not file.soft_delete()
    assert file.deleted_at == when  # a second delete keeps the first time
    assert file.restore() and file.lifecycle is File.Lifecycle.LIVE
