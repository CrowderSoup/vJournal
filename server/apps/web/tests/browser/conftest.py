"""Browser tests: a headless Chromium driving the real ASGI app.

The site runs under uvicorn in production (Dockerfile), and live list updates
are an async server-sent-events stream that only works under ASGI. So these
tests don't use pytest-django's live_server (a WSGI server): the `server`
fixture runs config.asgi under uvicorn on a thread, against the test
database.

Every test in this directory is marked `browser`. Where Chromium isn't
installed they skip, unless VJ_REQUIRE_BROWSER=1 is set (CI, so a missing
browser fails loudly instead of passing quietly). Run only these with
`uv run pytest -m browser`, or leave them out with `-m "not browser"`.
`uv run playwright install chromium` installs the browser.

Pages load nothing from the internet. Static files come straight from the
source tree (finders), so a stale `collectstatic` can't shadow them, and any
request to another host is aborted.

Playwright's sync API runs an event loop on this thread while it is started.
The page fixture starts and stops it itself, so the loop never outlives a
test and asyncio.run() keeps working in the rest of the suite.
"""

import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import Client

# Playwright's loop makes Django refuse ORM calls from the test body. The
# tests and the server thread don't share connections, so this is safe.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

HERE = Path(__file__).parent


def _chromium_installed():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


def pytest_collection_modifyitems(config, items):
    mine = [item for item in items if HERE in Path(str(item.path)).parents]
    for item in mine:
        item.add_marker(pytest.mark.browser)
    if not mine or os.environ.get("VJ_REQUIRE_BROWSER") == "1":
        return
    if not _chromium_installed():
        skip = pytest.mark.skip(reason="Chromium not installed (uv run playwright install chromium)")
        for item in mine:
            item.add_marker(skip)


@pytest.fixture
def server(transactional_db, settings):
    """The ASGI app under uvicorn, on a free port. Yields its base URL."""
    import uvicorn

    from apps.files import events
    from config.asgi import build, make_mcp_app

    # Plain http on 127.0.0.1: secure-only cookies wouldn't be sent.
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False

    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None):
            # The live-updates listener belongs to this thread's loop.
            await events._broker.aclose()
            await super().shutdown(sockets)

        def install_signal_handlers(self):  # not the main thread
            pass

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(build(make_mcp_app()), lifespan="off", log_level="warning")
    uv = Server(config)
    thread = threading.Thread(target=uv.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not uv.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("uvicorn didn't start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        # Open event streams would otherwise hold the shutdown for minutes.
        uv.force_exit = True
        uv.should_exit = True
        thread.join(10)
        sock.close()


def _route(route, base):
    url = route.request.url
    if not url.startswith(base):
        route.abort()
        return
    path = urlparse(url).path
    if path.startswith(settings.STATIC_URL):
        found = finders.find(path.removeprefix(settings.STATIC_URL))
        if found:
            route.fulfill(path=found)
        else:
            route.fulfill(status=404)
        return
    route.continue_()


def _launch_kwargs(config):
    """The pytest-playwright flags these tests honor (its own fixtures aren't used)."""
    kwargs = {}
    if config.getoption("--headed"):
        kwargs["headless"] = False
    if slowmo := config.getoption("--slowmo"):
        kwargs["slow_mo"] = slowmo
    return kwargs


@pytest.fixture
def browser(request):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**_launch_kwargs(request.config))
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def open_as(browser, server):
    """open_as(user) -> a new page, in its own browser context, signed in as `user`.

    Each call is a separate context, like a second device."""
    contexts = []

    def open_as(user):
        client = Client()
        client.force_login(user)
        context = browser.new_context(base_url=server)
        contexts.append(context)
        context.add_cookies([{
            "name": settings.SESSION_COOKIE_NAME,
            "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": server,
        }])
        context.route("**/*", lambda route: _route(route, server))
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        page.js_errors = errors
        return page

    yield open_as
    for context in contexts:
        context.close()
