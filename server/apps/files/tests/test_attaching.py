from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.files import attaching, editing, exif
from apps.files.models import File
from apps.files.storage import get_store
from apps.users.models import User

IMAGES = Path(__file__).parent / "images"
JPEG = (IMAGES / "gps.jpg").read_bytes()


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


def stored(file):
    return get_store().get(file.storage_key)


def test_a_photo_comes_in_without_its_location(aaron):
    file = attaching.add_file(aaron, "Beach.JPEG", JPEG)
    assert file.name == "Beach.jpg" and file.kind == File.Kind.ATTACHMENT
    assert stored(file) == exif.strip_location(JPEG) != JPEG
    assert attaching.add_file(aaron, "Beach.jpg", JPEG).name == "Beach 2.jpg"


def test_names_that_say_nothing_get_a_date(aaron):
    assert attaching.file_name("image.jpg").startswith("Photo 20")
    assert attaching.file_name("blob.pdf").startswith("File 20")
    assert attaching.file_name("What? A photo.png") == "What A photo.png"
    assert attaching.file_name("../../etc/x.png") == "x.png"


@pytest.mark.parametrize(
    "name,data,why",
    [
        ("a.heic", b"....ftypheic", "HEIC"),
        ("a.html", b"<html>", "images"),
        ("a.png", JPEG, "doesn't look like a PNG"),
        ("a.webp", b"RIFF\x00\x00\x00\x00WAVE", "doesn't look like a WEBP"),
        ("a.jpg", b"", "empty"),
        ("a.jpg", JPEG[:40], "damaged"),
    ],
)
def test_only_images_and_pdfs_it_can_read(aaron, name, data, why):
    with pytest.raises(ValidationError, match=why):
        attaching.add_file(aaron, name, data)


def test_too_big(aaron, monkeypatch):
    monkeypatch.setattr(attaching, "MAX_BYTES", 10)
    with pytest.raises(ValidationError, match="bigger than"):
        attaching.add_file(aaron, "a.pdf", b"%PDF-1.7 and more")


def test_attach_embeds_in_a_note_or_today(aaron):
    plan = editing.create_note(aaron, "Plan", "# Plan\n").file
    file, note = attaching.attach(aaron, "map.png", (IMAGES / "gps.png").read_bytes(), note=plan)
    assert note.id == plan.id
    assert stored(File.objects.get(pk=plan.id)).decode().endswith("![[map.png]]\n")
    file, today = attaching.attach(aaron, "doc.pdf", b"%PDF-1.7", today=True)
    assert "![[doc.pdf]]" in stored(today).decode()


def test_upload_from_the_editor_and_the_share_page(client, aaron):
    client.force_login(aaron)
    plan = editing.create_note(aaron, "Plan", "# Plan\n").file
    resp = client.post(
        "/files/new",
        {"files": [SimpleUploadedFile("a.jpg", JPEG), SimpleUploadedFile("b.txt", b"hi")], "note": str(plan.id)},
        headers={"X-Requested-With": "fetch"},
    )
    body = resp.json()
    assert resp.status_code == 200 and [f["embed"] for f in body["files"]] == ["![[a.jpg]]"]
    assert body["problems"] and body["problems"][0].startswith("b.txt:")
    assert "![[a.jpg]]" in stored(File.objects.get(pk=plan.id)).decode()
    # The share page: today's note, then shown there.
    resp = client.post("/files/new", {"files": [SimpleUploadedFile("c.png", (IMAGES / "gps.png").read_bytes())], "where": "today"})
    assert resp.status_code == 302 and resp["Location"].startswith("/n/")
    # Just the file: its page.
    resp = client.post("/files/new", {"files": [SimpleUploadedFile("d.webp", (IMAGES / "gps.webp").read_bytes())]})
    assert resp["Location"].startswith("/f/")
    assert client.post("/files/new", {}, headers={"X-Requested-With": "fetch"}).status_code == 400


def test_only_into_notes_you_can_edit(client, aaron, db):
    other = User.objects.create_user("avery")
    theirs = editing.create_note(other, "Theirs", "x").file
    client.force_login(aaron)
    resp = client.post("/files/new", {"files": [SimpleUploadedFile("a.jpg", JPEG)], "note": str(theirs.id)})
    assert resp.status_code == 404
    assert not File.objects.filter(owner=aaron, kind=File.Kind.ATTACHMENT).exists()
