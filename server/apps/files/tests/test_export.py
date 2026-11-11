import io
import json
import tarfile

from django.core.management import call_command

from apps.files import services, sharing
from apps.users.models import User


def test_export_writes_every_files_current_revision(db, tmp_path):
    aaron = User.objects.create_user("aaron")
    avery = User.objects.create_user("avery")
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    groceries = services.create_list(aaron, "Groceries", folder=home)
    services.edit_list(aaron, groceries.file.id, [{"op": "add", "text": "Milk"}])
    art = services.create_list(avery, "Art supplies")

    out = tmp_path / "export.tar.gz"
    call_command("export_files", output=str(out), stderr=io.StringIO())

    with tarfile.open(out) as tar:
        names = sorted(tar.getnames())
        assert names == ["aaron/Household/Groceries.list", "avery/Art supplies.list", "manifest.json"]
        text = tar.extractfile("aaron/Household/Groceries.list").read().decode()
        manifest = json.load(tar.extractfile("manifest.json"))
    assert "- [ ] Milk ^" in text
    assert {(m["owner"], m["path"], m["revision"]) for m in manifest} == {
        ("aaron", "Household/Groceries.list", 2),
        ("avery", "Art supplies.list", 1),
    }

    services.delete_list(avery, art.file.id)
    later = tmp_path / "later.tar.gz"
    call_command("export_files", output=str(later), stderr=io.StringIO())
    with tarfile.open(later) as tar:
        assert sorted(tar.getnames()) == ["aaron/Household/Groceries.list", "manifest.json"]
