import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.files import editing, memory, notes, services, sharing
from apps.files.models import ChangeLog, File, Folder, SyncClock, Tag
from apps.files.paths import PathNotFound
from apps.files.services import Conflict
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def text_of(file_id) -> str:
    file = File.objects.get(pk=file_id)
    return get_store().get(file.storage_key).decode()


# --- remember -----------------------------------------------------------------------


def test_remember_creates_a_visible_note_tagged_agent_memory(aaron):
    state = memory.remember(aaron, "Coffee preferences", "Light roast pour-over, oat milk.", tags=["preferences"])
    assert state.created is True
    assert state.changed is True
    assert state.path == "Coffee preferences.md"
    assert state.title == "Coffee preferences"
    assert state.revision == 1
    assert state.tags == ["agent-memory", "preferences"]
    assert text_of(state.file.id) == (
        "---\ntags:\n  - agent-memory\n  - preferences\n---\nLight roast pour-over, oat milk.\n"
    )
    assert state.file.revisions.get().ops == [memory.REMEMBER_OP]


def test_remember_upserts_existing_note_by_appending_and_adding_tag(aaron):
    existing = editing.create_note(aaron, "Home server", "# Home server\nRuns on a NUC. #homelab\n")

    updated = memory.remember(aaron, "Home server", "Uses Tailscale for remote access.", heading="Networking")
    assert updated.created is False
    assert updated.changed is True
    assert updated.file.id == existing.file.id
    assert updated.revision == 2
    assert set(updated.tags) == {"agent-memory", "homelab"}
    assert text_of(existing.file.id) == (
        "---\ntags:\n  - agent-memory\n---\n"
        "# Home server\nRuns on a NUC. #homelab\n\n## Networking\nUses Tailscale for remote access.\n"
    )


def test_remember_promotes_existing_note_with_empty_text_and_is_idempotent(aaron):
    existing = editing.create_note(aaron, "Deploy checklist", "Run pytest first.\n")

    promoted = memory.remember(aaron, "Deploy checklist")
    assert promoted.created is False
    assert promoted.changed is True
    assert promoted.revision == 2
    assert promoted.tags == ["agent-memory"]
    assert text_of(existing.file.id) == "---\ntags:\n  - agent-memory\n---\nRun pytest first.\n"

    again = memory.remember(aaron, "Deploy checklist")
    assert again.created is False
    assert again.changed is False
    assert again.revision == 2


def test_remember_replace_overwrites_body_and_keeps_memory_tag(aaron):
    first = memory.remember(aaron, "Editor", "Uses VS Code.", tags=["tools"])
    second = memory.remember(aaron, "Editor", "Switched to Neovim.", replace=True, base_revision=1)
    assert second.created is False
    assert second.changed is True
    assert second.revision == 2
    assert second.tags == ["agent-memory"]
    assert text_of(first.file.id) == "---\ntags:\n  - agent-memory\n---\nSwitched to Neovim.\n"

    with pytest.raises(Conflict) as exc:
        memory.remember(aaron, "Editor", "Stale", replace=True, base_revision=1)
    assert exc.value.current_revision == 2


def test_remember_respects_nested_agent_memory_subtag(aaron):
    state = memory.remember(aaron, "Drinks", "Oat milk cortado.", tags=["#agent-memory/preferences"])
    assert state.tags == ["agent-memory/preferences"]

    # Appending later keeps the nested subtag without duplicating bare agent-memory.
    updated = memory.remember(aaron, "Drinks", "No sugar.")
    assert updated.tags == ["agent-memory/preferences"]
    assert "No sugar." in text_of(state.file.id)


def test_remember_creates_under_heading_and_supports_frontmatter_in_text(aaron):
    state = memory.remember(aaron, "Trips", "- Bring adapters", heading="Packing")
    assert text_of(state.file.id) == "---\ntags:\n  - agent-memory\n---\n## Packing\n- Bring adapters\n"

    fm = memory.remember(aaron, "Profile", "---\ntitle: About Aaron\n---\nLives in Colorado.\n")
    assert fm.title == "About Aaron"
    assert text_of(fm.file.id) == "---\ntitle: About Aaron\ntags:\n  - agent-memory\n---\nLives in Colorado.\n"


