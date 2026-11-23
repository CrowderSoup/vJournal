"""The transport doesn't lose clients: no sessions to go stale across a deploy,
and no one shared thread for a slow call to block."""

import asyncio
import threading
import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.mcp_server.auth import DjangoTokenVerifier
from apps.users.models import User

from .conftest import _lifespan, oauth_token


@pytest.fixture
def aaron(transactional_db):
    return User.objects.create_user("aaron")


def post(token, method, params=None, **headers):
    import httpx

    from config.asgi import build, make_mcp_app

    async def go():
        mcp_app = make_mcp_app()
        async with _lifespan(mcp_app):
            transport = httpx.ASGITransport(app=build(mcp_app))
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
                return await http.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": f"Bearer {token}",
                        **headers,
                    },
                )

    return asyncio.run(go())


def test_a_session_id_from_before_a_restart_is_ignored(aaron):
    # A stateful server forgets its sessions on every deploy and answers the
    # old id with 404, which claude.ai only recovers from by reconnecting.
    token = oauth_token(aaron)
    stale = {"Mcp-Session-Id": uuid.uuid4().hex}
    listed = post(token, "tools/list", **stale)
    assert listed.status_code == 200, listed.text
    assert listed.json()["result"]["tools"]
    called = post(token, "tools/call", {"name": "list_files", "arguments": {}}, **stale)
    assert called.status_code == 200, called.text
    assert not called.json()["result"].get("isError")


def test_tools_need_no_initialize_first(aaron):
    called = post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert called.status_code == 200, called.text
    assert not called.json()["result"].get("isError")


def test_a_busy_thread_doesnt_hold_up_token_checks_or_tools(aaron):
    token = oauth_token(aaron)

    async def go():
        from mcp.server.auth.middleware.auth_context import auth_context_var
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

        from apps.mcp_server.tools import server

        release = threading.Event()
        # Outside Django's request handler, every thread-sensitive call shares
        # one thread. Keep it busy.
        busy = asyncio.ensure_future(sync_to_async(release.wait, thread_sensitive=True)())
        try:
            checked = await asyncio.wait_for(DjangoTokenVerifier().verify_token(token), 10)
            assert checked is not None
            auth_context_var.set(AuthenticatedUser(checked))
            result = await asyncio.wait_for(server.call_tool("list_files", {}), 10)
            assert result
        finally:
            release.set()
            await busy

    asyncio.run(go())


def test_asgi_closes_db_connection_when_django_exits_abnormally(monkeypatch):
    """If Django's ASGIHandler exits via CancelledError or an unhandled error
    in send_response, Django skips response.close() / request_finished. Our
    outer ThreadSensitiveContext in config.asgi must still close the worker
    thread's DB connections before shutting that thread down."""
    import threading

    from django.db import connections

    import config.asgi as asgi_mod

    worker_threads = []
    closed_on = []

    async def failing_django(scope, receive, send):
        await sync_to_async(lambda: worker_threads.append(threading.get_ident()), thread_sensitive=True)()
        raise asyncio.CancelledError

    monkeypatch.setattr(asgi_mod, "django_app", failing_django)
    monkeypatch.setattr(connections, "close_all", lambda: closed_on.append(threading.get_ident()))

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await asgi_mod._serve_django({"type": "http", "path": "/"}, None, None)

    asyncio.run(run())
    assert worker_threads
    assert closed_on == worker_threads


def test_read_only_mcp_tools_run_outside_atomic_block(aaron, monkeypatch):
    """Read-only tools run outside transaction.atomic() so slow non-DB work
    (ONNX embeddings, S3 fetches) can release the pooled DB connection."""
    from django.db import connection

    from apps.files import sharing

    in_atomic = []
    real_visible = sharing.visible_files

    def spy(user, *args, **kwargs):
        in_atomic.append(connection.in_atomic_block)
        return real_visible(user, *args, **kwargs)

    monkeypatch.setattr(sharing, "visible_files", spy)
    called = post(oauth_token(aaron), "tools/call", {"name": "list_files", "arguments": {}})
    assert called.status_code == 200
    assert not called.json()["result"].get("isError")
    assert in_atomic == [False]
