import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import pytest
from django.core.management import call_command

from apps.files import services
from apps.files.models import File
from apps.files.storage import get_store
from apps.files.vault import import_vault
from apps.users.models import ApiToken, User

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "push_vault.py"
_spec = importlib.util.spec_from_file_location("push_vault", SCRIPT)
push_vault = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(push_vault)


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def token(aaron):
    return ApiToken.issue(aaron, "home-server")[1]


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Notes"
    for path, data in {
        "Home.md": b"# Home\nSee [[Plan]].\n",
        "Projects/Plan.md": b"# Plan\n",
        "Projects/pic.png": b"\x89PNG",
        ".obsidian/app.json": b"{}",
        "Groceries.list": b"nope",
    }.items():
        write(root, path, data)
    return root


def write(root, path, data):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(data)


def push(client, token, root, *, dry_run=False):
    """What scripts/push_vault.py does, against the test client."""
    manifest = push_vault.scan(root)
    auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    planned = client.post("/api/vault/plan", json.dumps(manifest), content_type="application/json", **auth)
    assert planned.status_code == 200, planned.content
    needed = planned.json()["needed"]
    body = push_vault.archive(root, manifest, needed)
    url = "/api/vault/push" + ("?dry_run=1" if dry_run else "")
    pushed = client.post(url, body, content_type="application/gzip", **auth)
    assert pushed.status_code == 200, pushed.content
    return needed, pushed.json()


def live_paths(owner):
    return sorted(f.path for f in File.objects.filter(owner=owner, deleted_at__isnull=True))


def test_a_first_push_imports_everything(client, aaron, token, vault):
    needed, report = push(client, token, vault)
    assert needed == ["Home.md", "Projects/Plan.md", "Projects/pic.png"]
    assert report["created"] == needed
    assert live_paths(aaron) == ["Home.md", "Projects/Plan.md", "Projects/pic.png"]
    home = File.objects.get(name="Home.md")
    assert get_store().get(home.storage_key) == b"# Home\nSee [[Plan]].\n"
    assert home.links_out.get().target.name == "Plan.md"
    assert home.updated_at.timestamp() == pytest.approx((vault / "Home.md").stat().st_mtime, abs=1e-3)


def test_a_second_push_sends_only_what_changed(client, aaron, token, vault):
    push(client, token, vault)
    write(vault, "Projects/Plan.md", b"# Plan v2\n")
    write(vault, "New.md", b"new")
    (vault / "Projects/pic.png").unlink()

    needed, report = push(client, token, vault)
    assert needed == ["New.md", "Projects/Plan.md"]
    assert (report["created"], report["updated"], report["deleted"]) == (
        ["New.md"],
        ["Projects/Plan.md"],
        ["Projects/pic.png"],
    )
    assert report["unchanged"] == 1
    assert File.objects.get(name="Plan.md").revision == 2

    needed, report = push(client, token, vault)
    assert needed == []
    assert report["summary"].startswith("created 0, updated 0, restored 0, unchanged 3")


def test_it_matches_import_notes(client, aaron, token, vault):
    """A push after a folder import finds nothing to do, and the reverse."""
    import_vault(vault, aaron)
    needed, report = push(client, token, vault)
    assert needed == [] and report["unchanged"] == 3
    assert import_vault(vault, aaron).unchanged == 3


def test_a_deleted_file_comes_back_with_its_history(client, aaron, token, vault):
    push(client, token, vault)
    data = (vault / "Home.md").read_bytes()
    (vault / "Home.md").unlink()
    push(client, token, vault)
    assert "Home.md" not in live_paths(aaron)
    write(vault, "Home.md", data)
    needed, report = push(client, token, vault)
    assert needed == ["Home.md"] and report["restored"] == ["Home.md"]
    assert File.objects.get(name="Home.md").revision == 1


def test_dry_run_changes_nothing(client, aaron, token, vault):
    needed, report = push(client, token, vault, dry_run=True)
    assert report["dry_run"] is True and report["created"] == needed
    assert File.objects.count() == 0


