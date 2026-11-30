"""Tests for vJournal's unified Settings pages (General, Data, Recently deleted,
Connections with MCP/OAuth/SyncDevice revocation, Agents)."""

from datetime import timedelta
import uuid

import pytest
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, RefreshToken

from apps.files.models import SyncDevice
from apps.users.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture
def aaron():
    return User.objects.create_user(username="aaron", first_name="Aaron", email="aaron@example.com")


@pytest.fixture
def me(client, aaron):
    client.force_login(aaron)
    return client


def test_settings_general_renders_rail_and_pins(me, aaron):
    resp = me.get("/settings/")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'class="frame-settings-rail"' in body
    assert 'href="/settings/" aria-current="page"' in body
    assert "Home pins" in body
    assert "Pocket ID" in body

    # Unpinning today's note via /settings/ works identically to /pins/.
    resp = me.post("/settings/", {"op": "today"})
    assert resp.status_code == 302 and resp["Location"] == "/settings/"
    aaron.refresh_from_db()
    assert "today" not in aaron.pins


def test_settings_connections_shows_mcp_oauth_and_devices_and_revokes(me, aaron):
    other = User.objects.create_user(username="other")

    # Synced device + bound refresh token family
    dev_family = uuid.uuid4()
    native_app = Application.objects.create(
        name="vJournal Native",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
    )
    dev_access = AccessToken.objects.create(
        user=aaron,
        application=native_app,
        token="dev-access-token",
        expires=timezone.now() + timedelta(hours=1),
        scope="vjournal",
    )
    dev_refresh = RefreshToken.objects.create(
        user=aaron,
        application=native_app,
        token="dev-refresh-token",
        access_token=dev_access,
        token_family=dev_family,
    )
    device = SyncDevice.objects.create(user=aaron, name="Omarchy Workstation", token_family=dev_family)
    other_device = SyncDevice.objects.create(user=other, name="Other Laptop")

    # Connected MCP / OAuth app (separate from SyncDevice)
    mcp_app = Application.objects.create(
        name="Claude Desktop",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
    )
    mcp_access = AccessToken.objects.create(
        user=aaron,
        application=mcp_app,
        token="mcp-access-token",
        expires=timezone.now() + timedelta(hours=1),
        scope="vjournal",
    )
    mcp_refresh = RefreshToken.objects.create(
        user=aaron,
        application=mcp_app,
        token="mcp-refresh-token",
        access_token=mcp_access,
    )

    resp = me.get("/settings/connections/")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "/mcp" in body
    assert "Claude Desktop" in body
    assert "Omarchy Workstation" in body
    # Native device's refresh token shouldn't duplicate under Connected apps
    assert "vJournal Native" not in body
    assert "Other Laptop" not in body

    # Cannot revoke another user's device
    assert me.post(f"/settings/connections/devices/{other_device.id}/revoke/").status_code == 404

    # Revoke own synced device
    resp = me.post(f"/settings/connections/devices/{device.id}/revoke/")
    assert resp.status_code == 302
    device.refresh_from_db()
    assert device.is_revoked

    # Revoke connected OAuth app
    resp = me.post(f"/settings/connections/oauth/{mcp_app.id}/revoke/")
    assert resp.status_code == 302
    mcp_refresh.refresh_from_db()
    assert mcp_refresh.revoked is not None
    assert not AccessToken.objects.filter(pk=mcp_access.pk).exists()
