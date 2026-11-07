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

All take Authorization: Bearer <token> (manage.py create_api_token) and
act as the token's person. One push at a time per person.
"""

from __future__ import annotations

import json
import shutil
import tarfile
import tempfile
from dataclasses import asdict
from functools import wraps
from pathlib import Path

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.files.vault import VaultError, acknowledge, import_pushed, plan_push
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
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        found = None
        if scheme.lower() == "bearer" and token.startswith(ApiToken.PREFIX):
            found = ApiToken.objects.select_related("user").filter(token_hash=ApiToken.hash(token.strip())).first()
        if found is None or not found.user.is_active:
            return JsonResponse({"error": "a valid API token is needed"}, status=401)
        ApiToken.objects.filter(pk=found.pk).update(last_used_at=timezone.now())
        try:
            return view(request, found.user, *args, **kwargs)
        except VaultError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except TooBig:
            return JsonResponse({"error": "too big"}, status=413)

    return run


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

        with transaction.atomic():
            # One push at a time per person.
            User.objects.select_for_update().filter(pk=user.pk).first()
            report = import_pushed(manifest, unpacked / "files", user, dry_run=dry_run)
        return JsonResponse({**asdict(report), "summary": report.summary(), "dry_run": dry_run})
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
    with transaction.atomic():
        User.objects.select_for_update().filter(pk=user.pk).first()
        recorded = acknowledge(user, body.get("done"))
    return JsonResponse({"recorded": recorded})


def _chunks(request, limit: int):
    total = 0
    while chunk := request.read(CHUNK):
        total += len(chunk)
        if total > limit:
            raise TooBig
        yield chunk


def _read_all(request, limit: int) -> bytes:
    return b"".join(_chunks(request, limit))
