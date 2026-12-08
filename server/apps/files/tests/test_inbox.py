"""The Inbox and filing into and out of collections (vTodo #609)."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import collections, editing, notes, permissions, services, sharing, tags
from apps.files.models import File, SyncClock
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture(autouse=True)
def enabled(settings, db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def text(file: File) -> str:
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def titles(user) -> list[str]:
    return sorted(item.title for item in collections.unfiled(user))


def test_inbox_is_unfiled_notes_and_lists_minus_what_never_belongs(aaron, avery):
    collections.create_collection(aaron, tag="vfitness", name="vFitness")
    collections.create_collection(aaron, tag="old", name="Old")
    collections.update_collection(aaron, collections.resolve_collection(aaron, "old").collection, is_archived=True)

    editing.create_note(aaron, "Garden plan", "Tomatoes #garden\n")
    editing.create_note(aaron, "vFitness - spec", "#vfitness/spec\n")  # in a collection by section
    editing.create_note(aaron, "vFitness overview", "#vfitness\n")
    editing.create_note(aaron, "Archived thing", "#old\n")  # archived collections still hold notes
    editing.create_note(aaron, "2026-12-01", "Daily\n")
    editing.create_note(aaron, "Dreams 2026-12-01", "Dreamt\n")
    editing.create_note(aaron, "daily", "---\ntags: [template]\n---\n{{date}}\n")
    editing.create_note(aaron, "Coffee", "#agent-memory/preferences\n")
    editing.create_note(aaron, "_tool state", "hidden\n")
    trip = services.create_list(aaron, "Camping trip").file
    editing.create_note(aaron, "Tent", '---\nlist: "[[Camping trip]]"\n---\nPoles\n')
    filed_list = services.create_list(aaron, "Launch checklist").file
    tags.add(filed_list, ["vfitness"])
    notes.create_file(aaron, None, "route.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    editing.create_note(avery, "Avery's note", "Hello\n")

    assert titles(aaron) == ["Camping trip", "Garden plan"]
    assert [i.file.pk for i in collections.unfiled(aaron) if i.file.kind == "list"] == [trip.pk]
    assert titles(avery) == ["Avery's note"]


@pytest.mark.parametrize(
    ("kind", "name", "tag_keys", "item_note", "excluded"),
    [
        ("note", "Garden plan.md", [], False, False),
        ("note", "2026-11-07.md", [], False, True),
        ("note", "2026-11-07 retro.md", [], False, False),
        ("note", "Dreams 2026-11-07.md", [], False, True),
        ("note", "Plan.md", ["template"], False, True),
        ("note", "Plan.md", ["templates"], False, False),
        ("note", "Plan.md", ["agent-memory/prefs"], False, True),
        ("note", "Tent.md", [], True, True),
        ("note", "_state.md", [], False, True),
        ("list", "2026-11-07.list", [], False, False),
        ("list", "Groceries.list", ["template"], False, True),
        ("attachment", "photo.png", [], False, True),
    ],
)
def test_inbox_excluded(kind, name, tag_keys, item_note, excluded):
    assert collections.inbox_excluded(kind, name, tag_keys, item_note) is excluded


def test_add_and_remove_notes_lists_and_files(aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    plain = editing.create_note(aaron, "Plan", "Body text\n").file
    tagged = editing.create_note(aaron, "Spec", "---\ntitle: Spec\ntags: [cpu]\n---\nBody #vfitness/old\n").file
    lst = services.create_list(aaron, "Checklist").file
    pdf = notes.create_file(aaron, None, "api.pdf", b"%PDF", author=aaron, ops=[{"op": "import"}])

    results = collections.add_to_collection(aaron, vfit, [plain, lst, pdf])
    assert [r.changed for r in results] == [True, True, True]
    assert text(plain) == "---\ntags:\n  - vfitness\n---\nBody text\n"
    assert tags.stored(lst) == ["vfitness"]
    assert tags.stored(pdf) == ["vfitness"]
    assert collections.unfiled(aaron) == []

    # Already in it: nothing changes. A section adds the section tag.
    rev = plain.revision
    assert collections.add_to_collection(aaron, vfit, [plain])[0].changed is False
    plain.refresh_from_db()
    assert plain.revision == rev
    collections.add_to_collection(aaron, vfit, [plain], section="Spec")
    assert "  - vfitness/Spec\n" in text(plain)
    contents = collections.collection_contents(aaron, collections.resolve_collection(aaron, "vfitness"))
    assert sorted(s.key for s in contents.sections) == ["old", "spec"]  # "old" is Spec's own body tag

    # Taking out removes the tag and every section tag, frontmatter and body.
    collections.remove_from_collection(aaron, vfit, [plain, tagged, lst, pdf])
    assert text(plain) == "Body text\n"
    assert text(tagged) == "---\ntitle: Spec\ntags: [cpu]\n---\nBody \n"
    assert tags.stored(lst) == [] and tags.stored(pdf) == []
    assert sorted(i.title for i in collections.unfiled(aaron)) == ["Checklist", "Plan", "Spec"]


def test_bad_sections_and_someone_elses_files_are_refused(aaron, avery):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    mine = editing.create_note(aaron, "Plan", "Body\n").file
    theirs = editing.create_note(avery, "Theirs", "Body\n").file
    with pytest.raises(ValidationError):
        collections.add_to_collection(aaron, vfit, [mine], section="a/b")
    with pytest.raises(ValidationError):
        collections.add_to_collection(aaron, vfit, [theirs])
    with pytest.raises(PermissionDenied):
        collections.add_to_collection(avery, vfit, [theirs])
    assert text(mine) == "Body\n"


def test_an_embedded_file_comes_out_with_its_note(aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    editing.create_note(aaron, "Route", "#vfitness\n![[route.png]]\n")
    pic = notes.create_file(aaron, None, "route.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    notes.resolve_links(aaron)
    with pytest.raises(ValidationError, match="embeds it"):
        collections.remove_from_collection(aaron, vfit, [pic])


def test_filing_into_a_shared_collection_asks_first(aaron, avery):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    sharing.share(aaron, vfit, "avery", "read")
    plan = editing.create_note(aaron, "Plan", "Body\n").file
    with pytest.raises(collections.ShareConfirmationNeeded) as exc:
        collections.add_to_collection(aaron, vfit, [plan])
    assert [c["name"] for c in exc.value.collections] == ["vFitness"]
    assert text(plan) == "Body\n"
    collections.add_to_collection(aaron, vfit, [plan], confirm_share=True)
    assert "vfitness" in text(plan)
    assert permissions.can_read(avery, plan)
