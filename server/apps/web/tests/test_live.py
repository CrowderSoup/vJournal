import asyncio

import pytest
from asgiref.sync import sync_to_async
from django.db import connection, connections

from apps.files import events, services, sharing
from apps.users.models import User
from apps.web import live

pytestmark = [pytest.mark.anyio, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
async def stop_listener():
    yield
    await events._broker.aclose()
    # The sync_to_async helpers' worker thread keeps its own connection; close
    # it as Django does at the end of a request.
    await sync_to_async(connections.close_all)()


@sync_to_async
def make_list(username="aaron"):
    user = User.objects.create_user(username)
    state = services.create_list(user, "Groceries")
    state = services.edit_list(user, state.file.id, [{"op": "add", "text": "Milk"}])
    return user, state


@sync_to_async
def check_first_item(user, state):
    return services.edit_list(user, state.file.id, [{"op": "check", "id": state.doc.items[0].id}])


async def next_event(stream, timeout=5):
    """The next non-heartbeat SSE message, as (event, data)."""
    while True:
        chunk = await asyncio.wait_for(anext(stream), timeout)
        chunk = chunk.decode() if isinstance(chunk, bytes) else chunk
        if chunk.startswith(":"):
            continue
        fields = dict(line.split(": ", 1) for line in chunk.strip().splitlines() if ": " in line)
        return fields.get("event"), fields.get("data")


async def test_an_edit_reaches_subscribers_after_commit():
    user, state = await make_list()
    async with events.subscribe(state.file.id) as queue:
        await check_first_item(user, state)
        assert await asyncio.wait_for(queue.get(), 5) == 3


async def test_no_event_for_an_edit_that_changes_nothing():
    user, state = await make_list()
    await check_first_item(user, state)
    async with events.subscribe(state.file.id) as queue:
        await check_first_item(user, state)  # already checked
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(queue.get(), 0.5)


async def test_the_stream_sends_the_current_revision_then_each_new_one(async_client):
    user, state = await make_list()
    await async_client.aforce_login(user)
    resp = await async_client.get(f"/l/{state.file.id}/events")
    assert resp["Content-Type"] == "text/event-stream" and resp["Cache-Control"] == "no-cache"
    stream = aiter(resp.streaming_content)
    assert await next_event(stream) == ("revision", "2")
    await check_first_item(user, state)
    assert await next_event(stream) == ("revision", "3")


async def test_someone_elses_edit_reaches_a_shared_viewer(async_client):
    owner, state = await make_list()
    viewer = await sync_to_async(User.objects.create_user)("avery")
    await sync_to_async(sharing.share)(owner, state.file, "avery", "read")
    await async_client.aforce_login(viewer)
    stream = aiter((await async_client.get(f"/l/{state.file.id}/events")).streaming_content)
    assert await next_event(stream) == ("revision", "2")
    await check_first_item(owner, state)
    assert await next_event(stream) == ("revision", "3")


async def test_losing_access_ends_the_stream(async_client):
    owner, state = await make_list()
    viewer = await sync_to_async(User.objects.create_user)("avery")
    await sync_to_async(sharing.share)(owner, state.file, "avery", "edit")
    await async_client.aforce_login(viewer)
    stream = aiter((await async_client.get(f"/l/{state.file.id}/events")).streaming_content)
    await next_event(stream)
    await sync_to_async(sharing.unshare)(owner, state.file, "avery")
    await check_first_item(owner, state)
    assert (await next_event(stream))[0] == "gone"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_deleting_a_list_ends_open_streams(async_client):
    owner, state = await make_list()
    viewer = await sync_to_async(User.objects.create_user)("avery")
    await sync_to_async(sharing.share)(owner, state.file, "avery", "read")
    await async_client.aforce_login(viewer)
    stream = aiter((await async_client.get(f"/l/{state.file.id}/events")).streaming_content)
    await next_event(stream)
    await sync_to_async(services.delete_list)(owner, state.file.id)
    assert (await next_event(stream))[0] == "gone"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_strangers_and_signed_out_people_get_no_stream(async_client):
    _, state = await make_list()
    assert (await async_client.get(f"/l/{state.file.id}/events")).status_code == 302
    stranger = await sync_to_async(User.objects.create_user)("mallory")
    await async_client.aforce_login(stranger)
    assert (await async_client.get(f"/l/{state.file.id}/events")).status_code == 404


async def test_streams_send_heartbeats_and_end_on_their_own(async_client, monkeypatch):
    monkeypatch.setattr(live, "HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(live, "STREAM_SECONDS", 0.3)
    user, state = await make_list()
    await async_client.aforce_login(user)
    resp = await async_client.get(f"/l/{state.file.id}/events")
    chunks = [c.decode() if isinstance(c, bytes) else c async for c in resp.streaming_content]
    assert chunks[0].startswith("retry: 3000\nevent: revision")
    assert ": ping\n\n" in chunks


@pytest.mark.skipif(connection.vendor != "postgresql", reason="LISTEN/NOTIFY needs Postgres")
async def test_postgres_notify_crosses_connections():
    """The edit's NOTIFY goes out on Django's connection; the listener hears it on its own."""
    user, state = await make_list()
    async with events.subscribe(state.file.id) as queue:
        await check_first_item(user, state)  # subscribe() returned, so LISTEN is active
        assert await asyncio.wait_for(queue.get(), 5) == 3


@pytest.mark.skipif(connection.vendor != "postgresql", reason="LISTEN/NOTIFY needs Postgres")
async def test_the_idle_listener_sleeps_long_and_still_hears_and_stops_at_once(monkeypatch):
    """psycopg's notifies() would wake every 0.1 s; the listener's connection
    waits NOTIFY_WAIT_INTERVAL instead, without hearing anything later or
    stopping any slower."""
    import time

    from psycopg import waiting

    intervals = []
    real = waiting.wait_async

    async def recording(gen, fileno, interval=0.0, timeout=None):
        intervals.append(interval)
        return await real(gen, fileno, interval=interval, timeout=timeout)

    monkeypatch.setattr(waiting, "wait_async", recording)
    user, state = await make_list()
    async with events.subscribe(state.file.id) as queue:
        started = time.monotonic()
        await check_first_item(user, state)
        assert await asyncio.wait_for(queue.get(), 5) == 3
        assert time.monotonic() - started < 2
    assert intervals and set(intervals) == {events.NOTIFY_WAIT_INTERVAL}
    # Shutdown cancels the listener mid-wait, and doesn't wait out the interval.
    started = time.monotonic()
    await events._broker.aclose()
    assert time.monotonic() - started < 2


@pytest.mark.skipif(connection.vendor != "postgresql", reason="LISTEN/NOTIFY needs Postgres")
async def test_the_listener_notices_a_dropped_connection_without_waiting_out_the_interval(monkeypatch):
    """A connection the server ends makes the socket readable, which wakes the
    wait at once: the listener reconnects and resyncs."""
    from asgiref.sync import sync_to_async as s2a

    monkeypatch.setattr(events, "NOTIFY_WAIT_INTERVAL", 3600.0)
    user, state = await make_list()
    async with events.subscribe(state.file.id) as queue:

        @s2a
        def kill_listener():
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE query = %s AND pid <> pg_backend_pid()",
                    [f"LISTEN {events.CHANNEL}"],
                )
                return cursor.fetchone()

        assert (await kill_listener())[0] is True
        assert await asyncio.wait_for(queue.get(), 10) is events.RESYNC
        await check_first_item(user, state)
        assert await asyncio.wait_for(queue.get(), 5) == 3
