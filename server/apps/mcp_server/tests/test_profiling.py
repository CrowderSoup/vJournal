"""Scanner noise kept out of GlitchTip's transactions, and profile samples
labelled by endpoint (observability/profiling.py). Nothing leaves the
process: the SDK has an in-memory transport and pyroscope is a stand-in."""

import sys
import types
from contextlib import contextmanager

import pytest
from django.http import HttpResponse
from django.urls import path

import observability
from observability import profiling

labels = []


def labelled(request, pk):
    labels.append(list(_tags))
    return HttpResponse("ok")


urlpatterns = [path("things/<int:pk>/", labelled)]

_tags = []


@pytest.fixture
def fake_pyroscope(monkeypatch):
    """pyroscope's thread tags, kept in a list."""

    @contextmanager
    def tag_wrapper(tags):
        _tags.extend(tags.items())
        try:
            yield
        finally:
            for item in tags.items():
                _tags.remove(item)

    monkeypatch.setitem(sys.modules, "pyroscope", types.SimpleNamespace(tag_wrapper=tag_wrapper))
    monkeypatch.setattr(profiling, "_started", True)
    labels.clear()
    yield


def test_the_profiler_stays_off_without_its_settings(monkeypatch):
    monkeypatch.delenv("PYROSCOPE_SERVER", raising=False)
    monkeypatch.setattr(profiling, "_started", False)
    assert profiling.start("web") is False
    with profiling.endpoint("/x/"):
        pass  # a no-op, not an error


@pytest.mark.django_db
def test_a_view_samples_carry_its_route(client, settings, fake_pyroscope):
    settings.ROOT_URLCONF = __name__
    assert client.get("/things/7/").status_code == 200
    assert labels == [[("endpoint", "/things/{pk}/")]]
    assert _tags == []  # taken off again


def test_unmatched_paths_are_not_transactions():
    """The SDK names a request no route matched by its URL (source "url")."""
    keep = observability.before_send_transaction

    def txn(name, source, op="http.server"):
        return {"transaction": name, "transaction_info": {"source": source}, "contexts": {"trace": {"op": op}}}

    assert keep(txn("/backup.sql.gz", "url"), {}) is None
    assert keep(txn("/things/{pk}/", "route"), {}) is not None
    assert keep(txn("/mcp", "route"), {}) is not None
    # Not a request: a task or a tool named some other way stays.
    assert keep(txn("sync", "url", op="task"), {}) is not None


def _blocked_on_a_lock(seconds):
    import time

    time.sleep(seconds)


def _wait_for_wall_clock():
    import threading

    for thread in threading.enumerate():
        if thread.name == "wall-clock-sampler":
            thread.join(2)
    profiling._upload_queue.join()


def test_wall_clock_endpoints_record_where_the_time_went(monkeypatch):
    """CPU samples miss a request that waits; the wall-clock sampler sees the
    frame it waited in, weighted by how long."""
    from observability import profiling

    sent = []
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    with profiling.wall_clock("/o/token/"):
        _blocked_on_a_lock(0.2)
    _wait_for_wall_clock()
    [(name, stacks, start, end)] = sent
    assert name == "/o/token/"
    waited = sum(s for stack, s in stacks.items() if stack.endswith("_blocked_on_a_lock"))
    assert 0.12 < waited < 0.35
    assert 0.19 < end - start < 1


def test_other_endpoints_are_not_wall_clock_sampled(monkeypatch):
    from observability import profiling

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: pytest.fail("sampled"))
    with profiling.wall_clock("/somewhere/else/"):
        pass
    with profiling.wall_clock(None):
        pass


def test_wall_clock_profiles_go_to_pyroscope_as_the_wall_type(monkeypatch):
    import urllib.parse
    from collections import Counter

    from observability import profiling

    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b""

    def urlopen(request, timeout):
        requests.append(request)
        return Response()

    monkeypatch.setenv("PYROSCOPE_SERVER", "https://pyro.example/pyroscope/")
    monkeypatch.setenv("PYROSCOPE_PASSWORD", "pw")
    monkeypatch.setattr(profiling, "_tags", {"component": "web", "release": "r1"})
    monkeypatch.setattr(profiling.urllib.request, "urlopen", urlopen)
    profiling.send_wall("/o/token/", Counter({"a;b": 1.25, "a;c": 0.0001}), 100.0, 101.3)
    [request] = requests
    url = urllib.parse.urlsplit(request.full_url)
    query = dict(urllib.parse.parse_qsl(url.query))
    assert url.path == "/pyroscope/ingest"
    assert query["name"] == f"{profiling.SERVICE}.wall{{component=web,endpoint=/o/token/,release=r1}}"
    assert (query["from"], query["until"], query["sampleRate"]) == ("100", "101", "1000")
    assert request.data == b"a;b 1250"  # under a millisecond is dropped
    assert request.get_header("Authorization").startswith("Basic ")


