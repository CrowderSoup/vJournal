"""Continuous profiling, sent to Pyroscope (pyroscope.home on the home server).

GlitchTip shows which request was slow and where its time went between SQL,
S3, HTTP and templates. Pyroscope shows the Python underneath: CPU time by
function, and allocations, sampled all the time at low cost.

Every profile carries `service_name` (vjournal), `component`, `release` and
`environment`. While a view or MCP tool runs, its samples also carry
`endpoint`: the same name GlitchTip gives the transaction
(`/lists/{pk}/`, `tool search_notes`), or `POST /mcp` for the MCP server's
own work outside a tool (serve_asgi). To look into a slow transaction,
filter Pyroscope on that endpoint.

Off unless PYROSCOPE_SERVER and PYROSCOPE_PASSWORD are set, so tests, local
runs, and forks send nothing.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import logging
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

from asgiref.sync import iscoroutinefunction

log = logging.getLogger(__name__)

SERVICE = "vjournal"

_started = False
# The labels start() gave the agent, for the wall-clock profiles.
_tags: dict[str, str] = {}


def start(component: str) -> bool:
    """Start the profiler in this process (each uvicorn worker is one)."""
    global _started
    server = os.environ.get("PYROSCOPE_SERVER", "").strip()
    password = os.environ.get("PYROSCOPE_PASSWORD", "").strip()
    if _started or not server or not password:
        return False
    tags = {
        "component": component,
        "release": os.environ.get("SENTRY_RELEASE", "") or "unknown",
        "environment": os.environ.get("SENTRY_ENVIRONMENT", "production"),
    }
    try:
        import pyroscope

        pyroscope.configure(
            application_name=SERVICE,
            server_address=server,
            basic_auth_username=os.environ.get("PYROSCOPE_USER", "vsuite"),
            basic_auth_password=password,
            tags=tags,
            mem_enabled=True,
        )
    except Exception:
        # A profiler that won't start must never take the site down with it.
        log.exception("pyroscope didn't start")
        return False
    _started = True
    _tags.update(tags)
    return True


def started() -> bool:
    return _started


@contextmanager
def endpoint(name: str | None) -> Iterator[None]:
    """Label this thread's samples with `endpoint` while the block runs."""
    if not _started or not name:
        yield
        return
    import pyroscope

    with pyroscope.tag_wrapper({"endpoint": name}):
        yield


# Wall-clock sampling for a few endpoints.
#
# The agent samples CPU, so a request that spends its time blocked (on a row
# lock, a pool slot, the network) hardly shows up in it. The endpoints below
# are also sampled by wall clock, one request at a time: a thread here reads
# the request thread's stack every WALL_CLOCK_INTERVAL and, when the request
# ends, sends what it saw as Pyroscope's "wall" profile type for this service
# (same labels, plus `endpoint`). The agent can't do this itself: its
# oncpu=False is process-wide and would turn every CPU profile into wall time.
#
# Labels are route_name()'s for Django views, and config/asgi.py's for the MCP
# app ("POST /mcp").
# The sync API's two clock-lock users are here to show whether they wait on
# the SyncClock row (syncjournal.sync_atomic) or the pool, which CPU samples
# can't.
WALL_CLOCK_ENDPOINTS = frozenset(
    {
        "/o/token/",
        "/api/sync/changes",
        "/api/devices/{device_id}/ack",
        "POST /mcp",
    }
)
WALL_CLOCK_INTERVAL = 0.01
# A request that runs longer than this sends what it has so far and carries
# on, so one that hangs for minutes shows up while it hangs.
WALL_CLOCK_FLUSH_SECONDS = 60
# Profiles waiting to go to Pyroscope. When Pyroscope is slow or down, newer
# profiles drop on the floor instead of piling up threads or memory.
WALL_CLOCK_QUEUE_SIZE = 8

_active_endpoints_lock = threading.Lock()
_active_endpoints: set[str] = set()

_upload_lock = threading.Lock()
_upload_queue: queue.Queue[tuple[str, Counter[str], float, float]] = queue.Queue(
    maxsize=WALL_CLOCK_QUEUE_SIZE
)
_upload_worker: threading.Thread | None = None


def _claim_endpoint(name: str) -> bool:
    """At most one wall-clock sampler runs per endpoint at a time."""
    with _active_endpoints_lock:
        if name in _active_endpoints:
            return False
        _active_endpoints.add(name)
        return True


def _release_endpoint(name: str) -> None:
    with _active_endpoints_lock:
        _active_endpoints.discard(name)


def _ensure_upload_worker() -> None:
    global _upload_worker
    if _upload_worker is not None and _upload_worker.is_alive():
        return
    with _upload_lock:
        if _upload_worker is not None and _upload_worker.is_alive():
            return
        worker = threading.Thread(target=_run_upload_worker, name="wall-clock-uploader", daemon=True)
        worker.start()
        _upload_worker = worker


