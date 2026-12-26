"""Collections: CRUD, sections, prefix hiding, overlaps, sharing, and sync API."""

import json
import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import collections, editing, notes, permissions, services, sharing, tags
from apps.files.models import ChangeLog, Collection, File, SyncClock
from apps.files.syncjournal import sync_atomic
from apps.files.tests.test_syncapi import authenticated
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


def test_collection_sections_prefix_hiding_files_lists_and_overlaps(aaron):
    ov = editing.create_note(aaron, "vFitness overview", "# vFitness overview\nPulls workouts from Strava.\n#vfitness\n").file
    n_spec = editing.create_note(aaron, "vFitness - spec-ops", "Ops guide\n#vfitness/spec #cpu\n").file
    n_code = editing.create_note(aaron, "vFitness - code-layout", "Code layout\n#vfitness/code\n![[route.png]]\n").file
    n_general = editing.create_note(aaron, "vFitness - ideas", "Some idea\n#vfitness\n").file
    pic = notes.create_file(aaron, None, "route.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    pdf = notes.create_file(aaron, None, "strava-api.pdf", b"%PDF", author=aaron, ops=[{"op": "import"}])
    tags.add(pdf, ["vfitness/spec"])
    notes.resolve_links(aaron)

    lst = services.create_list(aaron, "vFitness launch checklist").file
    services.edit_list(aaron, lst.id, [{"op": "add", "text": "Ship"}, {"op": "add", "text": "Test"}])
    doc = services.get_list(aaron, lst.id).doc
    services.edit_list(aaron, lst.id, [{"op": "check", "id": doc.items[0].id}])
    tags.add(lst, ["vfitness"])

    vfit = collections.create_collection(
        aaron,
        tag="vfitness",
        name="vFitness",
        colour="teal",
        description="Specs and code.",
        overview_note=ov,
        hide_prefix="vFitness - ",
    )
    cpu = collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")

    entry = collections.resolve_collection(aaron, "vFitness")
    contents = collections.collection_contents(aaron, entry)

    assert contents.overview is not None
    assert contents.overview.file.pk == ov.pk
    assert "Strava" in contents.overview.excerpt

    section_map = {s.key: [n.display_title for n in s.items] for s in contents.sections}
    assert section_map == {"code": ["code-layout"], "spec": ["spec-ops"]}
    assert [n.display_title for n in contents.unsectioned] == ["ideas"]
    assert {f.name for f in contents.files} == {"route.png", "strava-api.pdf"}
    assert [(l.title, l.done, l.total) for l in contents.lists] == [("vFitness launch checklist", 1, 2)]

    # Overlap with CPU (n_spec has both #vfitness/spec and #cpu).
    assert len(contents.overlaps) == 1
    assert contents.overlaps[0].entry.collection.pk == cpu.pk
    assert contents.overlaps[0].both_count == 1
    both = collections.overlap_notes(contents, cpu, mode="both")
    only = collections.overlap_notes(contents, cpu, mode="only")
    assert [n.file.pk for n in both] == [n_spec.pk]
    assert {n.file.pk for n in only} == {ov.pk, n_code.pk, n_general.pk}


def test_shared_collection_grants_access_and_reconciles_sync_journal(aaron, avery):
    note = editing.create_note(aaron, "Family plan", "Hello #cpu/kids\n![[photo.png]]\n").file
    pic = notes.create_file(aaron, None, "photo.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    lst = services.create_list(aaron, "Chores").file
    tags.add(lst, ["cpu"])
    notes.resolve_links(aaron)

    cpu = collections.create_collection(aaron, tag="cpu", name="CPU", colour="copper")
    assert permissions.file_role(avery, note) is None
    assert permissions.file_role(avery, pic) is None
    assert permissions.file_role(avery, lst) is None

    # Sharing the collection grants access to matching note, embedded attachment, and tagged list.
    sharing.share(aaron, cpu, "avery", "edit")
    assert permissions.file_role(avery, note) == "edit"
    assert permissions.file_role(avery, pic) == "edit"
    assert permissions.file_role(avery, lst) == "edit"

    visible_ids = {e.file.pk for e in sharing.visible_files(avery, kinds=("note", "list", "attachment"))}
    assert {note.pk, pic.pk, lst.pk} <= visible_ids

    # ChangeLog got create events for avery.
    avery_logs = list(ChangeLog.objects.filter(user=avery, file_id__in=[note.pk, pic.pk, lst.pk]))
    assert {c.file_id for c in avery_logs} == {note.pk, pic.pk, lst.pk}
    assert all(c.op == "create" for c in avery_logs)

    # Removing the tag from the note revokes avery's access to the note and embedded photo.
    editing.update_note(aaron, note.id, "Now private\n", base_revision=1)
    assert permissions.file_role(avery, note) is None
    assert permissions.file_role(avery, pic) is None
    last_note_log = ChangeLog.objects.filter(user=avery, file_id=note.pk).order_by("-seq").first()
    assert last_note_log.metadata["role"] == "revoked"

    # Unsharing the collection revokes avery's access to the list.
    sharing.unshare(aaron, cpu, "avery")
    assert permissions.file_role(avery, lst) is None
    last_list_log = ChangeLog.objects.filter(user=avery, file_id=lst.pk).order_by("-seq").first()
    assert last_list_log.metadata["role"] == "revoked"


def test_newly_shared_collections_detection(aaron, avery):
    cpu = collections.create_collection(aaron, tag="cpu", name="CPU")
    vfit = collections.create_collection(aaron, tag="vfitness", name="vFitness")
    sharing.share(aaron, cpu, "avery", "edit")

    # Adding #vfitness (not shared) triggers nothing.
    assert collections.newly_shared_collections(aaron, set(), {"vfitness"}) == []
    # Adding #cpu/kids triggers CPU.
    triggered = collections.newly_shared_collections(aaron, {"vfitness"}, {"vfitness", "cpu/kids"})
    assert [c["id"] for c in triggered] == [str(cpu.pk)]
    # Already having #cpu and adding #cpu/money does not re-trigger.
    assert collections.newly_shared_collections(aaron, {"cpu"}, {"cpu", "cpu/money"}) == []


def test_collections_sync_api_crud_and_shares(aaron, avery):
    a_client = authenticated(aaron)
    z_client = authenticated(avery)

    # Create
    r = a_client.post(
        "/api/collections",
        data=json.dumps({"tag": "vfitness", "name": "vFitness", "colour": "teal", "description": "Fitness"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    created = r.json()
    cid = created["id"]
    assert created["name"] == "vFitness"
    assert created["tag_key"] == "vfitness"
    assert created["role"] == "owner"

    # Duplicate tag rejected
    r_dup = a_client.post(
        "/api/collections",
        data=json.dumps({"tag": "VFITNESS"}),
        content_type="application/json",
    )
    assert r_dup.status_code == 422

    # Update
    r_patch = a_client.patch(
        f"/api/collections/{cid}",
        data=json.dumps({"colour": "copper", "hide_prefix": "vFitness - "}),
        content_type="application/json",
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["colour"] == "copper"
    assert r_patch.json()["hide_prefix"] == "vFitness - "

    # Share with avery
    r_share = a_client.post(
        f"/api/collections/{cid}/shares",
        data=json.dumps({"username": "avery", "role": "read"}),
        content_type="application/json",
    )
    assert r_share.status_code == 200
    assert len(r_share.json()["shares"]) == 1

    # Avery sees it in GET /api/collections, read-only, cannot edit or delete
    r_z = z_client.get("/api/collections")
    assert r_z.status_code == 200
    assert [(c["id"], c["role"]) for c in r_z.json()["collections"]] == [(cid, "read")]
    assert z_client.patch(f"/api/collections/{cid}", data=json.dumps({"name": "Hack"}), content_type="application/json").status_code == 403
    assert z_client.delete(f"/api/collections/{cid}").status_code == 403

    # Unshare
    r_unshare = a_client.delete(f"/api/collections/{cid}/shares/avery")
    assert r_unshare.status_code == 200
    assert r_unshare.json()["shares"] == []
    assert z_client.get("/api/collections").json()["collections"] == []

    # Delete collection (leaves files intact)
    note = editing.create_note(aaron, "Keep me", "#vfitness\n").file
    r_del = a_client.delete(f"/api/collections/{cid}")
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True}
    assert not Collection.objects.filter(pk=cid).exists()
    assert not note.is_deleted


def test_sharing_a_list_via_sync_api(aaron, avery):
    a_client, z_client = authenticated(aaron), authenticated(avery)
    lst = services.create_list(aaron, "Groceries").file
    note = editing.create_note(aaron, "Plan", "").file
    url = f"/api/files/{lst.id}/shares"
    send = {"content_type": "application/json"}

    assert a_client.get(url).json() == {"shares": [], "people": []}
    # Not theirs to see or share until it's shared, nor after.
    assert z_client.get(url).status_code in (403, 404)

    shared = a_client.post(url, data=json.dumps({"username": "avery", "role": "read"}), **send)
    assert shared.status_code == 200
    assert shared.json() == {
        "shares": [{"username": "avery", "display_name": "avery", "role": "read"}],
        "people": ["avery"],
    }
    assert services.get_list(avery, lst.id)
    assert z_client.get(url).status_code == 403
    assert z_client.post(url, data=json.dumps({"username": "avery"}), **send).status_code == 403

    again = a_client.post(url, data=json.dumps({"username": "avery", "role": "edit"}), **send)
    assert [s["role"] for s in again.json()["shares"]] == ["edit"]
    assert a_client.post(url, data=json.dumps({"username": "nobody"}), **send).status_code == 422
    assert a_client.post(url, data=json.dumps({"username": "avery", "role": "boss"}), **send).status_code == 422
    assert a_client.get(f"/api/files/{note.id}/shares").status_code == 422

    assert z_client.delete(f"{url}/avery").status_code == 403
    assert a_client.delete(f"{url}/avery").json() == {"shares": [], "people": []}
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, lst.id)


def test_list_stored_tags_via_sync_api(aaron):
    a_client = authenticated(aaron)
    lst = services.create_list(aaron, "Launch").file
    r = a_client.patch(
        f"/api/files/{lst.id}/tags",
        data=json.dumps({"add": ["vFitness", "ops"]}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.json()["tags"] == ["ops", "vFitness"]
    r2 = a_client.patch(
        f"/api/files/{lst.id}/tags",
        data=json.dumps({"remove": ["ops"]}),
        content_type="application/json",
    )
    assert r2.status_code == 200
    assert r2.json()["tags"] == ["vFitness"]
