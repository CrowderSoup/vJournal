"""What reaches GlitchTip (observability/) from MCP calls, the sync API and
pages. The SDK runs with an in-memory transport; nothing leaves the process."""

import pytest
import sentry_sdk
from django.urls import path

import observability
from apps.files import sharing
from apps.users.models import User
from observability.testing import MemoryTransport

from .conftest import oauth_token
from .test_transport import post


@pytest.fixture
def sent():
    transport = MemoryTransport()
    assert observability.init("web", dsn="https://key@errors.example.test/1", transport=transport)
    yield transport
    sentry_sdk.get_client().flush()
    sentry_sdk.init()  # no DSN: back to sending nothing


@pytest.fixture
def aaron(transactional_db):
    return User.objects.create_user("aaron")


def flush():
    sentry_sdk.get_client().flush()


def test_nothing_starts_without_a_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert observability.init() is False


def test_health_checks_and_live_streams_are_not_traced():
    sample = observability.traces_sampler
    assert sample({"asgi_scope": {"path": "/healthz"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/l/0b0e7a5c-1f0e-4a8e-9a43-3c1d1b1e2f3a/events"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/static/web/app.93b19f53.js"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/sw.js"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/api/sync/stream"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/api/sync/changes"}}) == 1.0
    assert sample({"asgi_scope": {"path": "/notes/Groceries"}}) == 1.0
    assert sample({"parent_sampled": True, "asgi_scope": {"path": "/healthz"}}) == 1.0


def test_a_tool_call_is_a_traced_span_with_its_sql_inside(aaron, sent):
    called = post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert not called.json()["result"].get("isError")
    flush()

    (txn,) = [t for t in sent.items("transaction") if t["transaction"].startswith("/mcp")]
    (tool,) = [s for s in txn["spans"] if s["op"] == "mcp.tool"]
    assert tool["description"] == "list_files"
    sql = [s for s in txn["spans"] if s["op"] == "db" and s.get("parent_span_id") == tool["span_id"]]
    assert sql, "the tool's queries should nest under its span"


def test_a_bug_in_a_tool_is_reported_with_the_user(aaron, sent, monkeypatch):
    def broken(user):
        raise RuntimeError("visible_files broke")

    monkeypatch.setattr(sharing, "visible_files", broken)
    called = post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert called.json()["result"]["isError"]
    flush()

    # One event, for the real exception: not also the MCP server's wrapper.
    (event,) = [e for e in sent.items("event") if e.get("exception")]
    assert event["exception"]["values"][-1]["value"] == "visible_files broke"
    assert event["user"] == {"id": str(aaron.pk), "username": "aaron"}


def test_a_mistake_the_agent_can_fix_is_not_reported(aaron, sent):
    called = post(oauth_token(aaron), "tools/call", {"name": "get_list", "arguments": {"list": "Nope"}})
    assert called.json()["result"]["isError"]
    flush()
    assert not [e for e in sent.items("event") if e.get("exception")]


def boom(request):
    raise RuntimeError("page broke")


urlpatterns = [path("boom/", boom)]


@pytest.mark.django_db
def test_a_page_error_names_the_signed_in_user(client, settings, sent):
    settings.ROOT_URLCONF = __name__
    user = User.objects.create_user("avery")
    client.force_login(user)
    client.raise_request_exception = False
    assert client.get("/boom/").status_code == 500
    flush()

    (event,) = [e for e in sent.items("event") if e.get("exception")]
    assert event["user"] == {"id": str(user.pk), "username": "avery"}
    assert event["tags"]["component"] == "web"
    assert "cookies" not in event.get("request", {})


@pytest.mark.django_db
def test_pages_load_the_browser_sdk_only_with_a_dsn(client, monkeypatch, sent):
    user = User.objects.create_user("avery")
    client.force_login(user)
    monkeypatch.delenv("SENTRY_BROWSER_DSN", raising=False)
    assert b"telemetry.js" not in client.get("/").content

    monkeypatch.setenv("SENTRY_BROWSER_DSN", "https://pub@errors.example.test/2")
    page = client.get("/").content.decode()
    assert 'data-dsn="https://pub@errors.example.test/2"' in page
    # The page load continues this request's trace.
    assert '<meta name="sentry-trace" content="' in page


def test_a_slow_tool_call_is_logged_by_name(aaron, settings, caplog):
    # GlitchTip keeps only aggregate timings; this line (with its trace id)
    # is what says which call was slow.
    settings.MCP_SLOW_TOOL_SECONDS = 0
    with caplog.at_level("WARNING", logger="apps.mcp_server.tools"):
        post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert any(r.getMessage().startswith("MCP tool list_files took ") for r in caplog.records)


def test_a_quick_tool_call_is_not(aaron, caplog):
    with caplog.at_level("WARNING", logger="apps.mcp_server.tools"):
        post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert not [r for r in caplog.records if r.name == "apps.mcp_server.tools"]


def test_user_processor_skips_lazy_user_on_database_error():
    from types import SimpleNamespace

    from django.db import OperationalError
    from django.utils.functional import SimpleLazyObject

    evaluated = []

    def load_user():
        evaluated.append(True)
        return SimpleNamespace(is_authenticated=True, pk=1, get_username=lambda: "aaron")

    request = SimpleNamespace(user=SimpleLazyObject(load_user))
    processor = observability._user_processor(request)
    err = OperationalError("couldn't get a connection after 10.00 sec")
    event = processor({}, {"exc_info": (OperationalError, err, None)})
    assert not evaluated
    assert "user" not in event
