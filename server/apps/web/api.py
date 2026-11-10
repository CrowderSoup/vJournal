"""The vault push API, for keeping a vault and vJournal's copy of it in step
from the machine that has the vault (scripts/push_vault.py, on a timer).

Three steps, so an unchanged vault costs a manifest, not the whole vault:

1. POST /api/vault/plan with a JSON manifest (every file's path, sha256,
   and modified time). The answer is {"needed": [paths]}: the files whose
   bytes vJournal doesn't have.
2. POST /api/vault/push with a tar.gz holding manifest.json and the needed
   files under files/. vJournal syncs it with the rules in apps.files.vault:
   vault changes come in, nothing it couldn't read is deleted, and an empty
   manifest is refused. Add ?dry_run=1 to see what would change. The answer
   is the report, whose "actions" are the changes made in vJournal for the
   caller to make in the vault (write a file, move one to .trash/), each
   with the bytes it should find there first.
3. POST /api/vault/ack with {"done": [...]}: the actions it carried out
   (see apps.files.vault.acknowledge). Ones it skipped come back next time.

Between runs, GET /api/vault/wait?cursor=<push's cursor>&timeout=55 waits
until something changes in vJournal (or the timeout passes) and answers
{"changed": bool, "cursor": ...}, so a client that keeps one open (push_vault
--watch) syncs within seconds of an edit made in vJournal.

All take Authorization: Bearer <token> (manage.py create_api_token) and
act as the token's person. One push at a time per person.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tarfile
import tempfile
from dataclasses import asdict
from functools import wraps
from pathlib import Path

from asgiref.sync import sync_to_async
from django.db import close_old_connections, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.files import events
from apps.files.syncjournal import sync_atomic
from apps.files.vault import VaultError, acknowledge, change_cursor, cursor_after, import_pushed, plan_push
from apps.users.models import ApiToken, User

MAX_PLAN_BYTES = 50 * 1024 * 1024
MAX_PUSH_BYTES = 2 * 1024 * 1024 * 1024
CHUNK = 1024 * 1024


class TooBig(Exception):
    pass


def token_required(view):
    @csrf_exempt
    @require_POST
    @wraps(view)
    def run(request, *args, **kwargs):
        user = _token_user(request)
        if user is None:
            return JsonResponse({"error": "a valid API token is needed"}, status=401)
        try:
            return view(request, user, *args, **kwargs)
        except VaultError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except TooBig:
            return JsonResponse({"error": "too big"}, status=413)

    return run


def _token_user(request):
    """The active person whose API token the request carries, or None."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.startswith(ApiToken.PREFIX):
        return None
    found = ApiToken.objects.select_related("user").filter(token_hash=ApiToken.hash(token.strip())).first()
    if found is None or not found.user.is_active:
        return None
    ApiToken.objects.filter(pk=found.pk).update(last_used_at=timezone.now())
    return found.user


@token_required
def plan(request, user):
    try:
        manifest = json.loads(_read_all(request, MAX_PLAN_BYTES))
    except ValueError:
        return JsonResponse({"error": "the body must be a JSON manifest"}, status=400)
    return JsonResponse({"needed": plan_push(manifest, user)})


@token_required
def push(request, user):
    dry_run = request.GET.get("dry_run") in ("1", "true")
    work = Path(tempfile.mkdtemp(prefix="vjournal-push-"))
    try:
        archive = work / "push.tar.gz"
        with archive.open("wb") as out:
            for chunk in _chunks(request, MAX_PUSH_BYTES):
                out.write(chunk)
        unpacked = work / "unpacked"
        try:
            with tarfile.open(archive, "r:gz") as tar:
                # "data" refuses absolute paths, .., links out, and devices.
                tar.extractall(unpacked, filter="data")
            manifest = json.loads((unpacked / "manifest.json").read_text())
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            return JsonResponse({"error": f"the body must be a tar.gz with manifest.json: {exc}"}, status=400)

        with sync_atomic():
            # One push at a time per person.
            User.objects.select_for_update().filter(pk=user.pk).first()
            # Read before the sync looks at anything, so a change made while
            # it runs is after the cursor and wakes the next wait.
            cursor = change_cursor(user)
            report = import_pushed(manifest, unpacked / "files", user, dry_run=dry_run)
        return JsonResponse({**asdict(report), "summary": report.summary(), "dry_run": dry_run, "cursor": cursor})
    finally:
        shutil.rmtree(work, ignore_errors=True)


@token_required
def ack(request, user):
    try:
        body = json.loads(_read_all(request, MAX_PLAN_BYTES))
    except ValueError:
        return JsonResponse({"error": "the body must be JSON"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "the body must be a JSON object"}, status=400)
    with sync_atomic():
        User.objects.select_for_update().filter(pk=user.pk).first()
        recorded = acknowledge(user, body.get("done"))
    return JsonResponse({"recorded": recorded})


MAX_WAIT_SECONDS = 120


@require_GET
async def wait(request):
    """Long poll: answer when the token's person changes a note in vJournal
    after `cursor`, or after `timeout` seconds with changed: false.

    WhiteNoise is sync-only middleware, so Django runs this through a worker
    thread, and an open wait holds one thread (never a database connection).
    Fine for one sync client per person; worth revisiting for many."""
    user = await sync_to_async(_quietly(_token_user))(request)
    if user is None:
        return JsonResponse({"error": "a valid API token is needed"}, status=401)
    cursor = request.GET.get("cursor", "")
    try:
        timeout = min(max(float(request.GET.get("timeout", 55)), 1), MAX_WAIT_SECONDS)
    except ValueError:
        timeout = 55
    current_cursor = sync_to_async(_quietly(change_cursor))
    async with events.subscribe(events.vault_key(user.pk)) as queue:
        # After subscribing, so a change can't fall between the check and the wait.
        current = await current_cursor(user)
        if cursor_after(cursor, current):
            return JsonResponse({"changed": True, "cursor": current})
        try:
            await asyncio.wait_for(queue.get(), timeout)
        except TimeoutError:
            return JsonResponse({"changed": False, "cursor": current})
    return JsonResponse({"changed": True, "cursor": await current_cursor(user)})


def _quietly(fn):
    """Run fn, then give its database connection back: a wait holds no
    connection while it sleeps (see apps.web.live)."""

    def run(*args):
        try:
            return fn(*args)
        finally:
            close_old_connections()

    return run


def _chunks(request, limit: int):
    total = 0
    while chunk := request.read(CHUNK):
        total += len(chunk)
        if total > limit:
            raise TooBig
        yield chunk


def _read_all(request, limit: int) -> bytes:
    return b"".join(_chunks(request, limit))
