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