def test_remember_by_id_and_wikilink(aaron):
    first = memory.remember(aaron, "Pet", "Dog named Nova.")
    by_id = memory.remember(aaron, str(first.file.id), "Loves tennis balls.")
    assert by_id.file.id == first.file.id and by_id.revision == 2
    by_link = memory.remember(aaron, "[[Pet]]", "Born in 2022.")
    assert by_link.file.id == first.file.id and by_link.revision == 3
    assert "Born in 2022." in text_of(first.file.id)


def test_remember_validation_errors(aaron):
    with pytest.raises(ValidationError, match="Provide text when creating"):
        memory.remember(aaron, "Empty new")
    with pytest.raises(ValidationError, match="heading or replace"):
        memory.remember(aaron, "Both", "hi", heading="H", replace=True)
    with pytest.raises(ValidationError, match="Provide text when replace"):
        memory.remember(aaron, "Empty replace", "", replace=True)
    with pytest.raises(ValidationError, match="under that heading"):
        memory.remember(aaron, "Empty heading", "", heading="H")
    with pytest.raises(ValidationError, match="isn't a tag"):
        memory.remember(aaron, "Bad tag", "hi", tags=["two words"])
    with pytest.raises(ValidationError, match="Folders are only for sharing"):
        memory.remember(aaron, "Work/Prefs", "hi")
    with pytest.raises(PathNotFound):
        memory.remember(aaron, "Missing", "hi", base_revision=1)
    with pytest.raises(PathNotFound):
        memory.remember(aaron, "00000000-0000-0000-0000-000000000000", "hi")


def test_remember_with_shared_folders_and_isolation(aaron, avery):
    folder = Folder.objects.create(owner=aaron, name="Household")
    sharing.share(aaron, folder, "avery", "read")
    memory.remember(aaron, "Shared/aaron/Household/Wi-Fi", "Network: HomeNet")

    # Plain topic "Wi-Fi" creates avery's own note rather than colliding with aaron's shared one.
    own = memory.remember(avery, "Wi-Fi", "My hotspot")
    assert own.created is True and own.file.owner == avery and own.path == "Wi-Fi.md"

    # Read-only shared note refuses edits and creations.
    with pytest.raises(PermissionDenied):
        memory.remember(avery, "Shared/aaron/Household/Wi-Fi", "Guest: 1234")
    with pytest.raises(PermissionDenied):
        memory.remember(avery, "Shared/aaron/Household/Router", "192.168.1.1")

    # Upgrading to edit lets avery upsert both existing and new shared memories.
    sharing.share(aaron, folder, "avery", "edit")
    edited = memory.remember(avery, "Shared/aaron/Household/Wi-Fi", "Guest: 1234")
    assert edited.created is False and edited.file.owner == aaron
    created = memory.remember(avery, "Shared/aaron/Household/Router", "192.168.1.1")
    assert created.created is True and created.file.owner == aaron
    assert created.path == "Shared/aaron/Household/Router.md"


# --- recall -------------------------------------------------------------------------


def test_recall_returns_only_agent_memory_notes_with_full_text(aaron, avery):
    memory.remember(aaron, "Coffee", "Light roast pour-over.", tags=["preferences"])
    # Any note tagged #agent-memory (or nested) counts, even created via ordinary note APIs.
    editing.create_note(aaron, "Work style", "# Work style\nPrefers async updates.\n#agent-memory/work\n")
    editing.create_note(aaron, "Ordinary note", "Not a memory.\n#preferences\n")
    services.create_list(aaron, "Groceries")
    notes.create_file(aaron, None, "photo.png", b"\x89PNG", author=aaron, ops=[{"op": "import"}])
    memory.remember(avery, "Avery secret", "Private to avery.")

    all_memories = memory.recall(aaron)
    assert {m.hit.entry.path for m in all_memories} == {"Coffee.md", "Work style.md"}
    by_path = {m.hit.entry.path: m for m in all_memories}
    assert "Light roast pour-over." in by_path["Coffee.md"].text
    assert "Prefers async updates." in by_path["Work style.md"].text

    # Extra tag filter narrows within agent memories.
    prefs = memory.recall(aaron, tags=["preferences"])
    assert [m.hit.entry.path for m in prefs] == ["Coffee.md"]
    work = memory.recall(aaron, tags=["agent-memory/work"])
    assert [m.hit.entry.path for m in work] == ["Work style.md"]

    # Query filter (on SQLite matches file name; on Postgres full-text + semantic).
    coffee = memory.recall(aaron, query="Coffee")
    assert [m.hit.entry.path for m in coffee] == ["Coffee.md"]


