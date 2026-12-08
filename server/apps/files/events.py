"""Live updates: tell open pages when a list gets a new revision.

When an edit commits, publish() announces "file X is at revision N". Pages
watching that file (apps/web live view) then fetch the new items through the
normal, permission-checked endpoint. An event carries only an id and a
number, so it can never leak a list's contents.

Across processes this uses Postgres LISTEN/NOTIFY: every worker process keeps
one listening connection and fans notifications out to the streams open in
that process, so the number of database connections doesn't grow with the
number of phones. Without Postgres (local SQLite), events stay in-process.
"""

from __future__ import annotations

import asyncio
import enum
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from functools import cache

from django.db import connection, connections

log = logging.getLogger(__name__)

CHANNEL = "vjournal_files"
# Sent to every stream after the listener reconnects: events may have been
# missed, so pages should re-check.
RESYNC = None


def user_key(user_id) -> str:
    """What a person's sync streams subscribe to: publish(user_key(id), seq)
    says their change feed reached seq. Never a file id (those are UUIDs)."""
    return f"user-{user_id}"


def publish(file_id, revision: int) -> None:
    """Announce a new revision. Call it after the commit (on_commit)."""
    payload = f"{file_id}:{revision}"
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_notify(%s, %s)", [CHANNEL, payload])
    else:
        _broker.publish_threadsafe(str(file_id), revision)


@asynccontextmanager
async def subscribe(file_id):
    """Yield a queue that receives the file's new revision numbers (or RESYNC)."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    await _broker.add(str(file_id), queue)
    try:
        yield queue
    finally:
        _broker.remove(str(file_id), queue)


class Listener(enum.Enum):
    """The Postgres listener's lifecycle, per event loop.

        STOPPED --first subscriber--> CONNECTING --LISTEN--> LISTENING
                                          ^                      |
                                          |    connection lost   v
                                          +------------------ RETRYING

    Entering LISTENING again, after the first time, resyncs every stream:
    notifications sent while it was away are gone. aclose() (or a new loop) goes back to
    STOPPED. Without Postgres it stays STOPPED and events stay in-process.
    """

    STOPPED = "stopped"
    CONNECTING = "connecting"
    LISTENING = "listening"
    RETRYING = "retrying"


# How long the idle listener sleeps between looks at its socket when nothing
# arrives. psycopg's notifies() otherwise wakes every 0.1 s (its
# _WAIT_INTERVAL, there for Ctrl-C in blocking code), which cost about 4% of
# the server's CPU doing nothing. A notification, a dropped connection (the
# socket becomes readable) and cancellation (shutdown) all still wake it at
# once; the interval only bounds a wait in which nothing happened, and a
# wake-up with nothing to read just waits again.
NOTIFY_WAIT_INTERVAL = 60.0


@cache
def _listen_connection_class():
    import psycopg

    class ListenConnection(psycopg.AsyncConnection):
        """A connection that does nothing but LISTEN, so every wait on it
        may sleep NOTIFY_WAIT_INTERVAL."""

        async def wait(self, gen, interval=None, **kwargs):
            if interval is None:
                interval = NOTIFY_WAIT_INTERVAL
            return await super().wait(gen, interval=interval, **kwargs)

    return ListenConnection


class _Broker:
    LISTEN_WAIT_SECONDS = 5

    def __init__(self):
        self.queues: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.listener: asyncio.Task | None = None
        self.state = Listener.STOPPED
        # Set exactly while LISTENING, for subscribers waiting on it.
        self.listening: asyncio.Event | None = None

    def _enter(self, state: Listener) -> None:
        was, self.state = self.state, state
        if state is Listener.LISTENING:
            self.listening.set()
            if was is not Listener.CONNECTING:  # a reconnect, not the first LISTEN
                self.resync()
        elif self.listening is not None:
            self.listening.clear()

    async def add(self, file_id: str, queue: asyncio.Queue) -> None:
        loop = asyncio.get_running_loop()
        if self.loop is not loop:  # first use, or a new loop (tests)
            self.loop, self.listener, self.listening = loop, None, asyncio.Event()
            self.state = Listener.STOPPED
            self.queues.clear()
        self.queues[file_id].add(queue)
        if self.state is Listener.STOPPED and _uses_postgres():
            self._enter(Listener.CONNECTING)
            self.listener = loop.create_task(self._listen())
        if self.state is not Listener.STOPPED:
            # Don't return until LISTEN is active, or an edit landing in
            # between would be missed. If the database is slow, carry on: the
            # stream sends the current revision, and reconnects resync.
            try:
                await asyncio.wait_for(self.listening.wait(), self.LISTEN_WAIT_SECONDS)
            except TimeoutError:
                log.warning("live updates: listener not ready after %ss", self.LISTEN_WAIT_SECONDS)

    async def aclose(self) -> None:
        """Stop the listener (tests; the process exiting does it otherwise)."""
        if self.listener is not None:
            self.listener.cancel()
            try:
                await self.listener
            except asyncio.CancelledError:
                pass
        self.loop = self.listener = self.listening = None
        self.state = Listener.STOPPED
        self.queues.clear()

    def remove(self, file_id: str, queue: asyncio.Queue) -> None:
        subscribers = self.queues.get(file_id)
        if subscribers is not None:
            subscribers.discard(queue)
            if not subscribers:
                del self.queues[file_id]

    def dispatch(self, file_id: str, revision) -> None:
        for queue in list(self.queues.get(file_id, ())):
            _offer(queue, revision)

    def resync(self) -> None:
        for subscribers in list(self.queues.values()):
            for queue in list(subscribers):
                _offer(queue, RESYNC)

    def publish_threadsafe(self, file_id: str, revision: int) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.dispatch, file_id, revision)

    async def _listen(self) -> None:
        connection_class = _listen_connection_class()
        delay = 1
        while True:
            try:
                async with await connection_class.connect(_conninfo(), autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self._enter(Listener.LISTENING)
                    delay = 1
                    async for note in conn.notifies():
                        file_id, _, revision = note.payload.partition(":")
                        self.dispatch(file_id, int(revision))
            except asyncio.CancelledError:
                raise
            except Exception:
                self._enter(Listener.RETRYING)
                log.warning("live updates: listener lost its connection; retrying in %ss", delay, exc_info=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)


def _offer(queue: asyncio.Queue, item) -> None:
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass  # a stuck page; it'll catch up from the latest revision


def _uses_postgres() -> bool:
    return connections["default"].vendor == "postgresql"


def _conninfo() -> str:
    """Where the listener connects. LISTEN needs a connection of its own for
    as long as it listens, which PgBouncer's transaction pool can't give, so
    behind one (settings.PGBOUNCER) it's the direct port: DATABASE_DIRECT_URL,
    or else the same server, user and database on 25060. A DO pool has its
    database's name, so only the port differs."""
    import psycopg.conninfo
    from django.conf import settings

    if settings.DATABASE_DIRECT_URL:
        return settings.DATABASE_DIRECT_URL
    params = connections["default"].get_connection_params()
    plain = {k: v for k, v in params.items() if isinstance(v, (str, int)) and v != ""}
    if settings.PGBOUNCER and str(plain.get("port")) == "25061":
        plain["port"] = 25060
    return psycopg.conninfo.make_conninfo(**plain)


_broker = _Broker()
