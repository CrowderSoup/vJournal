import pytest
from django.core.exceptions import PermissionDenied

from apps.files import editing, item_notes, listfmt, notes, permissions, reading, services, sharing
from apps.files.models import File, Folder
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def trip(aaron):
    # An old unshared folder: item notes still live beside their list
    # until they become ordinary notes (vTodo #363).
    trips = Folder.objects.create(owner=aaron, name="Trips")
    state = services.create_list(aaron, "Camping trip")
    File.objects.filter(pk=state.file.pk).update(folder=trips)
    return services.edit_list(aaron, state.file.id, [{"op": "add", "text": "Tent", "section": "Gear"}])


def tent(state):
    return next(i for i in services.get_list(state.file.owner, state.file.id).doc.items if i.text == "Tent")


def text_of(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


# --- the file format ----------------------------------------------------------------


def test_an_items_note_is_a_wikilink_before_its_id():
    doc = listfmt.parse("---\ntype: list\ntitle: Trip\n---\n- [ ] Tent [[Trips/Camping trip/Tent]] ^a1b2c3\n")
    item = doc.items[0]
    assert (item.text, item.note) == ("Tent", "Trips/Camping trip/Tent")
    assert "- [ ] Tent [[Trips/Camping trip/Tent]] ^a1b2c3" in listfmt.serialize(doc)


def test_renaming_keeps_the_note_and_unlinking_drops_only_the_link():
    doc = listfmt.parse("---\ntype: list\ntitle: Trip\n---\n- [ ] Tent [[Tent|alias]] ^a1b2c3\n")
    listfmt.apply_op(doc, {"op": "rename", "id": "a1b2c3", "text": "Big tent"})
    assert doc.items[0].note == "Tent" and "- [ ] Big tent [[Tent]] ^a1b2c3" in listfmt.serialize(doc)
    listfmt.apply_op(doc, {"op": "set_note", "id": "a1b2c3", "note": ""})
    assert "- [ ] Big tent ^a1b2c3" in listfmt.serialize(doc)


def test_a_link_alone_is_the_items_text():
    doc = listfmt.parse("---\ntype: list\ntitle: Reading\n---\n- [ ] [[Dune]] ^a1b2c3\n")
    assert (doc.items[0].text, doc.items[0].note) == ("[[Dune]]", None)


@pytest.mark.parametrize("bad", ["a]]b", "x|y", "x#y", "line\nbreak"])
def test_a_note_path_cant_break_the_line(bad):
    doc = listfmt.parse("---\ntype: list\ntitle: T\n---\n- [ ] Tent ^a1b2c3\n")
    with pytest.raises(listfmt.ListFormatError):
        listfmt.apply_op(doc, {"op": "set_note", "id": "a1b2c3", "note": bad})


# --- making a note -------------------------------------------------------------


def test_the_first_note_makes_the_lists_notes_folder(aaron, trip):
    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    assert note.path == "Trips/Camping trip/Tent.md" and text_of(note) == ""
    assert note.folder.notes_for_id == trip.file.id
    assert tent(trip).note == "Trips/Camping trip/Tent"
    # Asking again opens the same note.
    assert item_notes.note_for_item(aaron, trip.file.id, tent(trip).id).id == note.id


def test_a_folder_that_already_has_the_name_is_left_alone(aaron, avery, trip):
    private = Folder.objects.create(owner=aaron, name="Camping trip", parent=trip.file.folder)
    secret = notes.create_file(aaron, private, "Packing for two.md", b"just us", ops=[])
    sharing.share(aaron, trip.file, "avery", "edit")

    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    assert note.folder.name == "Camping trip notes" and note.folder != private
    assert permissions.can_read(avery, note)
    assert not permissions.can_read(avery, secret)


def test_notes_are_named_after_the_item_and_never_overwrite(aaron, trip):
    state = services.edit_list(aaron, trip.file.id, [{"op": "add", "text": "Tent"}, {"op": "add", "text": "a/b: [c]?"}])
    first, second = [i for i in state.doc.items if i.text == "Tent"]
    one = item_notes.note_for_item(aaron, trip.file.id, first.id)
    two = item_notes.note_for_item(aaron, trip.file.id, second.id)
    odd = item_notes.note_for_item(aaron, trip.file.id, next(i.id for i in state.doc.items if i.text.startswith("a/")))
    assert (one.name, two.name, odd.name) == ("Tent.md", "Tent 2.md", "a b c.md")


def test_a_reader_cant_make_a_note(aaron, avery, trip):
    sharing.share(aaron, trip.file, "avery", "read")
    with pytest.raises(PermissionDenied):
        item_notes.note_for_item(avery, trip.file.id, tent(trip).id)
    assert not Folder.objects.filter(notes_for=trip.file).exists()


# --- notes go where the list goes ----------------------------------------------------


def test_an_editor_makes_a_note_the_owner_owns_and_both_can_edit(aaron, avery, trip):
    sharing.share(aaron, trip.file, "avery", "edit")
    note = item_notes.note_for_item(avery, trip.file.id, tent(trip).id)
    assert note.owner == aaron
    editing.append_to_note(avery, note.id, "Stakes are in the garage.")
    assert "garage" in text_of(note)
    paths = {e.path for e in sharing.visible_files(avery, kinds=(File.Kind.NOTE,))}
    assert "Shared/aaron/Tent.md" in paths  # through the list, not a shared folder


def test_a_reader_reads_the_notes_and_a_stranger_sees_nothing(aaron, avery, trip):
    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    stranger = User.objects.create_user("rosa")
    sharing.share(aaron, trip.file, "avery", "read")
    assert permissions.file_role(avery, note) == permissions.READ
    assert permissions.file_role(stranger, note) is None
    assert not sharing.visible_files(stranger, kinds=(File.Kind.NOTE,))


def test_unsharing_or_deleting_the_list_takes_the_notes_too(aaron, avery, trip):
    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    sharing.share(aaron, trip.file, "avery", "edit")
    services.delete_list(aaron, trip.file.id)
    assert not permissions.can_read(avery, note)
    services.restore_list(aaron, trip.file.id)
    assert permissions.can_edit(avery, note)
    sharing.unshare(aaron, trip.file, "avery")
    assert not permissions.can_read(avery, note)


def test_linking_an_item_to_someone_elses_note_shares_nothing(aaron, avery, trip):
    diary = editing.create_note(aaron, "Diary", "dear diary").file
    sharing.share(aaron, trip.file, "avery", "edit")
    services.edit_list(avery, trip.file.id, [{"op": "set_note", "id": tent(trip).id, "note": "Diary"}])
    assert not permissions.can_read(avery, diary)
    assert item_notes.notes_for_items(avery, trip.file, services.get_list(avery, trip.file.id).doc) == {}
    # The owner, who can open it, sees the link.
    assert item_notes.notes_for_items(aaron, trip.file, services.get_list(aaron, trip.file.id).doc)
    # And asking for the item's note makes a proper one rather than handing over the diary.
    note = item_notes.note_for_item(avery, trip.file.id, tent(trip).id)
    assert note.id != diary.id and note.folder.notes_for_id == trip.file.id


# --- showing them together -----------------------------------------------------------


def test_items_show_their_notes_first_words(aaron, trip):
    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    editing.update_note(aaron, note.id, "---\ntags: [gear]\n---\n# Tent\n\nThe green one, not the  orange.\n", base_revision=1)
    found = item_notes.notes_for_items(aaron, trip.file, services.get_list(aaron, trip.file.id).doc)
    assert found[tent(trip).id].snippet == "The green one, not the orange."


def test_a_note_knows_its_list_and_item(aaron, avery, trip):
    note = item_notes.note_for_item(aaron, trip.file.id, tent(trip).id)
    lst, item = item_notes.list_for_note(aaron, note)
    assert lst.id == trip.file.id and item.text == "Tent"
    assert item_notes.list_for_note(avery, note) is None
    assert reading.read_note(aaron, "Tent")["path"] == "Tent.md"
