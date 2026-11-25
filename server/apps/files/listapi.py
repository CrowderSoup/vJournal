"""The lists API: read lists and edit their items with an API token.

For agents (apps/users/agents.py): vHub's kitchen screen, a script, a Claude
session. Each call sends `Authorization: Bearer vjt_…`. An agent sees and
edits what its parent can (apps/files/permissions.py), and its edits are
revisions in its own name. docs/LISTS-API.md has the reference.

    GET  /api/v1/lists                  the lists you can open
    GET  /api/v1/lists/<id>             one list: title, revision, items
    POST /api/v1/lists/<id>/ops         {"ops": [...], "base_revision": n?}

The ops are listfmt.apply_op's, the same the web list view sends.
"""

from __future__ import annotations

import json
from datetime import timedelta
from functools import wraps

from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

import observability
from apps.users.models import ApiToken, hash_api_token

from . import listfmt, services, sharing
from .models import File
from .paths import display_path

# last_used_at is for spotting an unused token. An hour is plenty, and saves
# a write on every request.
LAST_USED_RESOLUTION = timedelta(hours=1)
MAX_BODY = 256 * 1024


def _error(status: int, code: str, message: str, **extra) -> JsonResponse:
    return JsonResponse({"error": {"code": code, "message": message, **extra}}, status=status)


def token_user(request):
    """The active user a Bearer API token belongs to, or None."""
    scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not raw.strip():
        return None
    token = (
        ApiToken.objects.select_related("user", "user__parent")
        .filter(token_hash=hash_api_token(raw.strip()))
        .first()
    )
    if token is None or not token.user.is_active:
        return None
    user = token.user
    if user.is_agent and (user.parent is None or not user.parent.is_active):
        return None
    now = timezone.now()
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_RESOLUTION:
        ApiToken.objects.filter(pk=token.pk).update(last_used_at=now)
    return user


def api(view):
    @login_not_required
    @csrf_exempt
    @wraps(view)
    def run(request, *args, **kwargs):
        user = token_user(request)
        if user is None:
            return JsonResponse(
                {"error": {"code": "unauthorized", "message": "send a valid API token as a Bearer token"}},
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        observability.set_user(user)
        try:
            response = view(request, user, *args, **kwargs)
        except File.DoesNotExist:
            response = _error(404, "not_found", "no such list")
        except PermissionDenied as exc:
            response = _error(403, "forbidden", str(exc) or "you can't edit this list")
        except services.Conflict as exc:
            response = _error(409, "conflict", str(exc), revision=exc.current_revision)
        except listfmt.ItemNotFound as exc:
            response = _error(404, "item_not_found", str(exc))
        except listfmt.ListFormatError as exc:
            response = _error(400, "invalid_request", str(exc))
        response["Cache-Control"] = "private, no-store"
        return response

    return run


def _role(user, role: str) -> str:
    # Agents act for their parent but are never an owner.
    return "edit" if user.is_agent and role == "owner" else role


def _state(user, state, **extra) -> dict:
    data = state.as_dict()
    data["path"] = display_path(user.principal, state.file)
    data["can_edit"] = services.can_edit(user, state.file)
    data.update(extra)
    return data


@require_GET
@api
def lists(request, user):
    entries = sharing.visible_files(user.principal)
    return JsonResponse(
        {
            "lists": [
                {**entry.as_dict(), "role": _role(user, entry.role)}
                for entry in entries
                if entry.file.kind == File.Kind.LIST
            ]
        }
    )


@require_GET
@api
def list_detail(request, user, file_id):
    return JsonResponse(_state(user, services.get_list(user, file_id)))


@require_POST
@api
def list_ops(request, user, file_id):
    if len(request.body) > MAX_BODY:
        return _error(413, "too_large", "send fewer edits at once")
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return _error(400, "invalid_request", "the body must be JSON")
    if not isinstance(body, dict):
        return _error(400, "invalid_request", 'send {"ops": [...]}')
    ops = body.get("ops")
    base = body.get("base_revision")
    if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
        return _error(400, "invalid_request", '"ops" must be a list of edits')
    if base is not None and (not isinstance(base, int) or isinstance(base, bool)):
        return _error(400, "invalid_request", '"base_revision" must be a number')
    result = services.edit_list(user, file_id, ops, base_revision=base)
    return JsonResponse(_state(user, result, changed=result.changed, results=result.results))
