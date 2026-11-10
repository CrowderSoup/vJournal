"""Server-sent events for an open list page.

GET /l/<id>/events streams `revision` events whenever the list changes; the
page then fetches its items (static/web/app.js). Each event re-checks that
the viewer can still read the list, and the stream ends with a `gone` event
when they can't. Streams end after STREAM_SECONDS anyway and EventSource
reconnects, so a proxy timeout or a long-forgotten tab never matters.
"""

from __future__ import annotations

import asyncio
import time

from asgiref.sync import sync_to_async
from django.contrib.auth.decorators import login_required
from django.db import close_old_connections
from django.http import Http404, StreamingHttpResponse

from apps.files import events, permissions
from apps.files.models import File

HEARTBEAT_SECONDS = 20
STREAM_SECONDS = 300


@login_required
async def list_events(request, file_id):
    user = await request.auser()
    file = await sync_to_async(_readable_file)(user, file_id)
    if file is None:
        raise Http404
    response = StreamingHttpResponse(_stream(user, file), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


async def _stream(user, file):
    deadline = time.monotonic() + STREAM_SECONDS
    async with events.subscribe(file.id) as queue:
        # The revision now, read after subscribing so no edit falls in a gap,
        # and so a page that was loaded a while ago catches up.
        current = await sync_to_async(_readable_file)(user, file.id)
        if current is None:
            yield "event: gone\ndata: \n\n"
            return
        yield f"retry: 3000\nevent: revision\ndata: {current.revision}\n\n"
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                revision = await asyncio.wait_for(queue.get(), timeout=min(HEARTBEAT_SECONDS, remaining))
            except TimeoutError:
                yield ": ping\n\n"
                continue
            current = await sync_to_async(_readable_file)(user, file.id)
            if current is None:
                yield "event: gone\ndata: \n\n"
                return
            yield f"event: revision\ndata: {current.revision if revision is events.RESYNC else revision}\n\n"


def _readable_file(user, file_id) -> File | None:
    try:
        file = File.objects.filter(pk=file_id, kind=File.Kind.LIST).select_related("folder").first()
        if file is None or not permissions.can_read(user, file):
            return None
        return file
    finally:
        # A stream lives for minutes on its own thread. Don't let it hold a
        # database connection between checks: the cluster has ~22 for every
        # app, and each open phone would keep one.
        close_old_connections()
