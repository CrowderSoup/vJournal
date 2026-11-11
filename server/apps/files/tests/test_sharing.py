import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import services, sharing
from apps.files.models import File, Share
from apps.files.paths import PathNotFound, resolve_deleted_file, resolve_file
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def rosa(db):
    return User.objects.create_user("rosa")


@pytest.fixture
def household(aaron):
    # Folders are only for sharing: this one starts out shared with kim.
    User.objects.create_user("kim")
    return sharing.create_folder(aaron, "Household", usernames=["kim"], role="read")


def add(user, state, text):
    return services.edit_list(user, state.file.id, [{"op": "add", "text": text}])


# --- sharing one file ------------------------------------------------------


def test_read_share_lets_them_read_but_not_edit(aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "avery", "read")
    assert services.get_list(avery, groceries.file.id).doc.title == "Groceries"
    with pytest.raises(PermissionDenied):
        add(avery, groceries, "Milk")


def test_edit_share_lets_them_edit_and_their_name_is_on_the_revision(aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "Avery", "edit")  # usernames are case-insensitive
    result = add(avery, groceries, "Milk")
    assert result.file.owner == aaron
    assert result.file.revisions.get(number=2).author == avery


def test_resharing_changes_the_role(aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "avery", "edit")
    sharing.share(aaron, groceries.file, "avery", "read")
    assert Share.objects.get().role == "read"
    with pytest.raises(PermissionDenied):
        add(avery, groceries, "Milk")


def test_unshare_takes_access_away_immediately_and_deletes_nothing(aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "avery", "edit")
    add(avery, groceries, "Milk")
    assert sharing.unshare(aaron, groceries.file, "avery") is True
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, groceries.file.id)
    assert [i.text for i in services.get_list(aaron, groceries.file.id).doc.items] == ["Milk"]
    assert sharing.unshare(aaron, groceries.file, "avery") is False


def test_only_the_owner_shares(aaron, avery, rosa):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "avery", "edit")
    with pytest.raises(PermissionDenied):
        sharing.share(avery, groceries.file, "rosa", "edit")
    with pytest.raises(PermissionDenied):
        sharing.unshare(avery, groceries.file, "avery")
    with pytest.raises(PermissionDenied):
        sharing.shares_of(avery, groceries.file)


def test_bad_shares_are_rejected(aaron, avery):
    groceries = services.create_list(aaron, "Groceries")
    with pytest.raises(sharing.UnknownUser, match="sign in once"):
        sharing.share(aaron, groceries.file, "nobody", "read")
    with pytest.raises(ValidationError):
        sharing.share(aaron, groceries.file, "avery", "admin")
    with pytest.raises(ValidationError):
        sharing.share(aaron, groceries.file, "aaron", "read")


def test_shares_of_lists_who_has_access(aaron, avery, rosa):
    groceries = services.create_list(aaron, "Groceries")
    sharing.share(aaron, groceries.file, "rosa", "read")
    sharing.share(aaron, groceries.file, "avery", "edit")
    assert [(s.user.username, s.role) for s in sharing.shares_of(aaron, groceries.file)] == [
        ("avery", "edit"),
        ("rosa", "read"),
    ]


# --- shared folders ----------------------------------------------------------


def test_folder_share_covers_everything_inside_including_later_files(aaron, avery, household):
    sharing.share(aaron, household, "avery", "edit")
    pantry = sharing.create_folder(aaron, "Pantry", parent=household)
    later = services.create_list(aaron, "Staples", folder=pantry)  # added after the share
    add(avery, later, "Rice")
    assert services.get_list(avery, later.file.id).doc.items[0].text == "Rice"


def test_editor_can_add_lists_to_a_shared_folder_and_the_owner_owns_them(aaron, avery, household):
    sharing.share(aaron, household, "avery", "edit")
    made = services.create_list(avery, "Costco", folder=household)
    assert made.file.owner == aaron
    assert made.file.revisions.get(number=1).author == avery
    assert services.get_list(aaron, made.file.id).doc.title == "Costco"


def test_reader_cant_add_to_a_shared_folder(aaron, avery, household):
    sharing.share(aaron, household, "avery", "read")
    with pytest.raises(PermissionDenied):
        services.create_list(avery, "Costco", folder=household)
    with pytest.raises(PermissionDenied):
        sharing.create_folder(avery, "Sub", parent=household)


