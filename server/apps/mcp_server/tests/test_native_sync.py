"""A real MCP/PKCE call must land in the same native journal as web/API writes."""

import pytest

from apps.files.models import ChangeLog, SyncClock
from apps.users.models import User


def test_mcp_create_and_edit_publish_native_changes(
    transactional_db, settings, connect
):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)
    user = User.objects.create_user("native-mcp-test")
    mcp = connect(user)
    made = mcp.call("create_note", path="MCP.md", text="one")
    first = ChangeLog.objects.filter(user=user).latest("seq")
    assert first.metadata["id"] == made["id"]
    assert first.metadata["path"] == "Notes/MCP.md"
    mcp.call("update_note", note="MCP.md", text="two", base_revision=1)
    latest = ChangeLog.objects.filter(user=user).latest("seq")
    assert latest.seq > first.seq and latest.metadata["revision"] == 2
