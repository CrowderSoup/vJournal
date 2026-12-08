"""Dropping a collection's name prefix (vTodo #609, phase 2): notes are
renamed and every link to them keeps finding them, or nothing changes."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import collections, editing, notes, renaming, services
from apps.files.models import File, Link, SyncClock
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


@pytest.fixture
def vfit(aaron):
    return collections.create_collection(aaron, tag="vfitness", name="vFitness", hide_prefix="vFitness - ")


def test_relink_rewrites_targets_and_keeps_headings_aliases_and_code():
    rename = {"vFitness - spec": "spec", "Notes/vFitness - spec.md": "Notes/spec.md"}.get
    before = (
        "See [[vFitness - spec]], [[vFitness - spec#Ops|the ops]], ![[vFitness - spec]] and "
        "[[ vFitness - spec | spaced ]] and [[Notes/vFitness - spec.md]] and [[Other]].\n"
        "`[[vFitness - spec]]`\n```\n[[vFitness - spec]]\n```\n"
    )
    assert renaming.relink(before, rename) == (
        "See [[spec]], [[spec#Ops|the ops]], ![[spec]] and "
        "[[ spec | spaced ]] and [[Notes/spec.md]] and [[Other]].\n"
        "`[[vFitness - spec]]`\n```\n[[vFitness - spec]]\n```\n"
    )


def test_plan_shows_renames_and_what_gets_skipped(aaron, vfit):
    editing.create_note(aaron, "vFitness - spec-ops", "#vfitness/spec\n")
    editing.create_note(aaron, "vFitness - code", "#vfitness\n")
    editing.create_note(aaron, "code", "Someone else's code note\n")  # taken
    editing.create_note(aaron, "vFitness - packing", "#vfitness\n")
    services.create_list(aaron, "packing")  # [[packing]] would change target
    editing.create_note(aaron, "vFitness overview", "#vfitness\n")  # no prefix
    editing.create_note(aaron, "vFitness - outside", "Not in the collection\n")
    editing.create_note(aaron, "Index", "[[vFitness - spec-ops]] [[vFitness - spec-ops#x]]\n")
    notes.resolve_links(aaron)

    got = {r.old_name: (r.new_name, r.problem, r.linked_from) for r in renaming.plan(aaron, vfit)}
    assert got == {
        "vFitness - code.md": ("code.md", "you already have a note called code", 0),
        "vFitness - packing.md": ("packing.md", "a list is called packing, and [[packing]] links to it would change", 0),
        "vFitness - spec-ops.md": ("spec-ops.md", "", 1),
    }


def test_apply_renames_and_rewrites_every_link(aaron, vfit):
    spec = editing.create_note(aaron, "vFitness - spec-ops", "# Spec\nSee [[vFitness - spec-ops#Ops]].\n#vfitness/spec\n").file
    code = editing.create_note(aaron, "vFitness - code", "Uses ![[vFitness - spec-ops]]\n#vfitness/code\n").file
    index = editing.create_note(
        aaron, "Index", "---\nrelated: \"[[vFitness - code]]\"\n---\n[[vFitness - spec-ops|Ops]] and [[vFitness - code]]\n"
    ).file
    trip = services.create_list(aaron, "Tasks").file
    services.edit_list(aaron, trip.id, [{"op": "add", "text": "Read the spec"}])
    item = services.get_list(aaron, trip.id).doc.items[0]
    services.edit_list(aaron, trip.id, [{"op": "set_note", "id": item.id, "note": "vFitness - spec-ops"}])
    notes.resolve_links(aaron)

    done = renaming.apply(aaron, vfit)
    assert {r.new_name for r in done if r.ok} == {"spec-ops.md", "code.md"}
    spec.refresh_from_db()
    code.refresh_from_db()
    assert (spec.name, code.name) == ("spec-ops.md", "code.md")
    assert text(spec) == "# Spec\nSee [[spec-ops#Ops]].\n#vfitness/spec\n"
    assert text(code) == "Uses ![[spec-ops]]\n#vfitness/code\n"
    assert text(index) == "---\nrelated: \"[[code]]\"\n---\n[[spec-ops|Ops]] and [[code]]\n"
    assert services.get_list(aaron, trip.id).doc.items[0].note == "spec-ops"
    assert set(Link.objects.filter(source=index).values_list("target_id", flat=True)) == {spec.pk, code.pk}
    vfit.refresh_from_db()
    assert vfit.hide_prefix == ""  # nothing left with it
    # Doing it again finds nothing to do.
    assert renaming.plan(aaron, vfit, "vFitness - ") == []


def test_a_link_that_would_break_refuses_and_changes_nothing(aaron, vfit, monkeypatch):
    spec = editing.create_note(aaron, "vFitness - spec", "#vfitness\n").file
    index = editing.create_note(aaron, "Index", "[[vFitness - spec]]\n").file
    notes.resolve_links(aaron)
    monkeypatch.setattr(renaming, "relink", lambda text, rename: text)  # pretend it can't rewrite
    with pytest.raises(ValidationError, match="break a link in Index"):
        renaming.apply(aaron, vfit)
    spec.refresh_from_db()
    vfit.refresh_from_db()
    assert spec.name == "vFitness - spec.md" and vfit.hide_prefix == "vFitness - "
    assert text(index) == "[[vFitness - spec]]\n"


def test_skipped_notes_keep_the_prefix_hidden(aaron, vfit):
    editing.create_note(aaron, "vFitness - code", "#vfitness\n")
    editing.create_note(aaron, "code", "taken\n")
    editing.create_note(aaron, "vFitness - spec", "#vfitness\n")
    done = renaming.apply(aaron, vfit)
    assert sorted((r.new_name, r.ok) for r in done) == [("code.md", False), ("spec.md", True)]
    vfit.refresh_from_db()
    assert vfit.hide_prefix == "vFitness - "


def test_only_the_owner_and_only_with_a_prefix(aaron, avery, vfit):
    with pytest.raises(PermissionDenied):
        renaming.plan(avery, vfit)
    bare = collections.create_collection(aaron, tag="cpu", name="CPU")
    with pytest.raises(ValidationError, match="no prefix"):
        renaming.plan(aaron, bare)
