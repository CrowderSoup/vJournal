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


def test_an_agent_can_preview_but_not_rename(aaron, vfit):
    from apps.users.agents import create_agent

    agent, _ = create_agent(parent=aaron, name="vHub")
    spec = editing.create_note(aaron, "vFitness - spec", "#vfitness\n").file
    assert [r.new_name for r in renaming.plan(agent, vfit)] == ["spec.md"]
    with pytest.raises(PermissionDenied):
        renaming.apply(agent, vfit)
    spec.refresh_from_db()
    vfit.refresh_from_db()
    assert spec.name == "vFitness - spec.md" and vfit.hide_prefix == "vFitness - "


def test_chained_renames_go_through_temporary_names(aaron, vfit):
    outer = editing.create_note(aaron, "vFitness - vFitness - z", "#vfitness\n").file
    inner = editing.create_note(aaron, "vFitness - z", "#vfitness\n").file
    index = editing.create_note(aaron, "Index", "[[vFitness - vFitness - z]] [[vFitness - z]]\n").file
    notes.resolve_links(aaron)
    renaming.apply(aaron, vfit)
    outer.refresh_from_db()
    inner.refresh_from_db()
    assert (outer.name, inner.name) == ("vFitness - z.md", "z.md")
    assert text(index) == "[[vFitness - z]] [[z]]\n"
    # One still starts with the prefix, so it stays hidden.
    vfit.refresh_from_db()
    assert vfit.hide_prefix == "vFitness - "


def test_a_skipped_note_keeps_its_name_from_the_note_behind_it(aaron, vfit):
    editing.create_note(aaron, "vFitness - vFitness - z", "#vfitness\n")
    editing.create_note(aaron, "vFitness - z", "#vfitness\n")
    editing.create_note(aaron, "z", "outside\n")  # so vFitness - z stays
    got = {r.old_name: r.problem for r in renaming.plan(aaron, vfit)}
    assert got == {
        "vFitness - vFitness - z.md": "you already have a note called vFitness - z",
        "vFitness - z.md": "you already have a note called z",
    }
    assert all(not r.ok for r in renaming.apply(aaron, vfit))


def test_relink_keeps_the_escaped_pipe_in_a_table():
    rename = {"vFitness - spec": "spec"}.get
    before = "| Doc | Link |\n|---|---|\n| a | [[vFitness - spec\\|Ops]] |\n| b | [[vFitness - spec#H\\|x]] |\n"
    assert renaming.relink(before, rename) == "| Doc | Link |\n|---|---|\n| a | [[spec\\|Ops]] |\n| b | [[spec#H\\|x]] |\n"


def test_prefixes_match_whatever_case_and_form(aaron):
    import unicodedata

    coll = collections.create_collection(aaron, tag="strasse", name="Straße", hide_prefix="STRASSE - ")
    editing.create_note(aaron, "Straße - plan", "#strasse\n")
    editing.create_note(aaron, unicodedata.normalize("NFD", "Café - menu"), "#strasse\n")
    assert [r.new_name for r in renaming.plan(aaron, coll)] == ["plan.md"]
    cafe = collections.create_collection(aaron, tag="cafe", name="Café", hide_prefix="café - ")
    editing.create_note(aaron, unicodedata.normalize("NFD", "Café - hours"), "#cafe\n")
    assert [r.new_name for r in renaming.plan(aaron, cafe)] == ["hours.md"]
    # An accent is part of its letter: "Cafe" doesn't match "Café".
    plain = collections.create_collection(aaron, tag="cafe2", name="Cafe", hide_prefix="Cafe")
    editing.create_note(aaron, unicodedata.normalize("NFD", "Café x"), "#cafe2\n")
    assert renaming.plan(aaron, plain) == []


def test_md_in_any_case_and_folder_links(aaron, vfit):
    spec = editing.create_note(aaron, "vFitness - Spec", "#vfitness\n").file
    File.objects.filter(pk=spec.pk).update(name="vFitness - Spec.MD")
    services.create_list(aaron, "Spec")
    [r] = renaming.plan(aaron, vfit)
    assert (r.new_name, r.problem) == ("Spec.MD", "a list is called Spec, and [[Spec]] links to it would change")
    assert r.as_dict()["to"] == "Spec"
    assert renaming._with_stem("vFitness - spec/", "spec") == "spec"
    assert renaming._with_stem("Notes/vFitness - spec.MD", "spec") == "Notes/spec.MD"


def test_new_names_that_would_change_what_a_link_finds_are_skipped(aaron, vfit):
    notes.create_file(aaron, None, "spec", b"plain", author=aaron, ops=[{"op": "import"}])
    editing.create_note(aaron, "vFitness - spec", "#vfitness\n")
    editing.create_note(aaron, "vFitness - plan", "#vfitness\n")
    editing.create_note(aaron, "Ideas", "Someday: [[plan]]\n")  # finds nothing yet
    notes.resolve_links(aaron)
    got = {r.old_name: r.problem for r in renaming.plan(aaron, vfit)}
    assert got == {
        "vFitness - plan.md": "[[plan]] in Ideas.md finds nothing now, and would find this note",
        "vFitness - spec.md": "a file is called spec, and [[spec]] links to it would change",
    }


def test_many_list_items_are_relinked_in_batches(aaron, vfit):
    editing.create_note(aaron, "vFitness - spec", "#vfitness\n")
    tasks = services.create_list(aaron, "Tasks").file
    count = services.MAX_OPS_PER_EDIT + 5
    for at in range(0, count, 100):
        services.edit_list(aaron, tasks.id, [{"op": "add", "text": f"t{i}"} for i in range(at, min(at + 100, count))])
    items = services.get_list(aaron, tasks.id).doc.items
    for at in range(0, count, 100):
        services.edit_list(
            aaron, tasks.id, [{"op": "set_note", "id": i.id, "note": "vFitness - spec"} for i in items[at : at + 100]]
        )
    renaming.apply(aaron, vfit)
    assert {i.note for i in services.get_list(aaron, tasks.id).doc.items} == {"spec"}


def test_a_list_edit_that_fails_is_a_clean_error(aaron, vfit, monkeypatch):
    from apps.files import listfmt

    spec = editing.create_note(aaron, "vFitness - spec", "#vfitness\n").file
    tasks = services.create_list(aaron, "Tasks").file
    services.edit_list(aaron, tasks.id, [{"op": "add", "text": "Read"}])
    item = services.get_list(aaron, tasks.id).doc.items[0]
    services.edit_list(aaron, tasks.id, [{"op": "set_note", "id": item.id, "note": "vFitness - spec"}])

    def broken(*args, **kwargs):
        raise listfmt.ListFormatError("no such item")

    monkeypatch.setattr(services, "edit_list", broken)
    with pytest.raises(ValidationError, match="Couldn't update the links in Tasks.list"):
        renaming.apply(aaron, vfit)
    spec.refresh_from_db()
    assert spec.name == "vFitness - spec.md"


def test_linked_from_counts_links_from_the_batch_but_not_deleted_notes(aaron, vfit):
    editing.create_note(aaron, "vFitness - spec", "#vfitness\n")
    editing.create_note(aaron, "vFitness - code", "[[vFitness - spec]]\n#vfitness\n")
    gone = editing.create_note(aaron, "Old", "[[vFitness - spec]]\n").file
    notes.mark_deleted(gone)
    notes.resolve_links(aaron)
    got = {r.old_name: r.linked_from for r in renaming.plan(aaron, vfit)}
    assert got == {"vFitness - code.md": 0, "vFitness - spec.md": 1}
