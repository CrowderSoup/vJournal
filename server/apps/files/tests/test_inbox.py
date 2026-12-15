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

    editing.create_note(aaron, "2026-12-02.MD", "Daily, shouted\n")
    editing.create_note(aaron, "2026-12-03 2", "A daily note whose name was taken\n")
    editing.create_note(aaron, "Dreams 2026-12-01 2", "Dreamt twice\n")
    editing.create_note(aaron, "٢٠٢٦-١٢-٠١", "Not a date the app writes\n")

    assert titles(aaron) == ["Camping trip", "Garden plan", "٢٠٢٦-١٢-٠١"]
    assert [i.file.pk for i in collections.unfiled(aaron) if i.file.kind == "list"] == [trip.pk]
    assert titles(avery) == ["Avery's note"]
    # The sidebar's count is the same query, counted.
    assert collections.unfiled_count(aaron) == 3
    assert collections.unfiled_count(avery) == 1


@pytest.mark.parametrize(
    ("kind", "name", "tag_keys", "item_note", "excluded"),
    [
        ("note", "Garden plan.md", [], False, False),
        ("note", "2026-11-07.md", [], False, True),
        ("note", "2026-11-07.MD", [], False, True),
        ("note", "٢٠٢٦-١١-٠٧.md", [], False, False),
        ("note", "2026-11-07 retro.md", [], False, False),
        ("note", "2026-11-07 2.md", [], False, True),
        ("note", "Dreams 2026-11-07 2.md", [], False, True),
        ("note", "2026-11-07 2b.md", [], False, False),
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


def test_filing_twice_in_one_call_files_once(aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    plan = editing.create_note(aaron, "Plan", "Body\n").file
    results = collections.add_to_collection(aaron, vfit, [plan, plan])
    assert [r.changed for r in results] == [True]
    assert text(plan) == "---\ntags:\n  - vfitness\n---\nBody\n"
    assert len(collections.remove_from_collection(aaron, vfit, [plan, plan])) == 1
    assert text(plan) == "Body\n"


def test_a_file_deleted_before_the_lock_is_refused(aaron):
    from django.utils import timezone

    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    plan = editing.create_note(aaron, "Plan", "Body\n").file
    File.objects.filter(pk=plan.pk).update(deleted_at=timezone.now())  # `plan` still looks live
    with pytest.raises(ValidationError, match="deleted"):
        collections.add_to_collection(aaron, vfit, [plan])


def test_a_note_that_cant_be_taken_out_changes_nothing(aaron):
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    lst = services.create_list(aaron, "Checklist").file
    tags.add(lst, ["vfitness"])
    # A column-0 comment inside the list: frontmatter the server can't
    # rewrite safely, so the tag would stay.
    odd = editing.create_note(aaron, "Odd", "---\ntags:\n  - vfitness\n# why\n  - b\n---\nBody\n").file
    with pytest.raises(ValidationError, match="safely"):
        collections.remove_from_collection(aaron, vfit, [lst, odd])
    assert tags.stored(lst) == ["vfitness"]  # rolled back with the rest
    assert "vfitness" in text(odd)


@pytest.mark.parametrize(
    ("before", "add", "remove", "after"),
    [
        # Blank lines in the list: nothing left behind.
        ("---\ntags:\n  - a\n\n  - b\ntitle: x\n---\nB\n", [], ["a", "b"], "---\ntitle: x\n---\nB\n"),
        # A flow list over several lines is one value.
        ("---\ntags: [\n  a,\n  b\n  ]\n---\nB\n", [], ["a"], "---\ntags:\n  - b\n---\nB\n"),
        # A quoted key is the same key.
        ('---\n"tags": [a]\n---\nB\n', ["c"], [], "---\ntags:\n  - a\n  - c\n---\nB\n"),
        # tag: and tags: both, merged where the first was.
        ("---\ntag: a\nt: 1\ntags: b\n---\nB\n", [], ["a"], "---\ntags:\n  - b\nt: 1\n---\nB\n"),
        # Names YAML would read as something else are quoted.
        ("B\n", ["-", "true"], [], '---\ntags:\n  - "-"\n  - "true"\n---\nB\n'),
        # A frontmatter tag no #tag could be still comes out.
        ("---\ntags: [v1.0, x]\n---\nB\n", [], ["v1.0"], "---\ntags:\n  - x\n---\nB\n"),
        # Only \n splits lines.
        ("---\nt: a\u2028b\n---\nB\n", ["c"], [], "---\nt: a\u2028b\ntags:\n  - c\n---\nB\n"),
    ],
)
def test_retag_keeps_frontmatter_valid(before, add, remove, after):
    from apps.files import notefmt

    result = tags.retag(before, add=add, remove=remove)
    assert result == after
    block, _ = notefmt.split_frontmatter(result)
    assert block is None or notefmt.parse_frontmatter(block)[1]