def test_the_sync_api_lock_users_are_wall_clock_sampled_under_their_route_names():
    """WALL_CLOCK_ENDPOINTS names them as route_name() does, or they'd never
    match."""
    from django.test import RequestFactory

    for url, name in [
        ("/api/sync/changes", "/api/sync/changes"),
        ("/api/devices/0b9c1c4e-8a52-4a8e-9a43-0c5f3c0e6b11/ack", "/api/devices/{device_id}/ack"),
        ("/o/token/", "/o/token/"),
    ]:
        assert profiling.route_name(RequestFactory().post(url)) == name
        assert name in profiling.WALL_CLOCK_ENDPOINTS
    assert "POST /mcp" in profiling.WALL_CLOCK_ENDPOINTS


def test_fold_coroutine_follows_awaits_to_the_future():
    import asyncio

    async def inner(gate):
        await gate

    async def outer(gate):
        await inner(gate)

    async def go():
        gate = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(outer(gate))
        await asyncio.sleep(0)
        folded = profiling.fold_coroutine(task.get_coro())
        gate.set_result(None)
        await task
        return folded

    folded = asyncio.run(go())
    parts = folded.split(";")
    assert parts[0].endswith("outer") and parts[1].endswith("inner")
    assert parts[2].startswith("<") and parts[2] != "<NoneType>"


@pytest.mark.django_db(transaction=True)
def test_mcp_requests_are_labelled_and_sampled_by_wall_clock(monkeypatch):
    """The MCP app is outside Django's middleware, so config/asgi.py labels
    it: the token check's thread carries `POST /mcp`, the tool's thread its
    tool name, and the wall-clock profile follows the request's tasks and
    both threads."""
    import threading

    from apps.mcp_server import tools
    from apps.mcp_server.tests.conftest import oauth_token
    from apps.mcp_server.tests.test_transport import post
    from apps.users.models import User

    seen = []  # (thread, tags) whenever a label goes on

    @contextmanager
    def tag_wrapper(tags):
        seen.append((threading.get_ident(), dict(tags)))
        yield

    sent = []
    monkeypatch.setitem(sys.modules, "pyroscope", types.SimpleNamespace(tag_wrapper=tag_wrapper))
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    monkeypatch.setattr(profiling._TaskSampler, "interval", 0.005)

    slow = tools._run

    def run_slowly(*args):
        import time

        time.sleep(0.1)  # long enough for the sampler to see the tool thread
        return slow(*args)

    monkeypatch.setattr(tools, "_run", run_slowly)
    token = oauth_token(User.objects.create_user("aaron"))
    called = post(token, "tools/call", {"name": "list_files", "arguments": {}})
    assert called.status_code == 200, called.text
    _wait_for_wall_clock()

    labels = [tags["endpoint"] for _, tags in seen]
    assert "POST /mcp" in labels and "tool list_files" in labels
    # (oauth_token() fetched the token through /o/token/, sampled too.)
    [(name, stacks, start, end)] = [s for s in sent if s[0] == "POST /mcp"]
    assert any(stack.startswith("<thread>;") and "run_slowly" in stack for stack in stacks)
    assert any(not stack.startswith("<thread>;") for stack in stacks)


def test_mcp_requests_are_not_sampled_while_the_profiler_is_off(monkeypatch):
    import asyncio

    monkeypatch.setattr(profiling, "_started", False)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: pytest.fail("sampled"))
    ran = []

    async def app(scope, receive, send):
        ran.append(profiling._request.get())

    asyncio.run(profiling.serve_asgi("POST /mcp", app, {}, None, None))
    assert ran == [None]


def test_long_requests_send_what_they_have_as_they_go(monkeypatch):
    import time

    sent = []
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    monkeypatch.setattr(profiling, "WALL_CLOCK_FLUSH_SECONDS", 0.05)
    with profiling.wall_clock("/o/token/"):
        _blocked_on_a_lock(0.2)
    _wait_for_wall_clock()
    assert len(sent) >= 3
    # Each window starts where the last one ended.
    for (_, _, _, end), (_, _, start, _) in zip(sent, sent[1:]):
        assert start == end
    assert time.time() - sent[0][2] < 5


def _phase_a(seconds):
    import time

    time.sleep(seconds)


def _phase_b(seconds):
    import time

    time.sleep(seconds)


def test_flush_upload_time_is_not_credited_to_stacks(monkeypatch):
    """A slow Pyroscope upload during a periodic flush must neither stall
    sampling nor attribute its own duration to the next sampled stack."""
    import time

    sent = []
    slow_once = [True]

    def slow_send(*args):
        if slow_once[0]:
            slow_once[0] = False
            time.sleep(0.15)
        sent.append(args)

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", slow_send)
    monkeypatch.setattr(profiling, "WALL_CLOCK_FLUSH_SECONDS", 0.04)
    with profiling.wall_clock("/o/token/"):
        _phase_a(0.16)
        _phase_b(0.06)
    _wait_for_wall_clock()

    a_seconds = sum(s for _, stacks, _, _ in sent for k, s in stacks.items() if k.endswith("_phase_a"))
    b_seconds = sum(s for _, stacks, _, _ in sent for k, s in stacks.items() if k.endswith("_phase_b"))
    assert 0.10 < a_seconds < 0.25
    assert b_seconds < 0.12

    # Even if send() itself blocks on the sampler thread, resetting `last`
    # afterwards ensures that pause is not credited to the next sample.
    direct = []
    blocked_once = [True]

    def slow_enqueue(name, stacks, start, end):
        if blocked_once[0] and stacks:
            blocked_once[0] = False
            time.sleep(0.15)
        if stacks:
            direct.append((name, stacks, start, end))
        return True

    monkeypatch.setattr(profiling, "_enqueue_wall", slow_enqueue)
    with profiling.wall_clock("/o/token/"):
        _phase_a(0.16)
        _phase_b(0.06)
    _wait_for_wall_clock()

    b_direct = sum(s for _, stacks, _, _ in direct for k, s in stacks.items() if k.endswith("_phase_b"))
    assert b_direct < 0.12


