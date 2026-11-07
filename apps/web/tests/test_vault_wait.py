"""GET /api/vault/wait: the long poll that lets a vault sync hear about
edits made in vJournal within seconds."""

import asyncio

import pytest
from asgiref.sync import sync_to_async
from django.db import connections

from apps.files import editing, events
from apps.files.vault import change_cursor
from apps.users.models import ApiToken, User

pytestmark = [pytest.mark.anyio, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
async def stop_listener():
    yield
    await events._broker.aclose()
    await sync_to_async(connections.close_all)()


@sync_to_async
def setup():
    user = User.objects.create_user("aaron")
    note = editing.create_note(user, "Plan", "v1\n")
    return user, note.file, ApiToken.issue(user, "home-server")[1], change_cursor(user)


def elsewhere(fn, *args):
    """Run fn on a thread of its own, as another request would, and close
    that thread's connection after."""

    def run():
        try:
            return fn(*args)
        finally:
            connections.close_all()

    return sync_to_async(run, thread_sensitive=False)()


def get(async_client, token, **params):
    return async_client.get("/api/vault/wait", params, headers={"Authorization": f"Bearer {token}"})


async def test_nothing_changed_times_out(async_client):
    user, note, token, cursor = await setup()
    resp = await get(async_client, token, cursor=cursor, timeout=1)
    assert resp.json() == {"changed": False, "cursor": cursor}


async def test_a_change_since_the_cursor_answers_at_once(async_client):
    user, note, token, cursor = await setup()
    await sync_to_async(editing.append_to_note)(user, note.id, "more")
    resp = await asyncio.wait_for(get(async_client, token, cursor=cursor, timeout=30), 5)
    assert resp.json()["changed"] is True and float(resp.json()["cursor"]) > float(cursor)


async def test_an_edit_during_the_wait_wakes_it(async_client):
    user, note, token, cursor = await setup()
    waiting = asyncio.create_task(get(async_client, token, cursor=cursor, timeout=30))
    await asyncio.sleep(0.3)
    assert not waiting.done()
    # Another request, on its own thread (the wait holds one; see apps.web.api.wait).
    await elsewhere(editing.append_to_note, user, note.id, "from the phone")
    resp = await asyncio.wait_for(waiting, 5)
    assert resp.json()["changed"] is True


async def test_someone_elses_edit_doesnt_wake_it(async_client):
    user, note, token, cursor = await setup()

    def their_note():
        avery = User.objects.create_user("avery")
        editing.create_note(avery, "Theirs", "x")

    waiting = asyncio.create_task(get(async_client, token, cursor=cursor, timeout=1.5))
    await asyncio.sleep(0.3)
    await elsewhere(their_note)
    assert (await waiting).json()["changed"] is False


async def test_no_cursor_means_sync_now(async_client):
    user, note, token, cursor = await setup()
    assert (await get(async_client, token, timeout=1)).json()["changed"] is True


async def test_a_token_is_needed(async_client):
    await setup()
    assert (await async_client.get("/api/vault/wait")).status_code == 401
    assert (await get(async_client, "vj_nope")).status_code == 401


async def test_the_push_returns_the_cursor_to_wait_from(async_client):
    user, note, token, cursor = await setup()
    import io
    import json
    import tarfile

    body = io.BytesIO()
    with tarfile.open(fileobj=body, mode="w:gz") as tar:
        data = json.dumps({"files": {}, "allow_empty": True}).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    resp = await async_client.post(
        "/api/vault/push?dry_run=1", body.getvalue(), content_type="application/gzip", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.content
    assert resp.json()["cursor"] == cursor