def test_recall_sees_shared_memories_and_respects_limit(aaron, avery):
    folder = Folder.objects.create(owner=aaron, name="Household")
    sharing.share(aaron, folder, "avery", "read")
    memory.remember(aaron, "Shared/aaron/Household/Pets", "Feed Nova at 6pm.")
    for i in range(6):
        memory.remember(avery, f"Memo {i}", f"Body {i}")

    default = memory.recall(avery)
    assert len(default) == memory.DEFAULT_RECALL_LIMIT

    all_of_them = memory.recall(avery, limit=50)
    assert len(all_of_them) == 7
    shared = next(m for m in all_of_them if m.hit.entry.path == "Shared/aaron/Household/Pets.md")
    assert shared.hit.entry.role == "read" and "Feed Nova at 6pm." in shared.text


# --- forget -------------------------------------------------------------------------


def test_forget_removes_memory_tags_from_frontmatter_and_body_keeping_note(aaron):
    editing.create_note(
        aaron,
        "Mixed",
        "---\ntags:\n  - agent-memory\n  - keep\n---\nRemember this #agent-memory/sub and #also-keep.\n",
    )

    res = memory.forget(aaron, "Mixed")
    assert res["deleted"] is False
    assert res["changed"] is True
    assert res["tags"] == ["also-keep", "keep"]
    assert memory.recall(aaron) == []
    body = text_of(res["id"])
    assert "agent-memory" not in body
    assert "#also-keep" in body and "keep" in body

    # Calling forget again changes nothing and writes no new revision.
    again = memory.forget(aaron, "Mixed")
    assert again["changed"] is False and again["revision"] == res["revision"]


def test_forget_delete_soft_deletes_and_enforces_permissions(aaron, avery):
    folder = Folder.objects.create(owner=aaron, name="Team")
    sharing.share(aaron, folder, "avery", "read")
    made = memory.remember(aaron, "Shared/aaron/Team/Standup", "9am daily.")

    with pytest.raises(PermissionDenied):
        memory.forget(avery, "Shared/aaron/Team/Standup")

    sharing.share(aaron, folder, "avery", "edit")
    with pytest.raises(PermissionDenied, match="only the owner"):
        memory.forget(avery, "Shared/aaron/Team/Standup", delete=True)

    # Editor can untag, owner can soft-delete and restore.
    untagged = memory.forget(avery, "Shared/aaron/Team/Standup")
    assert untagged["changed"] is True and untagged["deleted"] is False

    deleted = memory.forget(aaron, str(made.file.id), delete=True)
    assert deleted["deleted"] is True and deleted["changed"] is True
    assert not File.objects.filter(pk=made.file.id, deleted_at__isnull=True).exists()
    editing.restore_note(aaron, made.file.id)
    assert File.objects.filter(pk=made.file.id, deleted_at__isnull=True).exists()


def test_remember_and_forget_publish_to_native_sync_journal(aaron, settings):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)
    made = memory.remember(aaron, "Sync memory", "Hello sync.")
    first = ChangeLog.objects.filter(user=aaron).latest("seq")
    assert first.metadata["id"] == str(made.file.id)

    memory.forget(aaron, "Sync memory")
    second = ChangeLog.objects.filter(user=aaron).latest("seq")
    assert second.seq > first.seq and second.metadata["revision"] == 2
