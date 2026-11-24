"""Continuous profiling, sent to Pyroscope (pyroscope.home on the home server).

GlitchTip shows which request was slow and where its time went between SQL,
S3, HTTP and templates. Pyroscope shows the Python underneath: CPU time by
function, and allocations, sampled all the time at low cost.

Every profile carries `service_name` (vjournal), `component`, `release` and
`environment`. While a view or MCP tool runs, its samples also carry
`endpoint`: the same name GlitchTip gives the transaction
(`/lists/{pk}/`, `tool search_notes`). To look into a slow transaction,
filter Pyroscope on that endpoint.

Off unless PYROSCOPE_SERVER and PYROSCOPE_PASSWORD are set, so tests, local
runs, and forks send nothing.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

from asgiref.sync import iscoroutinefunction

log = logging.getLogger(__name__)

SERVICE = "vjournal"

_started = False


def start(component: str) -> bool:
    """Start the profiler in this process (each uvicorn worker is one)."""
    global _started
    server = os.environ.get("PYROSCOPE_SERVER", "").strip()
    password = os.environ.get("PYROSCOPE_PASSWORD", "").strip()
    if _started or not server or not password:
        return False
    try:
        import pyroscope

        pyroscope.configure(
            application_name=SERVICE,
            server_address=server,
            basic_auth_username=os.environ.get("PYROSCOPE_USER", "vsuite"),
            basic_auth_password=password,
            tags={
                "component": component,
                "release": os.environ.get("SENTRY_RELEASE", "") or "unknown",
                "environment": os.environ.get("SENTRY_ENVIRONMENT", "production"),
            },
            mem_enabled=True,
        )
    except Exception:
        # A profiler that won't start must never take the site down with it.
        log.exception("pyroscope didn't start")
        return False
    _started = True
    return True


def started() -> bool:
    return _started


@contextmanager
def endpoint(name: str | None) -> Iterator[None]:
    """Label this thread's samples with `endpoint` while the block runs."""
    if not _started or not name:
        yield
        return
    import pyroscope

    with pyroscope.tag_wrapper({"endpoint": name}):
        yield


def route_name(request) -> str:
    """The route a request matched, named as GlitchTip names its transaction.
    Paths no route matches (mostly scanners) share one label."""
    from sentry_sdk.integrations.django.transactions import LEGACY_RESOLVER

    try:
        route = LEGACY_RESOLVER.resolve(request.path_info, urlconf=getattr(request, "urlconf", None))
    except Exception:
        route = None
    return route or "unmatched"


class ProfileMiddleware:
    """Labels a view's profile samples with its route (route_name).

    Pyroscope labels are per OS thread. Under ASGI a sync view runs in a
    worker thread, not the thread a middleware's __call__ runs in, so the
    label goes on in process_view: it's a plain function, which Django runs
    in that same worker thread, and it calls the view there itself. Async
    views (process_view returns None for them) run on the event loop
    alongside other requests and stay unlabelled rather than mislabelled.
    Keep this last in MIDDLEWARE: later middlewares' process_view wouldn't
    run for the views it calls.
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        if iscoroutinefunction(get_response):
            from asgiref.sync import markcoroutinefunction

            markcoroutinefunction(self)

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not _started or iscoroutinefunction(view_func):
            return None
        with endpoint(route_name(request)):
            return view_func(request, *view_args, **view_kwargs)
