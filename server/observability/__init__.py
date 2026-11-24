"""Error tracking, request tracing, and logs, sent to GlitchTip.

GlitchTip (self-hosted at errors.crowder.cloud, Sentry SDK compatible) gets:
- errors, with the user's id and username;
- a transaction per web, sync API, and MCP request, with spans for SQL,
  S3, outgoing HTTP, templates, and each MCP tool call. The native app's
  requests carry its trace, so a sync on the phone and the server's work
  for it are one trace;
- Python log records at INFO and above, linked to the trace they ran in.

Requests no route matches (scanners after /backup.sql.gz and the like) are
not sent as transactions: thousands of one-off URLs buried the real
endpoints. Their errors still are.

Profiles go to Pyroscope (profiling.py), labelled with the same endpoint
names.

Off unless SENTRY_DSN is set, so tests and local runs send nothing.
config/settings.py calls init() once per worker.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any

import sentry_sdk
from asgiref.sync import iscoroutinefunction, markcoroutinefunction
from sentry_sdk.integrations.mcp import MCPIntegration

from observability import profiling

# Polled health checks, static files (whitenoise), the service worker, and
# streams that stay open for minutes (a list's live updates, the native app's
# sync stream): tracing them would bury the requests that matter.
_UNTRACED = re.compile(
    r"^/(healthz|favicon\.ico|sw\.js)$|^/static/|^/l/[0-9a-f-]+/events$|^/api/sync/stream/?$"
)

# Our own services; trace headers are never sent anywhere else (S3, Pocket ID).
_DEFAULT_TRACE_TARGETS = [r"^https://vjournal\.crowdersoup\.com", r"^http://(localhost|127\.0\.0\.1)(:\d+)?/"]


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def traces_sampler(ctx: dict[str, Any]) -> float:
    """Trace everything except health checks and live streams; keep a parent's decision."""
    if ctx.get("parent_sampled") is not None:
        return float(ctx["parent_sampled"])
    path = (ctx.get("asgi_scope") or {}).get("path") or (ctx.get("wsgi_environ") or {}).get("PATH_INFO") or ""
    if _UNTRACED.match(path):
        return 0.0
    return _env_float("SENTRY_TRACES_SAMPLE_RATE", 1.0)


# The MCP server wraps a tool's exception in this and logs it at ERROR. Every
# tool bug would then be one issue named after the wrapper, so the tool
# wrapper (apps/mcp_server/tools.py) reports the real exception instead and
# the wrapper's event is dropped.
_WRAPPER_EXCEPTIONS = frozenset({"UnexpectedToolError"})


def before_send(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    values = (event.get("exception") or {}).get("values") or []
    if values and values[-1].get("type") in _WRAPPER_EXCEPTIONS:
        return None
    return event


def before_send_transaction(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    """Drop server transactions for paths no route matched. The SDK names
    those by their raw URL (source "url"), so each scanner probe became its
    own transaction group."""
    source = (event.get("transaction_info") or {}).get("source")
    op = ((event.get("contexts") or {}).get("trace") or {}).get("op")
    if op == "http.server" and source == "url":
        return None
    return event


def init(component: str = "web", **overrides: Any) -> bool:
    """Start the SDK for this process, and the profiler (profiling.py).
    Returns False (and sends nothing to GlitchTip) without a DSN."""
    profiling.start(component)
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn and "dsn" not in overrides:
        return False
    targets = [t.strip() for t in os.environ.get("SENTRY_TRACE_TARGETS", "").split(",") if t.strip()]
    options: dict[str, Any] = {
        "dsn": dsn,
        "environment": os.environ.get("SENTRY_ENVIRONMENT", "production"),
        "release": os.environ.get("SENTRY_RELEASE") or None,
        "server_name": component,
        "traces_sampler": traces_sampler,
        "before_send": before_send,
        "before_send_transaction": before_send_transaction,
        "trace_propagation_targets": targets or _DEFAULT_TRACE_TARGETS,
        # GlitchTip reads transactions, not the streamed span format, and has
        # no sessions.
        "trace_lifecycle": "static",
        "auto_session_tracking": False,
        "enable_logs": True,
        # send_default_pii stays off: no cookies, auth headers, or IPs.
        # Note text never leaves: request bodies aren't sent.
        "max_request_body_size": "never",
        # The SDK's MCP integration patches the MCP server at init, after
        # apps/mcp_server/tools.py has registered its tools, so it would
        # record nothing. tools.tool() makes the tool spans itself.
        "disabled_integrations": [MCPIntegration()],
    }
    options.update(overrides)
    sentry_sdk.init(**options)
    sentry_sdk.set_tag("component", component)
    return True


def user_info(user: Any) -> dict[str, str] | None:
    """Who a signed-in user is, and nothing more: id and username."""
    if not getattr(user, "is_authenticated", False):
        return None
    return {"id": str(user.pk), "username": user.get_username()}


def set_user(user: Any) -> None:
    """Name the user on this request's events, for code that authenticates
    itself (the sync API's bearer tokens, MCP tools)."""
    info = user_info(user)
    if info and sentry_sdk.is_initialized():
        sentry_sdk.set_user(info)


class UserMiddleware:
    """Tags this request's events with the signed-in (session) user.

    Read when an event is sent, so it's whoever the request ended up as."""

    # Both, so Django doesn't hop threads around it under ASGI.
    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        self.async_mode = iscoroutinefunction(get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    def __call__(self, request):
        if sentry_sdk.is_initialized():
            sentry_sdk.get_isolation_scope().add_event_processor(_user_processor(request))
        if self.async_mode:
            return self._acall(request)
        return self.get_response(request)

    async def _acall(self, request):
        return await self.get_response(request)


def _user_processor(request):
    def add_user(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
        if event.get("user"):
            return event
        user = getattr(request, "user", None)
        if user is None:
            return event
        from django.db import DatabaseError, close_old_connections, connection
        from django.utils.functional import LazyObject, empty

        is_unevaluated = isinstance(user, LazyObject) and user._wrapped is empty
        if is_unevaluated:
            exc_info = hint.get("exc_info")
            if exc_info and isinstance(exc_info[1], DatabaseError):
                # Don't open another DB connection while reporting a DB/pool error.
                return event
            had_conn = connection.connection is not None
            try:
                info = user_info(user)
            finally:
                # Django's ASGI exception handler runs response_for_exception on
                # a thread_sensitive=False thread where request_finished won't
                # close a connection opened here.
                if not had_conn and not connection.in_atomic_block:
                    close_old_connections()
        else:
            info = user_info(user)
        if info:
            event["user"] = info
        return event

    return add_user


class TraceIdFilter(logging.Filter):
    """Adds `trace_id` to every record ("-" outside a trace), for the stdout format."""

    def filter(self, record: logging.LogRecord) -> bool:
        span = sentry_sdk.get_current_span()
        record.trace_id = span.trace_id if span is not None else "-"
        return True


def browser_context(request) -> dict[str, Any]:
    """Template context for templates/base.html: the browser SDK's settings,
    and this request's trace so the page load joins it. Empty (no script)
    unless SENTRY_BROWSER_DSN is set."""
    dsn = os.environ.get("SENTRY_BROWSER_DSN", "").strip()
    if not dsn:
        return {}
    return {
        "telemetry": {
            "dsn": dsn,
            "release": os.environ.get("SENTRY_RELEASE", ""),
            "environment": os.environ.get("SENTRY_ENVIRONMENT", "production"),
            "traceparent": sentry_sdk.get_traceparent() or "",
            "baggage": sentry_sdk.get_baggage() or "",
        }
    }

