import threading

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.files import listfmt, services
from apps.files.models import File, Folder, Revision
from apps.files.storage import get_store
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


def test_create_in_a_folder(aaron):
    home = Folder.objects.create(owner=aaron, name="Household")
    state = services.create_list(aaron, "Costco / Sams", folder=home)
    assert state.file.path == "Household/Costco - Sams.list"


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
