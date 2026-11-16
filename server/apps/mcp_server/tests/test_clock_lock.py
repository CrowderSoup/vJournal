"""MCP calls and native sync's clock lock.

With native sync on, every write takes one row lock, the sync clock, and
holds it until it commits (apps/files/syncjournal.py). MCP tool calls used
to take it too, reads included, for the whole call: one slow search held up
every other client's calls, and with no lock timeout they waited in Postgres
until the client gave up, with no answer. In production that showed up as
/mcp requests of a minute or more that never answered.

Reads now take no lock, and writes wait a bounded time for it.
"""

import threading
import time

import pytest
from django.db import connection, transaction

from apps.files import editing
from apps.files.models import File, SyncClock
from apps.users.models import User

from .conftest import McpError

pytestmark = pytest.mark.skipif(connection.vendor != "postgresql", reason="needs real row locks")


@pytest.fixture
def native_sync(transactional_db, settings):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def aaron(native_sync):
    user = User.objects.create_user("aaron")
    editing.create_note(user, "Plan.md", "# Plan\n\nGrow tomatoes.\n")
    return user


@pytest.fixture
def clock_held():
    """Another connection holds the clock lock, as a slow write would."""
    held, release = threading.Event(), threading.Event()

    def hold():
        try:
            with transaction.atomic():
                SyncClock.objects.select_for_update().get(pk=1)
                held.set()
                release.wait(30)
        finally:
            connection.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert held.wait(10)
    yield
    release.set()
    thread.join(10)


def timed(fn):
    start = time.monotonic()
    result = fn()
    return result, time.monotonic() - start


def test_reads_dont_wait_for_the_clock(connect, aaron, clock_held):
    mcp = connect(aaron)
    for tool, args in [
        ("list_files", {}),
        ("read_note", {"note": "Plan"}),
        ("search", {"query": "tomatoes"}),
        ("backlinks", {"note": "Plan"}),
    ]:
        result, seconds = timed(lambda: mcp.call(tool, **args))
        assert result, tool
        assert seconds < 2, f"{tool} waited {seconds:.1f}s for the sync clock"


def test_a_write_says_busy_rather_than_hanging(connect, aaron, clock_held, settings):
    settings.MCP_LOCK_TIMEOUT_SECONDS = 0.5
    mcp = connect(aaron)
    with pytest.raises(McpError, match="busy") as raised:
        start = time.monotonic()
        mcp.call("append_to_note", note="Plan", text="Water daily.")
    assert time.monotonic() - start < 5
    assert "try again" in str(raised.value)
    # Nothing half-done: the note is as it was.
    assert File.objects.get(owner=aaron, kind=File.Kind.NOTE).revision == 1


def test_a_write_still_lands_once_the_clock_is_free(connect, aaron):
    connect(aaron).call("append_to_note", note="Plan", text="Water daily.")
    assert File.objects.get(owner=aaron, kind=File.Kind.NOTE).revision == 2
