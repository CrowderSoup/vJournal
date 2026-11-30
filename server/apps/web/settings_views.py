"""Unified vJournal Web Settings views (Direction B rail: General, Data,
Recently deleted, Connections, Agents)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from apps.files import pins
from apps.files.models import SyncDevice

from .views import _pin_tiles


def _handle_pins_post(request, redirect_to: str):
    current = pins.keys(request.user)
    key, op = request.POST.get("key", ""), request.POST.get("op", "")
    if op == "today":
        if pins.TODAY in current:
            pins.unpin(request.user, pins.TODAY)
        else:
            pins.set_pins(request.user, [pins.TODAY, *current])
    elif op == "remove":
        pins.unpin(request.user, key)
    elif op in ("up", "down") and key in current:
        at = current.index(key)
        to = at - 1 if op == "up" else at + 1
        if 0 <= to < len(current):
            current[at], current[to] = current[to], current[at]
            pins.set_pins(request.user, current)
    return redirect(redirect_to)


@login_required
def settings_general(request):
    """Settings -> General: account summary, appearance, and Home pins."""
    if request.method == "POST":
        return _handle_pins_post(request, "settings")
    tiles = _pin_tiles(request.user)
    return render(
        request,
        "web/settings/general.html",
        {
            "settings_tab": "general",
            "tiles": tiles,
            "today_pinned": any(t["key"] == pins.TODAY for t in tiles),
        },
    )


def _active_oauth_apps(user, device_families: set):
    """Group active non-device OAuth refresh/access grants by application."""
    RefreshToken = get_refresh_token_model()
    AccessToken = get_access_token_model()

    apps_by_id: dict[int, dict] = {}
    device_access_ids: set[int] = set()
    refreshes = (
        RefreshToken.objects.filter(user=user, revoked__isnull=True)
        .select_related("application")
        .order_by("-updated")
    )
    for rt in refreshes:
        if rt.token_family and rt.token_family in device_families:
            if rt.access_token_id:
                device_access_ids.add(rt.access_token_id)
            continue
        if rt.application_id is None:
            continue
        entry = apps_by_id.setdefault(
            rt.application_id,
            {
                "id": rt.application_id,
                "name": rt.application.name or rt.application.client_id,
                "created": rt.created,
                "updated": rt.updated,
            },
        )
        if rt.updated and (entry["updated"] is None or rt.updated > entry["updated"]):
            entry["updated"] = rt.updated
        if rt.created and (entry["created"] is None or rt.created < entry["created"]):
            entry["created"] = rt.created

    # Also surface any active access-only tokens whose application isn't listed yet.
    tokens = (
        AccessToken.objects.filter(user=user, application__isnull=False)
        .select_related("application")
        .order_by("-updated")
    )
    for tok in tokens:
        if tok.id in device_access_ids or tok.application_id in apps_by_id:
            continue
        if tok.source_refresh_token_id:
            continue
        apps_by_id[tok.application_id] = {
            "id": tok.application_id,
            "name": tok.application.name or tok.application.client_id,
            "created": tok.created,
            "updated": tok.updated,
        }

    return sorted(apps_by_id.values(), key=lambda a: a["updated"] or a["created"], reverse=True)


@login_required
def settings_connections(request):
    """Settings -> Connections: MCP endpoint, connected OAuth apps, and synced devices."""
    devices = list(
        SyncDevice.objects.filter(user=request.user, revoked_at__isnull=True).order_by("-last_seen")
    )
    device_families = {d.token_family for d in devices if d.token_family is not None}
    oauth_apps = _active_oauth_apps(request.user, device_families)
    mcp_url = request.build_absolute_uri("/mcp")
    return render(
        request,
        "web/settings/connections.html",
        {
            "settings_tab": "connections",
            "mcp_url": mcp_url,
            "oauth_apps": oauth_apps,
            "devices": devices,
        },
    )


@login_required
@require_POST
def revoke_device(request, device_id):
    """Revoke a synced native device and invalidate its refresh-token family."""
    with transaction.atomic():
        device = get_object_or_404(
            SyncDevice.objects.select_for_update(),
            user=request.user,
            id=device_id,
        )
        if device.revoke():
            device.save(update_fields=["revoked_at"])
        family = device.token_family
        if family is not None:
            transaction.on_commit(
                lambda: get_refresh_token_model().revoke_family(family),
                robust=True,
            )
    messages.success(request, f"Revoked {device.name}.")
    return redirect("settings-connections")


@login_required
@require_POST
def revoke_oauth_app(request, app_id: int):
    """Revoke all OAuth tokens for a connected application."""
    RefreshToken = get_refresh_token_model()
    AccessToken = get_access_token_model()
    refreshes = list(
        RefreshToken.objects.filter(
            user=request.user, application_id=app_id, revoked__isnull=True
        ).select_related("application")
    )
    app_name = refreshes[0].application.name if refreshes and refreshes[0].application else "Connected app"
    for rt in refreshes:
        rt.revoke()
    deleted_access, _ = AccessToken.objects.filter(
        user=request.user, application_id=app_id
    ).delete()
    if refreshes or deleted_access:
        messages.success(request, f"Disconnected {app_name}.")
    return redirect("settings-connections")