def _run_upload_worker() -> None:
    while True:
        name, stacks, start, end = _upload_queue.get()
        try:
            send_wall(name, stacks, start, end)
        except Exception:
            log.warning("wall-clock profile not sent", exc_info=True)
        finally:
            _upload_queue.task_done()


def _enqueue_wall(name: str, stacks: Counter[str], start: float, end: float) -> bool:
    if not stacks:
        return False
    _ensure_upload_worker()
    try:
        _upload_queue.put_nowait((name, stacks, start, end))
        return True
    except queue.Full:
        return False


@contextmanager
def wall_clock(name: str | None) -> Iterator[None]:
    """Sample this thread's wall-clock time while the block runs, if `name`
    is one of WALL_CLOCK_ENDPOINTS and no other request is already sampling
    it."""
    if not _started or name not in WALL_CLOCK_ENDPOINTS or not _claim_endpoint(name):
        yield
        return
    sampler = _WallSampler(threading.get_ident(), name)
    try:
        sampler.start()
        yield
    finally:
        sampler.done.set()
        _release_endpoint(name)


class _Sampler(threading.Thread):
    """Every `interval`, adds the time since the last look to each stack
    sample() returns, and hands them to the upload worker when the request
    ends (and every WALL_CLOCK_FLUSH_SECONDS before that)."""

    interval = WALL_CLOCK_INTERVAL

    def __init__(self, name: str):
        super().__init__(name="wall-clock-sampler", daemon=True)
        self.endpoint = name
        self.done = threading.Event()
        # Folded stack -> seconds seen there.
        self.stacks: Counter[str] = Counter()

    def sample(self) -> list[str]:
        raise NotImplementedError

    def run(self) -> None:
        window_wall_start = time.time()
        window_mono_start = last = time.monotonic()
        while not self.done.wait(self.interval):
            now = time.monotonic()
            try:
                for stack in self.sample():
                    self.stacks[stack] += now - last
            except Exception:
                pass  # a stack that changed under us; the next look sees it
            last = now
            if now - window_mono_start >= WALL_CLOCK_FLUSH_SECONDS:
                wall_now = time.time()
                self.send(window_wall_start, wall_now)
                window_wall_start = wall_now
                # Reset after send() so any flush delay is never credited to
                # the next sampled stack.
                window_mono_start = last = time.monotonic()
        self.send(window_wall_start, time.time())

    def send(self, start: float, end: float) -> None:
        stacks, self.stacks = self.stacks, Counter()
        _enqueue_wall(self.endpoint, stacks, start, end)


class _WallSampler(_Sampler):
    """One thread's stack: a sync view, which Django runs in one thread."""

    def __init__(self, target: int, name: str):
        super().__init__(name)
        self.target = target

    def sample(self) -> list[str]:
        frame = sys._current_frames().get(self.target)
        return [] if frame is None else [fold(frame)]


# The ASGI request being sampled by _TaskSampler, if any. asyncio tasks and
# sync_to_async threads inherit it, which is how the sampler finds them.
_request: contextvars.ContextVar[_TaskSampler | _Labelled | None] = contextvars.ContextVar(
    "profiling_request", default=None
)


async def serve_asgi(name: str, app, scope, receive, send) -> None:
    """Run an ASGI app for one request with its profile labelled `name`, and
    sampled by wall clock if it's one of WALL_CLOCK_ENDPOINTS.

    For apps outside Django (the MCP server). Their requests share the event
    loop's thread with everyone else's, so its CPU samples can't carry the
    label; the threads the request hands work to can (request_thread). The
    wall-clock sampler follows every asyncio task started under the request,
    each where it's awaiting, and those threads. A task waiting on a thread
    shows as `...;SyncToAsync.__call__;<FutureIter>`, and the thread's own
    stack beside it under `<thread>`, so time can count twice there."""
    if not _started or name not in WALL_CLOCK_ENDPOINTS or not _claim_endpoint(name):
        token = _request.set(_Labelled(name) if _started else None)
        try:
            await app(scope, receive, send)
        finally:
            _request.reset(token)
        return
    sampler = _TaskSampler(asyncio.get_running_loop(), name)
    token = _request.set(sampler)
    try:
        sampler.start()
        await app(scope, receive, send)
    finally:
        _request.reset(token)
        sampler.done.set()
        _release_endpoint(name)


@contextmanager
def request_thread(*, label: bool = True) -> Iterator[None]:
    """In a thread serve_asgi's request handed work to (sync_to_async): label
    its CPU samples with the request's endpoint, unless `label` is False
    (it labels them itself), and let the wall-clock sampler see it."""
    current = _request.get()
    if current is None:
        yield
        return
    ident = threading.get_ident()
    sampling = isinstance(current, _TaskSampler)
    if sampling:
        current.threads.add(ident)
    try:
        if label:
            with endpoint(current.endpoint):
                yield
        else:
            yield
    finally:
        if sampling:
            current.threads.discard(ident)


