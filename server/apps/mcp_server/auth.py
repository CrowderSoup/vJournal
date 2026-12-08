"""Checks MCP clients' OAuth access tokens against django-oauth-toolkit.

The tokens are issued by this same app (/o), so there's no network hop: look
the token up by its hash, check expiry, scope, audience, and that the person
is still active, and hand the MCP SDK an AccessToken whose subject is their
user id. Tools then act as that person (apps/mcp_server/tools.py).
"""

from __future__ import annotations

import hashlib

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import close_old_connections
from mcp.server.auth.provider import AccessToken
from oauth2_provider.models import get_access_token_model

from observability import profiling

SCOPE = "vjournal"


class DjangoTokenVerifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        # Not thread_sensitive: the MCP app isn't behind Django's ASGI handler,
        # so there's no per-request thread, and a thread-sensitive call would
        # queue on the one thread every MCP request shares. A slow tool would
        # then hold up every other client's token check.
        return await sync_to_async(_verify, thread_sensitive=False)(token)


def _verify(token: str) -> AccessToken | None:
    close_old_connections()  # see apps/mcp_server/tools.py:_call
    try:
        # Labelled with the request ("POST /mcp", config/asgi.py).
        with profiling.request_thread():
            return _lookup(token)
    finally:
        close_old_connections()


def _lookup(token: str) -> AccessToken | None:
    Model = get_access_token_model()
    checksum = hashlib.sha256(token.encode()).hexdigest()
    found = Model.objects.select_related("user", "application").filter(token_checksum=checksum).first()
    if found is None or found.user is None or not found.user.is_active:
        return None
    if not found.is_valid([SCOPE]):
        return None
    if not found.allows_audience(settings.MCP_RESOURCE_URL):
        return None
    return AccessToken(
        token=token,
        client_id=found.application.client_id if found.application else "",
        scopes=found.scope.split(),
        expires_at=int(found.expires.timestamp()) if found.expires else None,
        subject=str(found.user.pk),
    )
