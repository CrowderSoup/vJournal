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


def test_wall_clock_endpoints_record_where_the_time_went(monkeypatch):
    """CPU samples miss a request that waits; the wall-clock sampler sees the
    frame it waited in, weighted by how long."""
    from observability import profiling

    sent = []
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    with profiling.wall_clock("/o/token/"):
        _blocked_on_a_lock(0.2)
    for thread in __import__("threading").enumerate():
        if thread.name == "wall-clock-sampler":
            thread.join(2)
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