class _Labelled:
    """A request that's labelled but not sampled."""

    def __init__(self, name: str):
        self.endpoint = name


class _TaskSampler(_Sampler):
    # These requests last seconds to minutes, and each look walks every task.
    interval = 0.05

    def __init__(self, loop: asyncio.AbstractEventLoop, name: str):
        super().__init__(name)
        self.loop = loop
        self.threads: set[int] = set()

    def sample(self) -> list[str]:
        stacks = [
            fold_coroutine(task.get_coro())
            for task in asyncio.all_tasks(self.loop)
            if task.get_context().get(_request) is self
        ]
        frames = sys._current_frames()
        for ident in list(self.threads):
            frame = frames.get(ident)
            if frame is not None:
                stacks.append("<thread>;" + fold(frame))
        return [stack for stack in stacks if stack]


def fold_coroutine(coro) -> str:
    """Where a suspended task is waiting, in the folded format, outermost
    first: each coroutine or async generator it's awaiting in turn, then
    what the innermost one awaits (`<FutureIter>`, a future)."""
    names = []
    while coro is not None:
        frame = (
            getattr(coro, "cr_frame", None)
            or getattr(coro, "ag_frame", None)
            or getattr(coro, "gi_frame", None)
        )
        if frame is None:
            if not hasattr(coro, "cr_frame") and not hasattr(coro, "ag_frame") and not hasattr(coro, "gi_frame"):
                names.append(f"<{type(coro).__name__}>")
            break
        names.append(frame.f_code.co_qualname)
        coro = (
            getattr(coro, "cr_await", None)
            or getattr(coro, "ag_await", None)
            or getattr(coro, "gi_yieldfrom", None)
        )
    return ";".join(names)


def fold(frame) -> str:
    """A stack in Pyroscope's folded format, outermost first, with the
    function names the agent uses."""
    names = []
    while frame is not None:
        names.append(frame.f_code.co_qualname)
        frame = frame.f_back
    return ";".join(reversed(names))


def send_wall(name: str, stacks: Counter[str], start: float, end: float) -> None:
    lines = [f"{stack} {round(seconds * 1000)}" for stack, seconds in stacks.items()]
    lines = [line for line in lines if not line.endswith(" 0")]
    if not lines:
        return
    labels = ",".join(f"{k}={v}" for k, v in sorted({**_tags, "endpoint": name}.items()))
    query = urllib.parse.urlencode(
        {
            "name": f"{SERVICE}.wall{{{labels}}}",
            "from": int(start),
            "until": max(int(end), int(start) + 1),
            "format": "folded",
            # Each count is milliseconds: a sample's weight is the time since
            # the last one, so a late wake-up doesn't undercount.
            "sampleRate": 1000,
            "units": "samples",
            "aggregationType": "sum",
            "spyName": "pyspy",
        }
    )
    server = os.environ["PYROSCOPE_SERVER"].strip().rstrip("/")
    request = urllib.request.Request(
        f"{server}/ingest?{query}", data="\n".join(lines).encode(), method="POST"
    )
    user = os.environ.get("PYROSCOPE_USER", "vsuite")
    secret = base64.b64encode(f"{user}:{os.environ['PYROSCOPE_PASSWORD'].strip()}".encode())
    request.add_header("Authorization", f"Basic {secret.decode()}")
    request.add_header("Content-Type", "text/plain")
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read()


def route_name(request) -> str:
    """The route a request matched, named as GlitchTip names its transaction.
    Paths no route matches (mostly scanners) share one label."""
    from sentry_sdk.integrations.django.transactions import LEGACY_RESOLVER

    try:
        route = LEGACY_RESOLVER.resolve(request.path_info, urlconf=getattr(request, "urlconf", None))
    except Exception:
        route = None
    return route or "unmatched"


class ProfileMiddleware:
    """Labels a view's profile samples with its route (route_name), and
    samples WALL_CLOCK_ENDPOINTS by wall clock too.

    Pyroscope labels are per OS thread. Under ASGI a sync view runs in a
    worker thread, not the thread a middleware's __call__ runs in, so the
    label goes on in process_view: it's a plain function, which Django runs
    in that same worker thread, and it calls the view there itself. Async
    views (process_view returns None for them) run on the event loop
    alongside other requests and stay unlabelled rather than mislabelled.
    Keep this last in MIDDLEWARE: later middlewares' process_view wouldn't
    run for the views it calls.
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        if iscoroutinefunction(get_response):
            from asgiref.sync import markcoroutinefunction

            markcoroutinefunction(self)

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not _started or iscoroutinefunction(view_func):
            return None
        name = route_name(request)
        with endpoint(name), wall_clock(name):
            return view_func(request, *view_args, **view_kwargs)