def test_mcp_asgi_collapses_unknown_http_methods_to_other(monkeypatch):
    import asyncio

    from config import asgi

    seen = []

    async def fake_mcp_app(scope, receive, send):
        current = profiling._request.get()
        seen.append((current.endpoint, isinstance(current, profiling._TaskSampler)))

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: None)
    app = asgi.build(fake_mcp_app)

    async def go():
        for method in ("POST", "GET", "DELETE", "PROPFIND", "BOGUS"):
            await app({"type": "http", "path": "/mcp", "method": method}, None, None)
            assert profiling._request.get() is None

    asyncio.run(go())
    _wait_for_wall_clock()
    assert seen == [
        ("POST /mcp", True),
        ("GET /mcp", False),
        ("DELETE /mcp", False),
        ("OTHER /mcp", False),
        ("OTHER /mcp", False),
    ]


def test_blocked_uploads_drop_without_piling_up_threads(monkeypatch):
    """When Pyroscope hangs, profiles queue up to WALL_CLOCK_QUEUE_SIZE and
    newer ones drop; no extra uploader threads are spawned and sampler threads
    still exit at once."""
    import threading
    from collections import Counter

    entered = threading.Event()
    release = threading.Event()
    delivered = []

    def blocked_send(*args):
        entered.set()
        release.wait(5)
        delivered.append(args)

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", blocked_send)
    try:
        assert profiling._enqueue_wall("/o/token/", Counter({"a": 0.05}), 1.0, 2.0) is True
        assert entered.wait(2)

        def uploaders():
            return [t for t in threading.enumerate() if t.name == "wall-clock-uploader"]

        assert len(uploaders()) == 1

        results = [
            profiling._enqueue_wall("/o/token/", Counter({f"s{i}": 0.05}), 1.0, 2.0)
            for i in range(profiling.WALL_CLOCK_QUEUE_SIZE + 5)
        ]
        assert results.count(True) == profiling.WALL_CLOCK_QUEUE_SIZE
        assert results.count(False) == 5
        assert len(uploaders()) == 1

        # A request finishing while uploads are blocked does not leave its
        # sampler thread parked on the network.
        with profiling.wall_clock("/o/token/"):
            _blocked_on_a_lock(0.05)
        for thread in threading.enumerate():
            if thread.name == "wall-clock-sampler":
                thread.join(1)
                assert not thread.is_alive()
    finally:
        release.set()
        _wait_for_wall_clock()

    assert len(delivered) == 1 + profiling.WALL_CLOCK_QUEUE_SIZE


def test_at_most_one_wall_clock_sampler_per_endpoint(monkeypatch):
    import asyncio
    import threading

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: None)

    def samplers():
        return [t for t in threading.enumerate() if t.name == "wall-clock-sampler"]

    with profiling.wall_clock("/o/token/"):
        assert len(samplers()) == 1
        with profiling.wall_clock("/o/token/"):
            assert len(samplers()) == 1
    _wait_for_wall_clock()

    # Concurrent ASGI requests on POST /mcp: the first samples, the second
    # still carries the label without starting a second sampler.
    seen = []

    async def go():
        gate = asyncio.Event()
        both = asyncio.Event()

        async def app(scope, receive, send):
            seen.append(type(profiling._request.get()))
            if len(seen) == 2:
                both.set()
            await gate.wait()

        t1 = asyncio.create_task(profiling.serve_asgi("POST /mcp", app, {}, None, None))
        t2 = asyncio.create_task(profiling.serve_asgi("POST /mcp", app, {}, None, None))
        await asyncio.wait_for(both.wait(), 2)
        assert len(samplers()) == 1
        gate.set()
        await asyncio.gather(t1, t2)

    asyncio.run(go())
    _wait_for_wall_clock()
    assert seen == [profiling._TaskSampler, profiling._Labelled]
    assert "POST /mcp" not in profiling._active_endpoints


def test_serve_asgi_resets_request_context_if_sampler_start_fails(monkeypatch):
    import asyncio

    def boom(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling._TaskSampler, "start", boom)

    async def app(scope, receive, send):
        pytest.fail("app should not run when sampler.start raises")

    with pytest.raises(RuntimeError, match="can't start new thread"):
        asyncio.run(profiling.serve_asgi("POST /mcp", app, {}, None, None))
    assert profiling._request.get() is None
    assert "POST /mcp" not in profiling._active_endpoints
