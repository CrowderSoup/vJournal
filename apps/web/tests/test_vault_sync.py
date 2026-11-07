"""Two-way sync: changes made in vJournal reach the vault, through
scripts/push_vault.py's own apply_actions, and nothing is lost when both
sides change a file."""

import json
import uuid

import pytest
from django.utils import timezone

from apps.files import editing, notes
from apps.files.models import File
from apps.files.services import Conflict
from apps.files.storage import get_store
from apps.users.models import ApiToken, User

from .test_vault_api import push, push_vault, write

DAY = timezone.localdate().isoformat()


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def token(aaron):
    return ApiToken.issue(aaron, "home-server")[1]


@pytest.fixture
def vault(tmp_path, client, token):
    root = tmp_path / "Notes"
    write(root, "Home.md", b"# Home\nSee [[Plan]].\n")
    write(root, "Projects/Plan.md", b"# Plan\n")
    write(root, "Projects/pic.png", b"\x89PNG")
    sync(client, token, root)
    return root


def sync(client, token, root, *, max_trash=25):
    """One run of scripts/push_vault.py: push, apply, acknowledge."""
    needed, report = push(client, token, root)
    done, problems = push_vault.apply_actions(root, report["actions"], max_trash=max_trash)
    if done:
        acked = client.post(
            "/api/vault/ack",
            json.dumps({"done": done}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        assert acked.status_code == 200, acked.content
        assert acked.json()["recorded"] == len(done)
    report["problems"] = problems
    return report


def assert_settled(client, token, root):
    """Another run finds nothing to do in either direction."""
    report = sync(client, token, root)
    assert report["actions"] == []
    assert (report["created"], report["updated"], report["deleted"], report["restored"]) == ([], [], [], [])


def note(owner, path):
    return next(f for f in File.objects.filter(owner=owner, deleted_at__isnull=True) if f.path == path)


def text(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def files_in(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# --- vJournal to the vault -----------------------------------------------------------


def test_an_edit_in_vjournal_reaches_the_vault(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "# Plan\nFrom my phone.\n", base_revision=plan.revision)

    report = sync(client, token, vault)
    assert report["sent_back"] == ["Projects/Plan.md"]
    assert (vault / "Projects/Plan.md").read_text() == "# Plan\nFrom my phone.\n"
    assert report["updated"] == []  # vJournal's own edit isn't imported back
    assert note(aaron, "Projects/Plan.md").revision == 2
    assert_settled(client, token, vault)


def test_an_append_reaches_the_vault(client, token, aaron, vault):
    editing.append_to_note(aaron, note(aaron, "Home.md").id, "- [ ] call mom")
    sync(client, token, vault)
    assert (vault / "Home.md").read_text() == "# Home\nSee [[Plan]].\n- [ ] call mom\n"
    assert_settled(client, token, vault)


def test_a_note_created_in_vjournal_is_written_not_swept(client, token, aaron, vault):
    created = editing.create_note(aaron, "Ideas/Garden", "# Garden\n")
    report = sync(client, token, vault)
    assert report["deleted"] == [] and report["sent_back"] == ["Ideas/Garden.md"]
    assert (vault / "Ideas/Garden.md").read_text() == "# Garden\n"
    created.file.refresh_from_db()
    assert created.file.deleted_at is None
    assert (created.file.vault_path, created.file.vault_sha256) == ("Ideas/Garden.md", notes.current_sha256(created.file))
    assert_settled(client, token, vault)


def test_a_move_in_vjournal_moves_it_in_the_vault(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.move_note(aaron, plan.id, "Archive/Old plan")
    (vault / "Projects/pic.png").unlink()  # so Projects/ ends up empty
    report = sync(client, token, vault)
    assert report["sent_back"] == ["Archive/Old plan.md"]
    assert files_in(vault) == ["Archive/Old plan.md", "Home.md"]
    assert not (vault / "Projects").exists()  # emptied, so removed
    assert File.objects.filter(owner=aaron, name="Old plan.md", deleted_at__isnull=True).count() == 1
    assert_settled(client, token, vault)


def test_a_delete_in_vjournal_moves_it_to_the_trash(client, token, aaron, vault):
    editing.delete_note(aaron, note(aaron, "Projects/Plan.md").id)
    report = sync(client, token, vault)
    assert report["trashed"] == ["Projects/Plan.md"]
    assert files_in(vault) == [".trash/Plan.md", "Home.md", "Projects/pic.png"]
    assert report["restored"] == []
    assert_settled(client, token, vault)


def test_the_trash_never_overwrites(client, token, aaron, vault):
    write(vault, ".trash/Plan.md", b"an older one")
    editing.delete_note(aaron, note(aaron, "Projects/Plan.md").id)
    sync(client, token, vault)
    assert (vault / ".trash/Plan.md").read_bytes() == b"an older one"
    assert (vault / ".trash/Plan 2.md").read_bytes() == b"# Plan\n"


def test_too_many_deletes_are_held_back(client, token, aaron, vault):
    editing.delete_note(aaron, note(aaron, "Projects/Plan.md").id)
    editing.delete_note(aaron, note(aaron, "Home.md").id)
    report = sync(client, token, vault, max_trash=1)
    assert "more than --max-trash 1" in report["problems"][0]
    assert (vault / "Home.md").exists() and (vault / "Projects/Plan.md").exists()
    # Not acknowledged, so it asks again next time.
    assert len(sync(client, token, vault, max_trash=1)["trashed"]) == 2


# --- both sides ----------------------------------------------------------------------


def test_an_edit_in_the_vault_still_comes_in(client, token, aaron, vault):
    write(vault, "Projects/Plan.md", b"# Plan\nFrom the laptop.\n")
    report = sync(client, token, vault)
    assert (report["updated"], report["actions"]) == (["Projects/Plan.md"], [])
    assert text(note(aaron, "Projects/Plan.md")) == "# Plan\nFrom the laptop.\n"
    assert_settled(client, token, vault)


def test_both_sides_edited_keeps_both(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "# Plan\nvJournal's\n", base_revision=plan.revision)
    write(vault, "Projects/Plan.md", b"# Plan\nthe vault's\n")

    report = sync(client, token, vault)
    copy = f"Projects/Plan (conflict {DAY}).md"
    assert report["conflicts"] == [copy]
    assert (vault / "Projects/Plan.md").read_text() == "# Plan\nvJournal's\n"
    assert (vault / copy).read_text() == "# Plan\nthe vault's\n"
    assert text(note(aaron, "Projects/Plan.md")) == "# Plan\nvJournal's\n"
    assert text(note(aaron, copy)) == "# Plan\nthe vault's\n"
    assert_settled(client, token, vault)


def test_the_same_edit_on_both_sides_is_no_conflict(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "# Plan v2\n", base_revision=plan.revision)
    write(vault, "Projects/Plan.md", b"# Plan v2\n")
    report = sync(client, token, vault)
    assert (report["actions"], report["conflicts"]) == ([], [])
    assert_settled(client, token, vault)


def test_conflict_copies_get_unique_names(client, token, aaron, vault):
    write(vault, f"Projects/Plan (conflict {DAY}).md", b"from earlier")
    sync(client, token, vault)
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "mine\n", base_revision=plan.revision)
    write(vault, "Projects/Plan.md", b"theirs\n")
    report = sync(client, token, vault)
    assert report["conflicts"] == [f"Projects/Plan (conflict {DAY} 2).md"]


def test_deleted_in_vjournal_but_edited_in_the_vault_comes_back(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.delete_note(aaron, plan.id)
    write(vault, "Projects/Plan.md", b"# Plan\nstill needed\n")
    report = sync(client, token, vault)
    assert (report["restored"], report["trashed"]) == (["Projects/Plan.md"], [])
    assert text(note(aaron, "Projects/Plan.md")) == "# Plan\nstill needed\n"
    assert note(aaron, "Projects/Plan.md").id == plan.id
    assert_settled(client, token, vault)


def test_deleted_in_the_vault_but_edited_in_vjournal_is_kept(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "# Plan\nkeep me\n", base_revision=plan.revision)
    (vault / "Projects/Plan.md").unlink()
    report = sync(client, token, vault)
    assert report["deleted"] == []
    assert (vault / "Projects/Plan.md").read_text() == "# Plan\nkeep me\n"
    assert_settled(client, token, vault)


def test_deleted_on_both_sides(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.delete_note(aaron, plan.id)
    (vault / "Projects/Plan.md").unlink()
    report = sync(client, token, vault)
    assert report["actions"] == []
    plan.refresh_from_db()
    assert plan.vault_path is None
    assert_settled(client, token, vault)


def test_created_on_both_sides_at_one_path(client, token, aaron, vault):
    editing.create_note(aaron, "Inbox", "from vJournal\n")
    write(vault, "Inbox.md", b"from the vault\n")
    report = sync(client, token, vault)
    assert report["conflicts"] == [f"Inbox (conflict {DAY}).md"]
    assert (vault / "Inbox.md").read_text() == "from vJournal\n"
    assert (vault / f"Inbox (conflict {DAY}).md").read_text() == "from the vault\n"
    assert_settled(client, token, vault)


def test_created_on_both_sides_with_the_same_text(client, token, aaron, vault):
    editing.create_note(aaron, "Inbox", "same\n")
    write(vault, "Inbox.md", b"same\n")
    report = sync(client, token, vault)
    assert (report["actions"], report["created"]) == ([], [])
    assert_settled(client, token, vault)


def test_moved_in_vjournal_onto_a_path_new_in_the_vault(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.move_note(aaron, plan.id, "Roadmap")
    write(vault, "Roadmap.md", b"a different roadmap\n")
    report = sync(client, token, vault)
    assert report["conflicts"] == [f"Roadmap (conflict {DAY}).md"]
    assert (vault / "Roadmap.md").read_text() == "# Plan\n"
    assert (vault / f"Roadmap (conflict {DAY}).md").read_text() == "a different roadmap\n"
    assert not (vault / "Projects/Plan.md").exists()
    assert_settled(client, token, vault)


def test_moved_in_vjournal_and_edited_in_the_vault(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.move_note(aaron, plan.id, "Roadmap")
    write(vault, "Projects/Plan.md", b"# Plan\nedited\n")
    sync(client, token, vault)
    # The vault's edit stays where it was, and comes in as a note of its own.
    assert (vault / "Roadmap.md").read_text() == "# Plan\n"
    assert (vault / "Projects/Plan.md").read_text() == "# Plan\nedited\n"
    sync(client, token, vault)
    assert text(note(aaron, "Projects/Plan.md")) == "# Plan\nedited\n"
    assert_settled(client, token, vault)


# --- safety --------------------------------------------------------------------------


def test_a_file_changed_after_the_scan_is_skipped(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "vJournal's\n", base_revision=plan.revision)
    needed, report = push(client, token, vault)
    write(vault, "Projects/Plan.md", b"typed just now\n")  # between the scan and the write
    done, problems = push_vault.apply_actions(vault, report["actions"], max_trash=25)
    assert done == [] and "changed here since the scan" in problems[0]
    assert (vault / "Projects/Plan.md").read_text() == "typed just now\n"
    # Next run, both sides have changed: a conflict, nothing lost.
    report = sync(client, token, vault)
    assert (vault / "Projects/Plan.md").read_text() == "vJournal's\n"
    assert (vault / report["conflicts"][0]).read_text() == "typed just now\n"


def test_an_unconfirmed_write_is_sent_again(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "v2\n", base_revision=plan.revision)
    push(client, token, vault)  # the answer is lost: nothing written, nothing confirmed
    report = sync(client, token, vault)
    assert report["sent_back"] == ["Projects/Plan.md"]
    assert (vault / "Projects/Plan.md").read_text() == "v2\n"
    assert_settled(client, token, vault)


def test_a_write_already_made_but_not_confirmed(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "v2\n", base_revision=plan.revision)
    _, report = push(client, token, vault)
    push_vault.apply_actions(vault, report["actions"], max_trash=25)  # written, never confirmed
    report = sync(client, token, vault)
    assert (report["actions"], report["conflicts"]) == ([], [])
    assert_settled(client, token, vault)


def test_dry_run_lists_actions_without_content(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "v2\n", base_revision=plan.revision)
    editing.create_note(aaron, "New", "x\n")
    _, report = push(client, token, vault, dry_run=True)
    assert sorted(a["path"] for a in report["actions"]) == ["New.md", "Projects/Plan.md"]
    assert all("content" not in a for a in report["actions"])
    assert note(aaron, "New.md").vault_path is None
    assert sorted(sync(client, token, vault)["sent_back"]) == ["New.md", "Projects/Plan.md"]


@pytest.mark.parametrize("path", ["../escape.md", "/etc/passwd", ".obsidian/app.json", "a//b.md", ""])
def test_the_script_refuses_paths_outside_the_vault(vault, path):
    action = {"op": "trash", "file_id": str(uuid.uuid4()), "path": path, "expect": None}
    done, problems = push_vault.apply_actions(vault, [action], max_trash=25)
    assert done == [] and "refusing path" in problems[0]


def test_ack_only_touches_your_own_files(client, token, aaron, vault):
    avery = User.objects.create_user("avery")
    theirs = editing.create_note(avery, "Private", "x\n").file
    mine = note(aaron, "Home.md")
    done = [
        {"file_id": str(theirs.id), "path": "Private.md", "sha256": "0" * 64},
        {"file_id": str(mine.id), "path": "../x.md", "sha256": "0" * 64},
        {"file_id": "not-a-uuid", "path": None},
        "junk",
    ]
    response = client.post(
        "/api/vault/ack", json.dumps({"done": done}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}"
    )
    assert response.json() == {"recorded": 0}
    theirs.refresh_from_db()
    assert theirs.vault_path is None


def test_ack_needs_a_token(client):
    assert client.post("/api/vault/ack", "{}", content_type="application/json").status_code == 401


def test_an_import_never_overwrites_a_newer_vjournal_edit(aaron):
    file = notes.create_file(aaron, None, "Plan.md", b"v1", author=aaron, ops=[])
    notes.write_file(file.id, b"v2", author=aaron, ops=[])
    with pytest.raises(Conflict):
        notes.write_file(file.id, b"from the vault", author=aaron, ops=[], base_revision=1)


def test_an_old_client_that_never_confirms_gets_one_conflict_copy(client, token, aaron, vault):
    plan = note(aaron, "Projects/Plan.md")
    editing.update_note(aaron, plan.id, "mine\n", base_revision=plan.revision)
    write(vault, "Projects/Plan.md", b"theirs\n")
    for _ in range(3):
        push(client, token, vault)  # actions ignored, nothing confirmed
    copies = [f.name for f in File.objects.filter(owner=aaron) if "(conflict" in f.name]
    assert copies == [f"Plan (conflict {DAY}).md"]
    report = sync(client, token, vault)
    assert report["conflicts"] == []
    assert (vault / f"Projects/Plan (conflict {DAY}).md").read_text() == "theirs\n"
    assert (vault / "Projects/Plan.md").read_text() == "mine\n"
    assert_settled(client, token, vault)