def test_an_empty_manifest_is_refused(client, aaron, token, vault, tmp_path):
    push(client, token, vault)
    empty = tmp_path / "empty"
    empty.mkdir()
    manifest = push_vault.scan(empty)
    response = client.post(
        "/api/vault/push",
        push_vault.archive(empty, manifest, []),
        content_type="application/gzip",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert response.status_code == 400
    assert "would mark 3 files deleted" in response.json()["error"]
    assert len(live_paths(aaron)) == 3


def test_a_changed_file_that_wasnt_uploaded_is_skipped_not_deleted(client, aaron, token, vault):
    push(client, token, vault)
    write(vault, "Projects/Plan.md", b"# Plan v2\n")
    manifest = push_vault.scan(vault)
    body = push_vault.archive(vault, manifest, [])  # says it changed, sends nothing
    report = client.post(
        "/api/vault/push", body, content_type="application/gzip", HTTP_AUTHORIZATION=f"Bearer {token}"
    ).json()
    assert report["skipped"] == [["Projects/Plan.md", "can't read it: No such file or directory"]]
    assert report["deleted"] == []
    assert File.objects.get(name="Plan.md").revision == 1


def test_an_upload_that_doesnt_match_its_hash_is_skipped(client, aaron, token, vault):
    manifest = push_vault.scan(vault)
    write(vault, "Home.md", b"tampered")
    body = push_vault.archive(vault, manifest, ["Home.md"])
    report = client.post(
        "/api/vault/push", body, content_type="application/gzip", HTTP_AUTHORIZATION=f"Bearer {token}"
    ).json()
    assert ["Home.md", "can't read it: upload doesn't match the manifest"] in report["skipped"]
    assert not File.objects.filter(name="Home.md").exists()


def test_paths_the_folder_import_would_skip_are_skipped(client, aaron, token):
    digest = "0" * 64
    manifest = {
        "files": {
            p: {"sha256": digest, "mtime": 0}
            for p in ["../escape.md", "/abs.md", ".obsidian/x.md", "a/.hidden.md", "Groceries.list", "a//b.md"]
        }
    }
    response = client.post(
        "/api/vault/plan", json.dumps(manifest), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}"
    )
    assert response.json() == {"needed": []}


def test_a_tar_that_escapes_is_refused(client, aaron, token, tmp_path):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in [("manifest.json", b'{"files": {}}'), ("../../evil.md", b"x")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    response = client.post(
        "/api/vault/push", out.getvalue(), content_type="application/gzip", HTTP_AUTHORIZATION=f"Bearer {token}"
    )
    assert response.status_code == 400


def test_lists_are_never_touched(client, aaron, token, vault):
    services.create_list(aaron, "Groceries")
    push(client, token, vault)
    assert File.objects.get(name="Groceries.list").deleted_at is None


@pytest.mark.parametrize("header", [None, "Bearer nope", "Bearer vj_nope", "Basic vj_x"])
def test_a_token_is_needed(client, aaron, header):
    extra = {"HTTP_AUTHORIZATION": header} if header else {}
    response = client.post("/api/vault/plan", "{}", content_type="application/json", **extra)
    assert response.status_code == 401


def test_a_revoked_or_deactivated_token_stops_working(client, aaron, token):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    body = json.dumps({"files": {}})
    assert client.post("/api/vault/plan", body, content_type="application/json", **auth).status_code == 200
    assert ApiToken.objects.get().last_used_at is not None
    aaron.is_active = False
    aaron.save()
    assert client.post("/api/vault/plan", body, content_type="application/json", **auth).status_code == 401
    aaron.is_active = True
    aaron.save()
    ApiToken.objects.all().delete()
    assert client.post("/api/vault/plan", body, content_type="application/json", **auth).status_code == 401


def test_get_is_not_allowed(client, token):
    assert client.get("/api/vault/plan", HTTP_AUTHORIZATION=f"Bearer {token}").status_code == 405


def test_tokens_are_stored_hashed_and_printed_once(aaron, capsys):
    call_command("create_api_token", "aaron", "--name", "laptop")
    token = capsys.readouterr().out.strip()
    assert token.startswith("vj_")
    row = ApiToken.objects.get(name="laptop")
    assert row.token_hash == ApiToken.hash(token) and token not in row.token_hash


def test_the_script_runs(tmp_path, vault):
    """scripts/push_vault.py's own scan, without a server."""
    os.symlink(vault / "Home.md", vault / "link.md")
    manifest = push_vault.scan(vault)
    assert sorted(manifest["files"]) == ["Home.md", "Projects/Plan.md", "Projects/pic.png"]
    assert ["link.md", "not a regular file"] in manifest["skipped"]
