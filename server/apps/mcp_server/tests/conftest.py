"""Drive the MCP server the way the claude.ai connector does.

`connect(user)` registers a client (RFC 7591), has `user` approve it on the
consent page, swaps the code for a token with PKCE, and returns an McpClient
that calls tools over streamable HTTP through config.asgi, Django and all.
"""

import asyncio
import base64
import hashlib
import json
import secrets
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from django.test import Client

REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"
RESOURCE = "http://testserver/mcp"


def oauth_token(user, *, scope="vjournal", resource=RESOURCE) -> str:
    return oauth_tokens(user, scope=scope, resource=resource)["access_token"]


def oauth_tokens(user, *, scope="vjournal", resource=RESOURCE) -> dict:
    """The token response, plus the client_id it was issued to."""
    browser = Client()
    reg = browser.post(
        "/o/register/",
        data=json.dumps(
            {
                "client_name": "Claude",
                "redirect_uris": [REDIRECT_URI],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        ),
        content_type="application/json",
    )
    assert reg.status_code == 201, reg.content
    client_id = reg.json()["client_id"]

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": scope,
        "state": "st-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": resource,
    }
    browser.force_login(user)
    consent = browser.get("/o/authorize/", params)
    assert consent.status_code == 200, consent.content
    approved = browser.post("/o/authorize/", {**params, "allow": "Authorize"})
    assert approved.status_code == 302, approved.content
    code = parse_qs(urlparse(approved["Location"]).query)["code"][0]

    token = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": resource,
        },
    )
    assert token.status_code == 200, token.content
    return {**token.json(), "client_id": client_id}


class McpError(Exception):
    pass


class McpClient:
    def __init__(self, token: str | None):
        self.token = token
        self._id = 0

    def raw(self, method: str, params: dict | None = None, *, token: str | None = "default") -> httpx.Response:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        bearer = self.token if token == "default" else token
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        return asyncio.run(_request("POST", "/mcp", json=body, headers=headers))

    def call(self, tool: str, **arguments):
        resp = self.raw("tools/call", {"name": tool, "arguments": arguments})
        assert resp.status_code == 200, resp.text
        result = resp.json()["result"]
        if result.get("isError"):
            raise McpError(result["content"][0]["text"])
        return result["structuredContent"]["result"]


async def _request(method, path, **kwargs) -> httpx.Response:
    from config.asgi import build, make_mcp_app

    mcp_app = make_mcp_app()
    async with _lifespan(mcp_app):
        transport = httpx.ASGITransport(app=build(mcp_app))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            return await http.request(method, path, **kwargs)


@asynccontextmanager
async def _lifespan(app):
    async with app.router.lifespan_context(app):
        yield


def get(path: str) -> httpx.Response:
    return asyncio.run(_request("GET", path))


@pytest.fixture
def connect(transactional_db):
    """Tools run in a worker thread, so tests need committed data."""

    def make(user, **kwargs) -> McpClient:
        return McpClient(oauth_token(user, **kwargs))

    return make
