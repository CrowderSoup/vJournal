import base64
import json
import uuid
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_device_grant_model,
)

from apps.files import editing, notes, services
from apps.files.models import (
    ChangeLog,
    File,
    Folder,
    Share,
    SyncClock,
    SyncDevice,
    SyncFileState,
)
from apps.files.storage import get_store, revision_key
from apps.users.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings, db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def owner():
    return User.objects.create_user("native-owner")


@pytest.fixture
def reader():
    return User.objects.create_user("native-reader")


def authenticated(user, *, scope="vjournal", audience=None):
    token = "synthetic-native-test-" + uuid.uuid4().hex
    app = get_application_model().objects.create(
        name="test", client_type="public", authorization_grant_type="authorization-code"
    )
    get_access_token_model().objects.create(
        user=user,
        application=app,
        token=token,
        expires=timezone.now() + timedelta(hours=1),
        scope=scope,
        resource=[] if audience is None else [audience],
    )
    return Client(headers={"Authorization": "Bearer " + token})


def write(
    c, id, path="Notes/N.md", text="one", revision=0, version=0, kind="note", restore=False
):
    data = text if isinstance(text, bytes) else text.encode()
    return c.put(
        f"/api/files/{id}",
        json.dumps(
            {
                "path": path,
                "kind": kind,
                "content": base64.b64encode(data).decode(),
                "restore": restore,
            }
        ),
        content_type="application/json",
        headers={"If-Match": f'"{revision}"', "X-VJ-Version": str(version)},
    )


def test_oauth_scope_audience_expiry_and_opt_in(owner, settings):
    assert Client().get("/api/sync/changes").status_code == 401
    assert (
        authenticated(owner, scope="unrelated").get("/api/sync/changes").status_code
        == 401
    )
    assert (
        authenticated(owner, audience="https://elsewhere.invalid/mcp")
        .get("/api/sync/changes")
        .status_code
        == 401
    )
    c = authenticated(owner)
    assert c.get("/api/sync/changes").status_code == 200
    get_access_token_model().objects.filter(user=owner).update(
        expires=timezone.now() - timedelta(seconds=1)
    )
    assert c.get("/api/sync/changes").status_code == 401
    settings.NATIVE_SYNC_ENABLED = False
    assert c.get("/api/sync/snapshot").status_code == 503


