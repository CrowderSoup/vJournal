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