def test_the_strongest_role_wins(aaron, avery, household):
    sharing.share(aaron, household, "avery", "read")
    groceries = services.create_list(aaron, "Groceries", folder=household)
    sharing.share(aaron, groceries.file, "avery", "edit")
    add(avery, groceries, "Milk")  # edit on the file beats read on the folder


def test_unsharing_a_folder_removes_access_to_everything_in_it(aaron, avery, household):
    sharing.share(aaron, household, "avery", "edit")
    groceries = services.create_list(aaron, "Groceries", folder=household)
    sharing.unshare(aaron, household, "avery")
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, groceries.file.id)


def test_a_share_doesnt_leak_to_sibling_folders(aaron, avery, rosa, household):
    sharing.share(aaron, household, "avery", "edit")
    private = sharing.create_folder(aaron, "Private", usernames=["rosa"])
    secret = services.create_list(aaron, "Gifts", folder=private)
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, secret.file.id)


# --- what you see -----------------------------------------------------------


def test_visible_files_shows_yours_then_shared_under_the_owner(aaron, avery, rosa, household):
    sharing.share(aaron, household, "avery", "edit")
    services.create_list(aaron, "Groceries", folder=household)
    sub = sharing.create_folder(aaron, "Pantry", parent=household)
    services.create_list(aaron, "Staples", folder=sub)
    gifts = services.create_list(aaron, "Gifts")
    sharing.share(aaron, gifts.file, "avery", "read")
    services.create_list(aaron, "Private")
    services.create_list(avery, "Art supplies")
    services.create_list(rosa, "Not shared")

    seen = [(e.path, e.role) for e in sharing.visible_files(avery)]
    assert seen == [
        ("Art supplies.list", "owner"),
        ("Shared/aaron/Gifts.list", "read"),
        ("Shared/aaron/Household/Groceries.list", "edit"),
        ("Shared/aaron/Household/Pantry/Staples.list", "edit"),
    ]


def test_deleted_lists_drop_out_of_indexes_and_path_lookup(aaron, avery, household):
    sharing.share(aaron, household, "avery", "edit")
    groceries = services.create_list(aaron, "Groceries", folder=household)
    staples = services.create_list(aaron, "Staples", folder=household)
    gifts = services.create_list(aaron, "Gifts")
    sharing.share(aaron, gifts.file, "avery", "read")
    services.delete_list(aaron, groceries.file.id)
    services.delete_list(aaron, gifts.file.id)

    assert [e.path for e in sharing.visible_files(aaron)] == ["Shared/aaron/Household/Staples.list"]
    assert [e.path for e in sharing.visible_files(avery)] == ["Shared/aaron/Household/Staples.list"]
    for user, ref in (
        (aaron, "Shared/aaron/Household/Groceries"),
        (aaron, "Groceries"),
        (aaron, "Gifts"),
        (aaron, str(groceries.file.id)),
        (avery, "Shared/aaron/Household/Groceries"),
        (avery, "Shared/aaron/Gifts"),
        (avery, str(gifts.file.id)),
    ):
        with pytest.raises(PathNotFound):
            resolve_file(user, ref)
    assert resolve_file(aaron, "Shared/aaron/Household/Staples").id == staples.file.id
    assert resolve_file(aaron, "Staples").id == staples.file.id  # names are unique per person
    assert resolve_deleted_file(aaron, "Shared/aaron/Household/Groceries").id == groceries.file.id
    assert resolve_deleted_file(aaron, "Groceries").id == groceries.file.id
    assert resolve_deleted_file(avery, "Shared/aaron/Gifts").id == gifts.file.id


def test_home_page_shows_shared_lists(client, aaron, avery, household):
    sharing.share(aaron, household, "avery", "read")
    services.create_list(aaron, "Groceries", folder=household)
    client.force_login(avery)
    page = client.get("/shared/").content.decode()
    assert "Shared with you" in page and 'href="/shared/?path=Shared%2Faaron"' in page
    folder = client.get("/shared/?path=Shared/aaron/Household").content.decode()
    assert ">Groceries<" in folder and "read-only" in folder
