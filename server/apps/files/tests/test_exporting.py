import io
import zipfile
from datetime import UTC, datetime

from django.core import signing
from django.urls import reverse

from apps.files import exporting, notes, services, sharing
from apps.files.models import File
from apps.users.models import User

IMPORT = [{"op": "import"}]


def unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def export(owner) -> dict[str, bytes]:
    out = io.BytesIO()
    exporting.write_zip(owner, out)
    return unzip(out.getvalue())


def test_export_holds_your_notes_lists_and_attachments_flat(db):
    aaron = User.objects.create_user("aaron")
    avery = User.objects.create_user("avery")
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    groceries = services.create_list(aaron, "Groceries", folder=home)
    services.edit_list(aaron, groceries.file.id, [{"op": "add", "text": "Milk"}])
    plan = b"---\ntags: [project]\n---\n# Plan\nSee [[Groceries]] and ![[map.png]]. #idea\n"
    notes.create_file(aaron, None, "Plan.md", plan, author=aaron, ops=IMPORT)
    notes.create_file(aaron, None, "map.png", b"\x89PNG", author=aaron, ops=IMPORT)
    gone = notes.create_file(aaron, None, "Gone.md", b"bye", author=aaron, ops=IMPORT)
    gone.soft_delete()
    gone.save(update_fields=["deleted_at"])
    # What Avery adds to Aaron's shared folder is Aaron's; Avery's own
    # files stay out, shared with Aaron or not.
    services.create_list(avery, "Chores", folder=home)
    art = services.create_list(avery, "Art supplies")
    sharing.share(avery, art.file, "aaron", "edit")
    notes.create_file(avery, None, "Diary.md", b"secret", author=avery, ops=IMPORT)

    files = export(aaron)

    assert sorted(files) == ["Chores.md", "Groceries.md", "Plan.md", "map.png"]
    assert files["Plan.md"] == plan
    assert files["map.png"] == b"\x89PNG"
    assert b"type: list" in files["Groceries.md"] and b"- [ ] Milk ^" in files["Groceries.md"]


def test_a_list_named_like_a_note_gets_a_number(db):
    aaron = User.objects.create_user("aaron")
    services.create_list(aaron, "Groceries")
    notes.create_file(aaron, None, "Groceries.md", b"# About groceries\n", author=aaron, ops=IMPORT)

    files = export(aaron)

    assert files["Groceries.md"] == b"# About groceries\n"
    assert b"type: list" in files["Groceries 2.md"]


def test_entries_keep_the_files_modified_time(db):
    aaron = User.objects.create_user("aaron")
    note = notes.create_file(aaron, None, "Old.md", b"old", author=aaron, ops=IMPORT)
    File.objects.filter(pk=note.pk).update(updated_at=datetime(2024, 3, 5, 6, 7, 8, tzinfo=UTC))
    out = io.BytesIO()
    exporting.write_zip(aaron, out)
    with zipfile.ZipFile(io.BytesIO(out.getvalue())) as zf:
        assert zf.getinfo("Old.md").date_time == (2024, 3, 5, 6, 7, 8)


def test_the_export_page_and_download(client, db):
    aaron = User.objects.create_user("aaron")
    notes.create_file(aaron, None, "Plan.md", b"# Plan\n", author=aaron, ops=IMPORT)
    assert client.get(reverse("export-download")).status_code == 302  # sign in first
    client.force_login(aaron)

    page = client.get(reverse("export"))
    assert page.status_code == 200
    assert b"1 note " in page.content

    resp = client.get(reverse("export-download"))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/zip"
    assert "vjournal-aaron-" in resp["Content-Disposition"]
    assert unzip(b"".join(resp.streaming_content)) == {"Plan.md": b"# Plan\n"}


def test_a_link_token_names_one_person_and_expires(client, db, monkeypatch):
    aaron = User.objects.create_user("aaron")
    token = exporting.link_token(aaron)
    assert exporting.owner_for_token(token) == aaron
    assert exporting.owner_for_token(token + "x") is None
    assert client.get(reverse("export-link", args=["nonsense"])).status_code == 404

    monkeypatch.setattr(exporting, "LINK_MAX_AGE", -1)
    assert exporting.owner_for_token(token) is None

    monkeypatch.setattr(exporting, "LINK_MAX_AGE", 3600)
    aaron.is_active = False
    aaron.save()
    assert exporting.owner_for_token(token) is None
    # A token signed for something else doesn't open an export.
    assert exporting.owner_for_token(signing.dumps({"u": aaron.pk})) is None
