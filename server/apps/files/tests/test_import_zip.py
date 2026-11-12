import io
import zipfile

import pytest
from django.urls import reverse

from apps.files import exporting, importing, notes, services, uploads
from apps.files.importing import CantImport, import_zip
from apps.files.models import File, Tag
from apps.files.storage import get_store
from apps.users.models import User

IMPORT = [{"op": "import"}]


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


def make_zip(files: dict, **infos) -> io.BytesIO:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in files.items():
            zf.writestr(infos.get(name) or name, data)
    out.seek(0)
    return out


def export_bytes(owner) -> dict:
    out = io.BytesIO()
    exporting.write_zip(owner, out)
    with zipfile.ZipFile(io.BytesIO(out.getvalue())) as zf:
        return {i.filename: (zf.read(i), i.date_time) for i in zf.infolist()}


def test_round_trip_export_import_export(aaron, db):
    services.create_list(aaron, "Groceries")
    services.edit_list(aaron, File.objects.get(name="Groceries.list").id, [
        {"op": "add", "text": "Milk"},
        {"op": "add", "text": "Bananas", "section": "Produce"},
    ])
    notes.create_file(aaron, None, "Plan.md", b"---\ntags: [project]\n---\n# Plan\n[[Groceries]] ![[map.png]] #idea\n", author=aaron, ops=IMPORT)
    notes.create_file(aaron, None, "2026-11-10.md", b"# Tuesday\n", author=aaron, ops=IMPORT)
    notes.create_file(aaron, None, "Milk.md", b'---\nlist: "[[Groceries]]"\n---\nWhole milk.\n', author=aaron, ops=IMPORT)
    notes.create_file(aaron, None, "map.png", b"\x89PNG\r\n", author=aaron, ops=IMPORT)
    first = export_bytes(aaron)

    avery = User.objects.create_user("avery")
    out = io.BytesIO()
    exporting.write_zip(aaron, out)
    out.seek(0)
    report = import_zip(out, avery)

    assert (len(report.created), report.skipped, report.renamed) == (5, [], [])
    assert export_bytes(avery) == first
    assert File.objects.get(owner=avery, name="Groceries.list").kind == File.Kind.LIST
    # The item note found its list again.
    assert File.objects.get(owner=avery, name="Milk.md").item_list.name == "Groceries.list"
    # And a second import changes nothing.
    out.seek(0)
    again = import_zip(out, avery)
    assert (again.created, again.unchanged) == ([], 5)


def test_a_zipped_vault_is_imported_from_inside_its_folder(aaron):
    data = make_zip({
        "My Vault/Home.md": b"See [[Plan]].\n",
        "My Vault/Projects/Plan.md": b"# Plan\n",
        "My Vault/.obsidian/app.json": b"{}",
        "__MACOSX/My Vault/._Home.md": b"junk",
    })
    report = import_zip(data, aaron)

    assert sorted(report.created) == ["Home.md", "Projects/Plan.md"]
    plan = File.objects.get(owner=aaron, name="Plan.md")
    assert plan.folder is None  # folders become tags
    assert Tag.objects.filter(file=plan, name="projects").exists()
    assert not File.objects.filter(owner=aaron, name__in=["app.json", "._Home.md"]).exists()


def test_paths_that_escape_and_oversized_files_are_skipped(aaron, monkeypatch):
    monkeypatch.setattr(importing, "MAX_FILE_BYTES", 10)
    data = make_zip({"../evil.md": b"x", "/abs.md": b"x", "ok.md": b"fine", "big.md": b"x" * 11})
    report = import_zip(data, aaron)

    assert report.created == ["ok.md"]
    assert {p for p, _ in report.skipped} == {"../evil.md", "/abs.md", "big.md"}


def test_too_much_unpacked_is_refused_before_writing(aaron, monkeypatch):
    monkeypatch.setattr(importing, "MAX_ZIP_BYTES", 100)
    with pytest.raises(CantImport, match="more than"):
        import_zip(make_zip({"a.md": b"x" * 60, "b.md": b"x" * 60}), aaron)
    monkeypatch.setattr(importing, "MAX_ZIP_FILES", 1)
    with pytest.raises(CantImport, match="holds 2 files"):
        import_zip(make_zip({"a.md": b"x", "b.md": b"x"}), aaron)
    assert not File.objects.filter(owner=aaron).exists()


def test_not_a_zip(aaron):
    with pytest.raises(CantImport, match="isn't a zip"):
        import_zip(io.BytesIO(b"hello"), aaron)


def test_preview_then_import_on_the_web(client, aaron, settings, tmp_path):
    settings.UPLOAD_HOLD_DIR = str(tmp_path / "held")
    client.force_login(aaron)
    assert client.get(reverse("import")).status_code == 200

    upload = make_zip({"Vault/Plan.md": b"# Plan\n", "Vault/Groceries.list": b"---\ntype: list\ntitle: Groceries\n---\n"})
    upload.name = "vault.zip"
    page = client.post(reverse("import"), {"zip": upload})
    assert page.status_code == 200
    assert b"2 new files" in page.content
    assert not File.objects.filter(owner=aaron).exists()  # a preview writes nothing
    token = page.context["token"]

    # Someone else can't use the token.
    avery = User.objects.create_user("avery")
    assert uploads.path_for(avery, token) is None

    done = client.post(reverse("import-confirm"), {"token": token})
    assert done.status_code == 302
    assert sorted(File.objects.filter(owner=aaron).values_list("name", flat=True)) == ["Groceries.list", "Plan.md"]
    # The upload is gone, so confirming twice does nothing.
    assert uploads.path_for(aaron, token) is None
    again = client.post(reverse("import-confirm"), {"token": token}, follow=True)
    assert b"expired" in again.content


def test_a_bad_upload_says_why(client, aaron, settings, tmp_path):
    settings.UPLOAD_HOLD_DIR = str(tmp_path / "held")
    client.force_login(aaron)
    bad = io.BytesIO(b"not a zip")
    bad.name = "notes.zip"
    page = client.post(reverse("import"), {"zip": bad})
    assert page.status_code == 400
    assert b"isn&#x27;t a zip" in page.content
    assert list((tmp_path / "held").iterdir()) == []