def test_create_exact_bytes_immutable_revision_and_conflict(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    raw = b"---\r\ntitle: Exact\r\n---\r\nhello [[N]] #tag\r\n"
    response = write(c, id, text=raw)
    assert response.status_code == 200
    doc = response.json()
    v = doc["meta"]["version"]
    assert doc["meta"]["role"] == "owner" and v > 0
    assert base64.b64decode(doc["content"]) == raw
    file = File.objects.get(id=id)
    assert get_store().get(revision_key(id, 1)) == raw
    updated = write(c, id, text="two", revision=1, version=v)
    assert updated.status_code == 200 and updated.json()["meta"]["revision"] == 2
    conflict = write(c, id, text="stale", revision=1, version=v)
    assert conflict.status_code == 409 and conflict.json() == updated.json()
    assert (
        base64.b64decode(c.get(f"/api/files/{id}/revisions/1").json()["content"]) == raw
    )
    assert c.get(f"/api/files/{id}/revisions/900").status_code == 404
    assert (
        c.put(f"/api/files/{id}", "{}", content_type="application/json").status_code
        == 428
    )


def test_metadata_cas_stops_stale_move_delete_and_noop_keeps_revision(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    doc = write(c, id).json()
    v = doc["meta"]["version"]
    noop = write(c, id, revision=1, version=v).json()
    assert noop["meta"]["revision"] == 1 and noop["meta"]["version"] == v
    moved = write(c, id, path="Notes/New.md", revision=1, version=v).json()
    assert moved["meta"]["revision"] == 1 and moved["meta"]["version"] > v
    assert write(c, id, revision=1, version=v).status_code == 409
    stale = c.delete(
        f"/api/files/{id}", headers={"If-Match": '"1"', "X-VJ-Version": str(v)}
    )
    assert stale.status_code == 409 and not stale.json()["meta"]["deleted"]
    deleted = c.delete(
        f"/api/files/{id}",
        headers={"If-Match": '"1"', "X-VJ-Version": str(moved["meta"]["version"])},
    )
    assert deleted.status_code == 200 and deleted.json()["meta"]["revision"] == 1
    assert deleted.json()["meta"]["deleted"]
    dv = deleted.json()["meta"]["version"]
    assert write(c, id, path="Notes/New.md", revision=1, version=dv).status_code == 410
    restored = write(c, id, path="Notes/New.md", revision=1, version=dv, restore=True)
    assert restored.status_code == 200 and not restored.json()["meta"]["deleted"]
    assert restored.json()["meta"]["revision"] == 1


def test_changes_pagination_invisible_gaps_and_bootstrap(owner, reader, settings):
    settings.NATIVE_SYNC_ENABLED = False
    editing.create_note(owner, "Before.md", "before enable")
    editing.create_note(reader, "Invisible.md", "not shared")
    settings.NATIVE_SYNC_ENABLED = True
    # Files written while sync was off are caught up by the deploy-time command,
    # not by every API request.
    call_command("reconcile_native_sync", verbosity=0)
    c = authenticated(owner)
    first = c.get("/api/sync/changes?cursor=0&limit=1").json()
    assert (
        len(first["changes"]) == 1
        and first["changes"][0]["file"]["path"] == "Notes/Before.md"
    )
    assert not first["has_more"]
    assert first["cursor"] == SyncClock.objects.get(pk=1).watermark
    assert first["cursor"] > first["changes"][0]["seq"]  # other principal's later seq
    editing.create_note(owner, "Second.md", "second")
    editing.create_note(owner, "Third.md", "third")
    page = c.get(f"/api/sync/changes?cursor={first['cursor']}&limit=1").json()
    assert page["has_more"] and len(page["changes"]) == 1
    final = c.get(f"/api/sync/changes?cursor={page['cursor']}&limit=1").json()
    assert not final["has_more"] and final["cursor"] > page["cursor"]
    assert c.get("/api/sync/changes?cursor=999999").status_code == 400
    assert c.get("/api/sync/changes?limit=0").status_code == 400


def test_read_edit_roles_shared_paths_and_revoke_snapshot(owner, reader):
    n = editing.create_note(owner, "N.md", "secret")
    share = Share.objects.create(file=n.file, user=reader, role="read")
    c = authenticated(reader)
    snap = c.get("/api/sync/snapshot").json()
    m = snap["files"][0]
    assert m["path"] == "Shared/native-owner/N.md" and m["role"] == "read"
    assert (
        write(
            c, n.file.id, path=m["path"], revision=1, version=m["version"]
        ).status_code
        == 403
    )
    share.role = "edit"
    share.save()
    meta = c.get(f"/api/files/{n.file.id}").json()["meta"]
    updated = write(
        c,
        n.file.id,
        path=meta["path"],
        text="shared edit",
        revision=1,
        version=meta["version"],
    )
    assert updated.status_code == 200 and updated.json()["meta"]["role"] == "edit"
    assert (
        c.delete(
            f"/api/files/{n.file.id}",
            headers={
                "If-Match": '"2"',
                "X-VJ-Version": str(updated.json()["meta"]["version"]),
            },
        ).status_code
        == 403
    )
    share.delete()
    assert c.get(f"/api/files/{n.file.id}/revisions/1").status_code == 403
    snap = c.get("/api/sync/snapshot").json()
    assert snap["files"][0]["role"] == "revoked"
    assert c.get(f"/api/files/{uuid.uuid4()}").status_code == 404


def test_lists_follow_real_grammar_assign_ids_and_preserve_existing_bytes(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    raw = b"---\r\ntype: list\r\ntitle: T\r\n---\r\n- [X] Tent [[Trips/Plan|alias]] ^existinglongid\r\n"
    doc = write(c, id, path="Lists/T.list", kind="list", text=raw)
    assert doc.status_code == 200 and base64.b64decode(doc.json()["content"]) == raw
    assigned = write(
        c,
        uuid.uuid4(),
        path="Lists/Draft.list",
        kind="list",
        text="---\ntype: list\ntitle: Draft\n---\n- [ ] Missing\n",
    )
    assert assigned.status_code == 200
    body = base64.b64decode(assigned.json()["content"]).decode()
    assert len(body.rstrip().split("^")[-1]) == 6
    assert (
        write(
            c,
            uuid.uuid4(),
            path="Lists/Bad.list",
            kind="list",
            text="---\ntitle: Missing type\n---\n",
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "path",
    [
        "../escape.md",
        "/absolute.md",
        "a\\b.md",
        ".vj/private.md",
        "CON.md",
        "Bad?.md",
        "Empty//N.md",
    ],
)
def test_portable_paths_rejected(owner, path):
    assert write(authenticated(owner), uuid.uuid4(), path=path).status_code == 422


def test_case_nfc_collision_and_device_ownership(owner, reader):
    c = authenticated(owner)
    assert write(c, uuid.uuid4(), path="Notes/Café.md").status_code == 200
    # A name the owner already uses (ignoring case and Unicode form) gets a
    # number, and the response says where it went.
    second = write(c, uuid.uuid4(), path="Notes/CAFE\u0301.md")
    assert second.status_code == 200 and second.json()["meta"]["path"] == "Notes/CAFÉ 2.md"
    d = c.post(
        "/api/devices", json.dumps({"name": "laptop"}), content_type="application/json"
    ).json()
    assert authenticated(reader).delete(f"/api/devices/{d['id']}").status_code == 404
    assert c.delete(f"/api/devices/{d['id']}").status_code == 200


def test_real_dot_device_grant_and_refresh(owner, settings):
    call_command("register_native_client", verbosity=0)
    browser = Client()

    def form(path, data):
        return browser.post(
            path, urlencode(data), content_type="application/x-www-form-urlencoded"
        )

    response = form(
        "/o/device-authorization/", {"client_id": "vj-cli", "scope": "vjournal"}
    )
    assert response.status_code == 200, (
        response.json().get("error"),
        response.json().get("error_description"),
    )
    code = response.json()
    get_device_grant_model().objects.filter(device_code=code["device_code"]).update(
        last_checked=timezone.now() - timedelta(seconds=10)
    )
    pending = form(
        "/o/token/",
        {
            "client_id": "vj-cli",
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": code["device_code"],
        },
    )
    assert (
        pending.status_code == 400
        and pending.json()["error"] == "authorization_pending"
    )
    grant = get_device_grant_model().objects.get(device_code=code["device_code"])
    grant.user = owner
    grant.status = grant.AUTHORIZED
    grant.save()
    # Test authorization changes only this synthetic test grant; no user session/SSO is used.
    approved = form(
        "/o/token/",
        {
            "client_id": "vj-cli",
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": code["device_code"],
        },
    )
    assert approved.status_code == 200
    first = approved.json()
    replay = form(
        "/o/token/",
        {
            "client_id": "vj-cli",
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": code["device_code"],
        },
    )
    assert replay.status_code == 400
    auth = Client(headers={"Authorization": "Bearer " + first["access_token"]})
    assert auth.get("/api/sync/changes").status_code == 200
    refreshed = form(
        "/o/token/",
        {
            "client_id": "vj-cli",
            "grant_type": "refresh_token",
            "refresh_token": first["refresh_token"],
        },
    )
    assert refreshed.status_code == 200
    second = refreshed.json()
    # Refresh tokens don't rotate (apps/accounts/oauth.py): the same one comes
    # back, and the access token it replaced stops working.
    assert second["refresh_token"] == first["refresh_token"]
    assert auth.get("/api/sync/changes").status_code == 401
    assert (
        Client(headers={"Authorization": "Bearer " + second["access_token"]})
        .get("/api/sync/changes")
        .status_code
        == 200
    )
    # So a retry, say after a lost response, refreshes again instead of
    # revoking the device's tokens.
    retried = form(
        "/o/token/",
        {
            "client_id": "vj-cli",
            "grant_type": "refresh_token",
            "refresh_token": first["refresh_token"],
        },
    )
    assert retried.status_code == 200
    assert (
        Client(headers={"Authorization": "Bearer " + retried.json()["access_token"]})
        .get("/api/sync/changes")
        .status_code
        == 200
    )


@pytest.mark.parametrize("state", ["wrong-client", "expired", "inactive-user"])
def test_device_grants_are_client_bound_expire_and_require_active_user(owner, state):
    call_command("register_native_client", verbosity=0)
    c = Client()
    response = c.post(
        "/o/device-authorization/",
        urlencode({"client_id": "vj-cli", "scope": "vjournal"}),
        content_type="application/x-www-form-urlencoded",
    )
    assert response.status_code == 200
    code = response.json()["device_code"]
    grant = get_device_grant_model().objects.get(device_code=code)
    grant.status = grant.AUTHORIZED
    grant.user = owner
    grant.save()
    client_id = "vj-cli"
    if state == "wrong-client":
        client_id = "another-native-client"
        call_command("register_native_client", client_id=client_id, verbosity=0)
    elif state == "expired":
        get_device_grant_model().objects.filter(pk=grant.pk).update(
            expires=timezone.now() - timedelta(seconds=1)
        )
    else:
        owner.is_active = False
        owner.save()
    result = c.post(
        "/o/token/",
        urlencode(
            {
                "client_id": client_id,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": code,
            }
        ),
        content_type="application/x-www-form-urlencoded",
    )
    assert result.status_code == 400
    assert "access_token" not in result.json()


def test_retired_uuid_cannot_overwrite_immutable_storage(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    assert write(c, id, text="original bytes").status_code == 200
    File.objects.get(pk=id).delete()
    assert write(c, id, text="replacement bytes").status_code == 422
    assert get_store().get(revision_key(id, 1)) == b"original bytes"


@pytest.mark.django_db(transaction=True)
def test_sse_wakes_on_your_change_and_not_on_someone_elses(owner, reader, monkeypatch):
    """The stream waits for an event, not a timer: another person's edit
    doesn't nudge this device, and your own does at once."""
    import asyncio

    from asgiref.sync import sync_to_async

    from apps.files import syncapi
    from apps.files.models import ChangeLog

    editing.create_note(owner, "Before.md", "x")
    cursor = ChangeLog.objects.filter(user=owner).order_by("-seq").values_list("seq", flat=True).first()
    c = authenticated(owner)
    response = c.get("/api/sync/stream", headers={"Last-Event-ID": str(cursor)})
    # Far longer than the test may take: a nudge has to come from the event.
    monkeypatch.setattr(syncapi, "CHECK_SECONDS", 30)

    async def consume():
        iterator = response.streaming_content
        pending = asyncio.ensure_future(anext(iterator))
        await asyncio.sleep(0.2)
        await sync_to_async(editing.create_note)(reader, "Theirs.md", "y")
        done, _ = await asyncio.wait({pending}, timeout=0.5)
        assert not done, "someone else's note nudged this device"
        await sync_to_async(editing.create_note)(owner, "Mine.md", "z")
        data = await asyncio.wait_for(pending, timeout=2)
        assert b"event: change" in data
        await iterator.aclose()

    asyncio.run(consume())


@pytest.mark.django_db(transaction=True)
def test_sse_nudge_and_midstream_oauth_revocation(owner, monkeypatch):
    import asyncio
    from asgiref.sync import sync_to_async
    from apps.files import syncapi

    c = authenticated(owner)
    editing.create_note(owner, "SSE.md", "change")
    response = c.get("/api/sync/stream", headers={"Last-Event-ID": "0"})
    assert response.status_code == 200 and response.is_async

    # The stream checks between wake-ups; don't wait the real intervals.
    monkeypatch.setattr(syncapi, "CHECK_SECONDS", 0.01)
    monkeypatch.setattr(syncapi, "TOKEN_CHECK_SECONDS", 0)

    async def consume():
        iterator = response.streaming_content
        data = await anext(iterator)
        assert b"event: change" in data
        await sync_to_async(
            lambda: get_access_token_model().objects.filter(user=owner).delete()
        )()
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
        await iterator.aclose()

    asyncio.run(consume())


@pytest.mark.django_db(transaction=True)
def test_sse_checks_change_feed_without_relooking_up_the_token(owner, monkeypatch):
    """Between token checks a wake-up is one change-feed read: opening the
    stream looked the token up, and it isn't looked up again until
    TOKEN_CHECK_SECONDS have passed."""
    import asyncio

    from apps.files import syncapi

    c = authenticated(owner)
    editing.create_note(owner, "SSE.md", "change")
    lookups = []
    real = syncapi.oauth_user
    monkeypatch.setattr(syncapi, "oauth_user", lambda request: lookups.append(1) or real(request))
    response = c.get("/api/sync/stream", headers={"Last-Event-ID": "0"})
    assert response.status_code == 200
    opened = len(lookups)
    monkeypatch.setattr(syncapi, "CHECK_SECONDS", 0.01)

    async def consume():
        iterator = response.streaming_content
        assert b"event: change" in await anext(iterator)
        for _ in range(3):
            assert await anext(iterator) == b": keepalive\n\n"
        await iterator.aclose()

    asyncio.run(consume())
    assert len(lookups) == opened


@pytest.mark.django_db(transaction=True)
def test_sse_releases_db_connection_before_streaming(owner, monkeypatch):
    from apps.files import syncapi

    closed = []
    real_close = syncapi.close_old_connections

    def spy_close():
        closed.append(True)
        real_close()

    monkeypatch.setattr(syncapi, "close_old_connections", spy_close)
    c = authenticated(owner)
    response = c.get("/api/sync/stream", headers={"Last-Event-ID": "0"})
    assert response.status_code == 200
    assert closed, "stream() should release its auth DB connection before returning StreamingHttpResponse"
    import asyncio

    asyncio.run(response.streaming_content.aclose())
    response.close()


def test_uninitialized_legacy_row_is_not_a_native_document(owner):
    c = authenticated(owner)
    file = File.objects.create(owner=owner, name="Pending.md", kind=File.Kind.NOTE)
    assert c.get(f"/api/files/{file.id}").status_code == 404
    assert write(c, file.id, path="Notes/Pending.md").status_code == 404
    assert (
        c.delete(
            f"/api/files/{file.id}", headers={"If-Match": '"0"', "X-VJ-Version": "0"}
        ).status_code
        == 404
    )


def test_snapshot_titles_and_historical_titles_are_content_specific(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    first = write(c, id, text="---\ntitle: Actual titleword\n---\nbody").json()
    assert first["meta"]["title"] == "Actual titleword"
    next = write(
        c,
        id,
        revision=1,
        version=first["meta"]["version"],
        text="---\ntitle: New titleword\n---\nbody",
    ).json()
    assert next["meta"]["title"] == "New titleword"
    assert (
        c.get(f"/api/files/{id}/revisions/1").json()["meta"]["title"]
        == "Actual titleword"
    )
    assert c.get("/api/sync/snapshot").json()["files"][0]["title"] == "New titleword"


def test_list_title_and_bounded_note_title(owner):
    c = authenticated(owner)
    list_id = uuid.uuid4()
    response = write(
        c,
        list_id,
        path="Lists/L.list",
        kind="list",
        text="---\ntype: list\ntitle: Groceries\n---\n- [ ] Milk ^abc123\n",
    )
    assert response.status_code == 200
    assert response.json()["meta"]["title"] == "Groceries"
    response = write(c, uuid.uuid4(), text="---\ntitle: " + "日" * 250 + "\n---\n")
    assert len(response.json()["meta"]["title"]) == 200


def ack_device(c, device, cursor, bases, folders=None):
    return c.post(
        f"/api/devices/{device}/ack",
        json.dumps({"cursor": cursor, "bases": bases, "folders": folders}),
        content_type="application/json",
    )


def test_device_ack_pins_folders_and_monotonic_cursors(owner):
    c = authenticated(owner)
    id = uuid.uuid4()
    doc = write(c, id).json()
    device = c.post(
        "/api/devices", json.dumps({"name": "laptop"}), content_type="application/json"
    ).json()["id"]
    assert c.get(f"/api/devices/{device}").json()["folders"] is None
    pins = [{"id": str(id), "revision": 1}]
    response = ack_device(
        c, device, doc["meta"]["version"], pins, ["Notes/", "notes", "Cafe\u0301"]
    )
    assert response.status_code == 200
    state = response.json()
    assert state["bases"] == pins and state["folders"] == ["Café", "Notes"]
    assert ack_device(c, device, 0, pins).status_code == 409
    assert ack_device(c, device, state["ack_seq"] + 1, pins).status_code == 400
    assert ack_device(c, device, state["ack_seq"], pins, []).json()["folders"] == []
    assert c.get(f"/api/devices/{device}").json()["ack_seq"] == state["ack_seq"]


def test_ack_rejects_unknown_unavailable_duplicate_and_unseen_pins(owner, reader):
    c = authenticated(owner)
    own = editing.create_note(owner, "Own.md", "own")
    unseen = editing.create_note(reader, "Other.md", "private")
    device = c.post(
        "/api/devices", json.dumps({"name": "laptop"}), content_type="application/json"
    ).json()["id"]
    cursor = c.get("/api/sync/snapshot").json()["cursor"]
    for bases in [
        [{"id": str(uuid.uuid4()), "revision": 1}],
        [{"id": str(own.file.id), "revision": 99}],
        [{"id": str(unseen.file.id), "revision": 1}],
        [{"id": str(own.file.id), "revision": 1}] * 2,
        [{"id": str(own.file.id), "revision": True}],
    ]:
        assert ack_device(c, device, cursor, bases).status_code == 422
    assert c.get(f"/api/devices/{device}").json()["ack_seq"] == 0


def test_device_ack_is_user_owned_and_registry_revocation_is_enforced(owner, reader):
    c = authenticated(owner)
    device = c.post(
        "/api/devices", json.dumps({"name": "laptop"}), content_type="application/json"
    ).json()["id"]
    stranger = authenticated(reader)
    assert stranger.get(f"/api/devices/{device}").status_code == 404
    assert ack_device(stranger, device, 0, []).status_code == 404
    assert stranger.delete(f"/api/devices/{device}").status_code == 404
    assert c.delete(f"/api/devices/{device}").status_code == 200
    assert c.get(f"/api/devices/{device}").json()["revoked"]
    assert ack_device(c, device, 0, []).status_code == 403
    assert (
        c.get("/api/sync/snapshot").status_code == 200
    )  # a synthetic token has no refresh family, so revocation stays registry-only


def device_tokens(owner):
    """Run the real DOT device grant for owner; returns the token response."""
    call_command("register_native_client", verbosity=0)
    browser = Client()

    def form(data):
        return browser.post(
            "/o/token/" if "grant_type" in data else "/o/device-authorization/",
            urlencode(data),
            content_type="application/x-www-form-urlencoded",
        )

    code = form({"client_id": "vj-cli", "scope": "vjournal"}).json()
    grant = get_device_grant_model().objects.get(device_code=code["device_code"])
    grant.user, grant.status = owner, grant.AUTHORIZED
    grant.save()
    tokens = form(
        {
            "client_id": "vj-cli",
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": code["device_code"],
        }
    ).json()

    def refresh(refresh_token):
        return form(
            {
                "client_id": "vj-cli",
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            }
        )

    return tokens, refresh


def bearer(access_token):
    return Client(headers={"Authorization": "Bearer " + access_token})


def register(client, name):
    return client.post(
        "/api/devices", json.dumps({"name": name}), content_type="application/json"
    ).json()["id"]


@pytest.mark.django_db(transaction=True)
def test_revoking_a_device_ends_its_token_family_and_only_its(owner):
    lost, refresh = device_tokens(owner)
    kept, _ = device_tokens(owner)
    lost_device = register(bearer(lost["access_token"]), "lost laptop")
    register(bearer(kept["access_token"]), "phone")
    # A refresh keeps the family, so the binding survives it.
    rotated = refresh(lost["refresh_token"]).json()
    assert bearer(rotated["access_token"]).get("/api/sync/changes").status_code == 200

    phone = bearer(kept["access_token"])
    assert phone.delete(f"/api/devices/{lost_device}").status_code == 200

    assert bearer(rotated["access_token"]).get("/api/sync/changes").status_code == 401
    assert bearer(lost["access_token"]).get("/api/sync/changes").status_code == 401
    assert refresh(rotated["refresh_token"]).status_code == 400
    assert phone.get("/api/sync/changes").status_code == 200


def test_registry_revocation_alone_rejects_the_bound_family(owner):
    tokens, refresh = device_tokens(owner)
    device = register(bearer(tokens["access_token"]), "laptop")
    SyncDevice.objects.filter(pk=device).update(revoked_at=timezone.now())
    assert bearer(tokens["access_token"]).get("/api/sync/changes").status_code == 401
    # A refresh still mints a token in the family, which is rejected too.
    again = refresh(tokens["refresh_token"]).json()
    assert bearer(again["access_token"]).get("/api/sync/changes").status_code == 401


def test_ack_validation_does_not_accept_fake_empty_bases_or_invalid_folders(owner):
    c = authenticated(owner)
    device = c.post(
        "/api/devices", json.dumps({"name": "laptop"}), content_type="application/json"
    ).json()["id"]
    assert ack_device(c, device, 0, None).status_code == 422
    for folders in ["Notes", ["../bad"], [True]]:
        assert ack_device(c, device, 0, [], folders).status_code == 422
    assert ack_device(c, device, True, []).status_code == 400


# --- the native layout: Notes/, Lists/, Shared/<owner>/ ------------------------------


def meta_of(response):
    assert response.status_code == 200, response.content
    return response.json()["meta"]


@pytest.mark.parametrize(
    "path, kind",
    [
        ("Projects/N.md", "note"),  # no root
        ("Notes/Sub/N.md", "note"),  # Notes/ has no folders
        ("Lists/N.md", "note"),  # a note in Lists/
        ("Notes/L.list", "list"),  # a list in Notes/
        ("Lists/Sub/L.list", "list"),
        ("Shared/native-owner/N.md", "note"),  # no folder to go in
        ("Shared/native-owner/Nope/N.md", "note"),  # no such shared folder
        ("N.md", "note"),
    ],
)
def test_paths_follow_the_layout(owner, path, kind):
    text = "---\ntype: list\ntitle: L\n---\n" if kind == "list" else "one"
    assert write(authenticated(owner), uuid.uuid4(), path=path, kind=kind, text=text).status_code == 422
    assert not File.objects.exists()


def test_attachments_go_in_notes(owner):
    meta = meta_of(write(authenticated(owner), uuid.uuid4(), path="Notes/photo.png", kind="attachment", text=b"\x89PNG"))
    assert meta["path"] == "Notes/photo.png"
    assert File.objects.get().folder is None


def test_files_in_an_unshared_folder_show_flat(owner):
    old = Folder.objects.create(owner=owner, parent=Folder.objects.create(owner=owner, name="Projects"), name="Old")
    note = editing.NoteState(file=notes.create_file(owner, old, "Plan.md", b"one", ops=[]), path="", text="one")
    c = authenticated(owner)
    image = c.get(f"/api/files/{note.file.id}").json()["meta"]
    assert image["path"] == "Notes/Plan.md"
    # Writing it back at the same path leaves it where it is.
    meta = meta_of(write(c, note.file.id, path="Notes/Plan.md", text="two", revision=1, version=image["version"]))
    assert (meta["path"], meta["revision"]) == ("Notes/Plan.md", 2)
    assert File.objects.get(pk=note.file.id).folder.name == "Old"


def test_shared_folders_are_under_shared_for_everyone(owner, reader):
    folder = Folder.objects.create(owner=owner, name="Home")  # an old unshared folder
    household = Folder.objects.create(owner=owner, name="Household", parent=folder)
    Share.objects.create(folder=household, user=reader, role="edit")
    note = editing.create_note(owner, "Shared/native-owner/Household/Sub/Chores.md", "one")
    lst = services.create_list(owner, "Groceries").file
    Share.objects.create(file=lst, user=reader, role="read")

    def path(user, file):
        return authenticated(user).get(f"/api/files/{file.id}").json()["meta"]["path"]

    # The path starts at the shared folder; Home isn't shared and doesn't show.
    assert path(owner, note.file) == "Shared/native-owner/Household/Sub/Chores.md"
    assert path(reader, note.file) == "Shared/native-owner/Household/Sub/Chores.md"
    # A file shared on its own stays where its owner keeps it.
    assert path(owner, lst) == "Lists/Groceries.list"
    assert path(reader, lst) == "Shared/native-owner/Groceries.list"


def test_moving_into_and_out_of_a_shared_folder(owner, reader):
    household = Folder.objects.create(owner=owner, name="Household")
    Share.objects.create(folder=household, user=reader, role="read")
    c = authenticated(owner)
    id = uuid.uuid4()
    meta = meta_of(write(c, id, path="Notes/Chores.md"))
    meta = meta_of(write(c, id, path="Shared/native-owner/household/Rooms/Chores.md", revision=1, version=meta["version"]))
    assert meta["path"] == "Shared/native-owner/Household/Rooms/Chores.md"
    file = File.objects.get(pk=id)
    assert (file.folder.name, file.folder.parent) == ("Rooms", household)
    meta = meta_of(write(c, id, path="Notes/Chores.md", revision=1, version=meta["version"]))
    assert meta["path"] == "Notes/Chores.md"
    assert File.objects.get(pk=id).folder is None


def test_editors_add_inside_a_shared_folder_and_readers_cant(owner, reader):
    editor = User.objects.create_user("native-editor")
    household = Folder.objects.create(owner=owner, name="Household")
    Share.objects.create(folder=household, user=editor, role="edit")
    Share.objects.create(folder=household, user=reader, role="read")
    meta = meta_of(write(authenticated(editor), uuid.uuid4(), path="Shared/native-owner/Household/New/N.md"))
    assert meta["path"] == "Shared/native-owner/Household/New/N.md"
    assert File.objects.get().owner == owner
    assert write(authenticated(reader), uuid.uuid4(), path="Shared/native-owner/Household/R.md").status_code == 403
    # Someone else's unshared folder looks like nothing.
    Folder.objects.create(owner=owner, name="Private")
    assert write(authenticated(editor), uuid.uuid4(), path="Shared/native-owner/Private/N.md").status_code == 403


def test_renaming_a_list_keeps_the_notes_on_its_items(owner):
    from apps.files import item_notes, listfmt

    state = services.create_list(owner, "Camping")
    state = services.edit_list(owner, state.file.id, [{"op": "add", "text": "Tent"}])
    note = item_notes.note_for_item(owner, state.file.id, state.doc.items[0].id)
    c = authenticated(owner)
    image = c.get(f"/api/files/{state.file.id}").json()["meta"]
    raw = listfmt.serialize(services.get_list(owner, state.file.id).doc)
    meta = meta_of(
        write(c, state.file.id, path="Lists/Beach.list", kind="list", text=raw,
              revision=image["revision"], version=image["version"])
    )
    assert meta["path"] == "Lists/Beach.list"
    note.refresh_from_db()
    assert get_store().get(note.storage_key).decode() == '---\nlist: "[[Beach]]"\n---\n'
    assert note.item_list_id == state.file.id


def test_attachment_tags_sync_and_are_edited_by_add_and_remove(owner, reader):
    c = authenticated(owner)
    pic = uuid.uuid4()
    created = write(c, pic, path="Notes/beach.png", text=b"\x89PNG", kind="attachment")
    assert created.status_code == 200
    # Untagged: no tags key, so untagged files' images don't change.
    assert "tags" not in created.json()["meta"]
    cursor = c.get("/api/sync/snapshot").json()["cursor"]

    patch = lambda client, body, file=pic: client.patch(  # noqa: E731
        f"/api/files/{file}/tags", json.dumps(body), content_type="application/json"
    )
    meta = patch(c, {"add": ["Trip", "beach"]}).json()
    assert meta["tags"] == ["beach", "Trip"] and meta["revision"] == 1
    meta = patch(c, {"add": ["trip"], "remove": ["beach"]}).json()
    assert meta["tags"] == ["Trip"]
    # Other devices see it as an update at the same revision.
    feed = c.get(f"/api/sync/changes?cursor={cursor}&limit=100").json()["changes"]
    assert [(ch["op"], ch["file"].get("tags")) for ch in feed] == [("update", ["beach", "Trip"]), ("update", ["Trip"])]
    assert c.get("/api/sync/snapshot").json()["files"][0]["tags"] == ["Trip"]
    assert patch(c, {"remove": ["trip"]}).json().get("tags") is None

    # Notes keep their tags in their text; readers can't tag; bad bodies.
    n = editing.create_note(owner, "N.md", "#x")
    assert patch(c, {"add": ["a"]}, n.file.id).status_code == 422
    assert patch(c, {"add": ["not a tag!"]}).status_code == 422
    assert patch(c, {"add": "a"}).status_code == 400
    assert c.get(f"/api/files/{pic}/tags").status_code == 405
    Share.objects.create(file=File.objects.get(pk=pic), user=reader, role="read")
    assert patch(authenticated(reader), {"add": ["a"]}).status_code == 403
    assert patch(c, {"add": ["a"]}, uuid.uuid4()).status_code == 404


def test_related_notes_for_the_apps_side_panel(owner, reader, monkeypatch):
    from apps.files import semantic

    n = editing.create_note(owner, "Run.md", "# Run")
    log = editing.create_note(owner, "Log.md", "# Log")
    secret = editing.create_note(owner, "Secret.md", "# Secret")
    monkeypatch.setattr(semantic, "similar", lambda file, ids, limit=5: [i for i in (log.file.id, secret.file.id) if i in ids])
    c = authenticated(owner)
    assert c.get(f"/api/files/{n.file.id}/related").json() == {
        "files": [
            {"id": str(log.file.id), "path": "Notes/Log.md", "title": "Log"},
            {"id": str(secret.file.id), "path": "Notes/Secret.md", "title": "Secret"},
        ]
    }
    # A reader only hears of what's shared with them.
    Share.objects.create(file=n.file, user=reader, role="read")
    Share.objects.create(file=log.file, user=reader, role="read")
    found = authenticated(reader).get(f"/api/files/{n.file.id}/related").json()["files"]
    assert [f["title"] for f in found] == ["Log"] and found[0]["path"] == "Shared/native-owner/Log.md"
    assert c.post(f"/api/files/{n.file.id}/related").status_code == 405
    assert authenticated(reader).get(f"/api/files/{secret.file.id}/related").status_code == 404


# --- query budgets on the hot paths (Pyroscope: ACK and the token check) ----------------


def _queries(fn):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as captured:
        result = fn()
    return result, [q["sql"] for q in captured.captured_queries]


def test_ack_checks_every_pin_in_one_query_whatever_its_revision(owner):
    c = authenticated(owner)
    device = register(c, "laptop")
    # Twelve files at twelve different revisions: one COUNT each before.
    for i in range(12):
        state = editing.create_note(owner, f"N{i}.md", "0")
        for n in range(i):
            state = editing.update_note(owner, state.file.id, str(n + 1), base_revision=state.revision)
    snapshot = c.get("/api/sync/snapshot").json()
    bases = [{"id": f["id"], "revision": f["revision"]} for f in snapshot["files"]]
    assert len({b["revision"] for b in bases}) == 12

    response, sql = _queries(lambda: ack_device(c, device, snapshot["cursor"], bases))
    assert response.status_code == 200
    revision_reads = [q for q in sql if "files_revision" in q]
    assert len(revision_reads) == 1

    # Same answer as before for a pin whose revision is missing, even when
    # every other pin in the batch is fine.
    wrong = [dict(b) for b in bases]
    wrong[5]["revision"] += 1
    assert ack_device(c, device, snapshot["cursor"], wrong).status_code == 422
    # And a pin at an older revision that still exists is accepted.
    older = [dict(b) for b in bases]
    older[11]["revision"] = 1
    assert ack_device(c, device, snapshot["cursor"], older).status_code == 200


def test_ack_pins_are_checked_in_batches(owner, monkeypatch):
    from apps.files import syncapi

    monkeypatch.setattr(syncapi, "ACK_PIN_BATCH", 2)
    c = authenticated(owner)
    device = register(c, "laptop")
    for i in range(5):
        state = editing.create_note(owner, f"N{i}.md", "0")
        for n in range(i % 2):
            editing.update_note(owner, state.file.id, "1", base_revision=state.revision)
    snapshot = c.get("/api/sync/snapshot").json()
    bases = [{"id": f["id"], "revision": f["revision"]} for f in snapshot["files"]]
    response, sql = _queries(lambda: ack_device(c, device, snapshot["cursor"], bases))
    assert response.status_code == 200
    assert len([q for q in sql if "files_revision" in q]) == 3
    bases[-1]["revision"] = 7
    assert ack_device(c, device, snapshot["cursor"], bases).status_code == 422


def _token_request(access_token):
    from django.test import RequestFactory

    return RequestFactory().get("/", headers={"Authorization": "Bearer " + access_token})


def test_token_check_is_one_query(owner):
    from apps.files.syncapi import oauth_token

    tokens, refresh = device_tokens(owner)
    found, sql = _queries(lambda: oauth_token(_token_request(tokens["access_token"])))
    assert found is not None and found.user == owner
    assert len(sql) == 1
    # A refreshed token (its family via the refresh token) is one query too.
    again = refresh(tokens["refresh_token"]).json()
    found, sql = _queries(lambda: oauth_token(_token_request(again["access_token"])))
    assert found is not None and len(sql) == 1
    # As is a token with no refresh family at all — even when a revoked legacy
    # device has token_family=None (SQL NULL = NULL is unknown, not true).
    SyncDevice.objects.create(
        user=owner, name="legacy", token_family=None, revoked_at=timezone.now()
    )
    plain = authenticated(owner).defaults["HTTP_AUTHORIZATION"].removeprefix("Bearer ")
    found, sql = _queries(lambda: oauth_token(_token_request(plain)))
    assert found is not None and len(sql) == 1


def test_token_check_follows_family_through_source_refresh_token(owner):
    """A token whose refresh token now points at a newer access token still
    finds its family through source_refresh_token."""
    from oauth2_provider.models import get_refresh_token_model

    from apps.files.syncapi import oauth_token

    tokens, _ = device_tokens(owner)
    device = register(bearer(tokens["access_token"]), "laptop")
    token = get_access_token_model().objects.get(token_checksum=_checksum(tokens["access_token"]))
    refresh_row = get_refresh_token_model().objects.get(access_token=token)
    other = get_access_token_model().objects.create(
        user=owner,
        application=token.application,
        token="replacement-" + uuid.uuid4().hex,
        expires=timezone.now() + timedelta(hours=1),
        scope="vjournal",
    )
    refresh_row.access_token = other
    refresh_row.save()
    token.source_refresh_token = refresh_row
    token.save()
    assert oauth_token(_token_request(tokens["access_token"])) is not None
    SyncDevice.objects.filter(pk=device).update(revoked_at=timezone.now())
    assert oauth_token(_token_request(tokens["access_token"])) is None


def _checksum(token):
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


def test_token_check_rejects_inactive_user_and_revoked_token_at_once(owner):
    tokens, _ = device_tokens(owner)
    c = bearer(tokens["access_token"])
    assert c.get("/api/sync/changes").status_code == 200
    owner.is_active = False
    owner.save()
    assert c.get("/api/sync/changes").status_code == 401
    owner.is_active = True
    owner.save()
    assert c.get("/api/sync/changes").status_code == 200
    get_access_token_model().objects.get(token_checksum=_checksum(tokens["access_token"])).revoke()
    assert c.get("/api/sync/changes").status_code == 401


def test_device_code_exchange_locks_and_reads_its_grant_once(owner):
    """NativeTokenView locks the grant; validate_device_code, in the same
    transaction, uses that row instead of locking and reading it again."""
    call_command("register_native_client", verbosity=0)
    browser = Client()

    def form(data):
        return browser.post(
            "/o/token/" if "grant_type" in data else "/o/device-authorization/",
            urlencode(data),
            content_type="application/x-www-form-urlencoded",
        )

    code = form({"client_id": "vj-cli", "scope": "vjournal"}).json()
    grant = get_device_grant_model().objects.get(device_code=code["device_code"])
    grant.user, grant.status = owner, grant.AUTHORIZED
    grant.save()
    exchange = {
        "client_id": "vj-cli",
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": code["device_code"],
    }
    response, sql = _queries(lambda: form(exchange))
    assert response.status_code == 200, response.content
    grant_reads = [q for q in sql if q.startswith("SELECT") and "oauth2_provider_devicegrant" in q.split(" FROM ")[1][:40]]
    # Ours (locked), and two of DOT's own (base.py, utils.py); was four.
    assert len(grant_reads) == 3
    from django.db import connection

    if connection.features.has_select_for_update:
        assert len([q for q in grant_reads if "FOR UPDATE" in q]) == 1
        # The grant's row only, not the person's.
        assert all('FOR UPDATE OF "oauth2_provider_devicegrant"' in q for q in grant_reads if "FOR UPDATE" in q)
    # Used once: the second exchange finds no grant.
    assert form(exchange).status_code == 400
