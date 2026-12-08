"""One ASGI app for everything: Django, plus the MCP server at /mcp.

/mcp and its OAuth protected-resource metadata (RFC 9728) go to the MCP app
(apps/mcp_server/tools.py); every other path goes to Django, including the
OAuth authorization server at /o that issues the MCP tokens. Lifespan events
go to the MCP app, which needs them to start its session manager; Django
doesn't take them.

Run with: uvicorn config.asgi:application
"""

import os

from asgiref.sync import SyncToAsync, ThreadSensitiveContext
from django.core.asgi import get_asgi_application
from django.db import connections

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_app = get_asgi_application()

from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from apps.mcp_server.tools import server  # noqa: E402
from observability import profiling  # noqa: E402

MCP_PATHS = ("/mcp", "/mcp/")
MCP_PREFIXES = ("/.well-known/oauth-protected-resource",)
MCP_METHODS = frozenset({"GET", "POST", "DELETE", "HEAD", "OPTIONS"})


def make_mcp_app():
    """A fresh MCP app. Its session manager starts once per instance, so tests
    build their own."""
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        # Stateless and plain JSON: any worker can answer any request, and no
        # tool needs to push messages back to the client.
        stateless_http=True,
        json_response=True,
        # DNS-rebinding protection is for servers on localhost. This one is
        # public behind kamal-proxy, which only routes vJournal's own hostname
        # here, and every request needs an OAuth token.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def build(mcp_app):
    async def application(scope, receive, send):
        if scope["type"] == "lifespan":
            await mcp_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if scope["type"] == "http" and path == "/healthz":
            # Answered here, not in Django: kamal-proxy's probe can carry a
            # Host that ALLOWED_HOSTS would reject.
            await _healthz(send)
            return
        if scope["type"] == "http" and path in MCP_PATHS:
            # Outside Django, so ProfileMiddleware never names these: label
            # them here, as GlitchTip does ("POST /mcp"). Unknown methods share
            # one label so scanners can't blow up Pyroscope cardinality.
            method = scope.get("method", "GET")
            if method not in MCP_METHODS:
                method = "OTHER"
            name = f"{method} {MCP_PATHS[0]}"
            await profiling.serve_asgi(name, mcp_app, scope, receive, send)
            return
        if scope["type"] == "http" and path.startswith(MCP_PREFIXES):
            await mcp_app(scope, receive, send)
            return
        await _serve_django(scope, receive, send)

    return application


async def _serve_django(scope, receive, send):
    """Run Django's ASGI handler inside an outer ThreadSensitiveContext so
    abnormal exits (CancelledError, client disconnects or errors in
    send_response that bypass Django's response.close() / request_finished)
    still return any pooled DB connection on the request's worker thread
    before ThreadSensitiveContext shuts that thread down."""
    async with ThreadSensitiveContext() as ctx:
        try:
            await django_app(scope, receive, send)
        except BaseException:
            executor = SyncToAsync.context_to_thread_executor.get(ctx)
            if executor is not None:
                executor.submit(connections.close_all)
            raise


async def _healthz(send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


application = build(make_mcp_app())
