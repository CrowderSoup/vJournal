import pytest
from django.core.exceptions import ValidationError

from apps.files import editing, tags
from apps.files.models import File, Tag
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def photo(aaron):
    return File.objects.create(owner=aaron, name="photo.png", kind=File.Kind.ATTACHMENT)


def rows(file):
    return {(t.name, t.key, t.in_frontmatter, t.in_body, t.stored) for t in Tag.objects.filter(file=file)}


def test_add_stores_tags_on_an_attachment(photo):
    assert tags.add(photo, ["#Personal/Health", "trip", "TRIP"]) == ["personal/health", "trip"]
    assert rows(photo) == {
        ("Personal/Health", "personal/health", False, False, True),
        ("trip", "trip", False, False, True),
    }
    assert tags.stored(photo) == ["Personal/Health", "trip"]


def test_add_again_changes_nothing(photo):
    tags.add(photo, ["trip"])
    assert tags.add(photo, ["Trip"]) == []
    assert rows(photo) == {("trip", "trip", False, False, True)}


def test_remove(photo):
    tags.add(photo, ["trip", "beach"])
    assert tags.remove(photo, ["#Trip", "nope"]) == ["trip"]
    assert tags.stored(photo) == ["beach"]


@pytest.mark.parametrize("bad", ["", "#", "two words", "2026", "a,b", "#x#y"])
def test_rejects_what_isnt_a_tag(photo, bad):
    with pytest.raises(ValidationError):
        tags.add(photo, [bad])
    assert rows(photo) == set()


def test_notes_take_no_stored_tags_and_lists_do(aaron):
    note = editing.create_note(aaron, "Plan", "text\n").file
    lst = File.objects.create(owner=aaron, name="Groceries.list", kind=File.Kind.LIST)
    with pytest.raises(ValidationError):
        tags.add(note, ["x"])
    assert tags.add(lst, ["vFitness", "#vfitness/ops"]) == ["vfitness", "vfitness/ops"]
    assert tags.stored(lst) == ["vFitness", "vfitness/ops"]
    assert tags.remove(lst, ["vfitness/ops"]) == ["vfitness/ops"]
    assert tags.stored(lst) == ["vFitness"]


def test_rebuilding_a_notes_tags_keeps_stored_rows(aaron):
    # Notes never get stored tags through apps.files.tags, but the rebuild
    # mustn't drop one whatever the file is.
    state = editing.create_note(aaron, "Plan", "#old #both\n")
    Tag.objects.filter(file=state.file, key="both").update(stored=True)
    Tag.objects.create(file=state.file, name="kept", key="kept", stored=True)

    editing.update_note(aaron, state.file.id, "---\ntags: [both]\n---\n#new\n", base_revision=1)

    assert rows(state.file) == {
        ("both", "both", True, False, True),
        ("kept", "kept", False, False, True),
        ("new", "new", False, True, False),
    }

    editing.update_note(aaron, state.file.id, "nothing\n", base_revision=2)
    assert rows(state.file) == {("both", "both", False, False, True), ("kept", "kept", False, False, True)}
