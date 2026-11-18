"""Optional actual executable E2E: VJ_CLI=/path/to/vj uv run pytest -q this_file.

A test-only post_save fixture approves a synthetic device grant, never a human's
SSO/account. Token values are never logged or read from the CLI's credential file.
"""

import os
import subprocess
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.db.models.signals import post_save
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_device_grant_model

from apps.files import editing, services
from apps.files.models import File, SyncClock
from apps.files.storage import get_store
from apps.users.models import User


@pytest.mark.skipif(
    not os.environ.get("VJ_CLI"),
    reason="set VJ_CLI to run actual Rust CLI against Django",
)
@pytest.mark.django_db(transaction=True)
def test_actual_cli_device_login_refresh_byte_exact_pull_and_merge(
    live_server, settings, tmp_path
):
    settings.NATIVE_SYNC_ENABLED = True
    settings.NATIVE_SYNC_RESOURCE_URL = live_server.url + "/api/sync"
    SyncClock.objects.get_or_create(pk=1)
    user = User.objects.create_user("native-cli-e2e")
    call_command("register_native_client", verbosity=0)
    note = editing.create_note(user, "Plan.md", "A\nB\n")
    lst = services.create_list(user, "Groceries")
    services.edit_list(user, lst.file.id, [{"op": "add", "text": "Milk"}])

    def approve(sender, instance, created, **kwargs):
        if created:
            sender.objects.filter(pk=instance.pk).update(
                user=user, status=instance.AUTHORIZED
            )

    post_save.connect(approve, sender=get_device_grant_model(), weak=False)
    vault = tmp_path / "vault"
    args = [os.environ["VJ_CLI"], "--vault", str(vault), "--server", live_server.url]

    def cli(*command):
        p = subprocess.run(
            [*args, *command], capture_output=True, text=True, timeout=25
        )
        # Do not print stdout/stderr/headers on auth failure: even a regression
        # must not leak a token into test output.
        assert p.returncode == 0, f"CLI {command[0]} returned {p.returncode}"
        return p.stdout

    try:
        cli("login", "--name", "django-test", "--allow-file-storage")
    finally:
        post_save.disconnect(approve, sender=get_device_grant_model())
    cli("sync")
    assert (vault / "Notes" / "Plan.md").read_bytes() == b"A\nB\n"
    list_file = File.objects.get(pk=lst.file.id)
    assert (vault / "Lists" / "Groceries.list").read_bytes() == get_store().get(
        list_file.storage_key
    )
    # Expiry is local synthetic test data; the next command must rotate and replay.
    get_access_token_model().objects.filter(user=user).update(
        expires=timezone.now() - timedelta(seconds=1)
    )
    (vault / "Notes" / "Plan.md").write_bytes(b"local A\nB\n")
    editing.update_note(user, note.file.id, "A\nweb B\n", base_revision=1)
    cli("sync")
    expected = b"local A\nweb B\n"
    assert (vault / "Notes" / "Plan.md").read_bytes() == expected
    server = File.objects.get(pk=note.file.id)
    assert get_store().get(server.storage_key) == expected
    assert server.revision == 3
    text = (vault / "Lists" / "Groceries.list").read_text().replace("[ ] Milk", "[x] Milk")
    (vault / "Lists" / "Groceries.list").write_text(text)
    cli("sync")
    assert services.get_list(user, lst.file.id).doc.items[0].checked
    assert "Plan.md" in cli("search", "web")
    assert cli("conflicts").strip() == ""
    cli("status", "--scan")

    # Today's note made here and on the web before this device synced: the
    # server numbers the second, and the device isn't stuck on the clash.
    (vault / "Notes" / "2026-11-18.md").write_bytes(b"from the phone\n")
    web = editing.create_note(user, "2026-11-18.md", "from the web\n")
    cli("sync")
    assert (vault / "Notes" / "2026-11-18.md").read_bytes() == b"from the web\n"
    assert (vault / "Notes" / "2026-11-18 2.md").read_bytes() == b"from the phone\n"
    phone = File.objects.get(owner=user, name="2026-11-18 2.md")
    assert get_store().get(phone.storage_key) == b"from the phone\n"
    assert File.objects.get(pk=web.file.id).name == "2026-11-18.md"
