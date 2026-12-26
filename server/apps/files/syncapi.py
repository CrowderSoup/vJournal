"""Native sync API.

Authentication mirrors the existing MCP verifier: DOT hash, scope, expiry, active
user and RFC8707 audience.
All metadata/content reads use the clock lock for a consistent view. Production
optimization: a materialized snapshot/read transaction rather than a global writer
lock around storage I/O, without weakening watermark or ACL guarantees.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import re
import time
import unicodedata
from functools import wraps

from asgiref.sync import sync_to_async
import observability
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, transaction
from django.db.models import Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce

# (a, b) IN ((x, y), ...). Not exported from django.db.models, but it's what
# Django's own composite primary keys filter with; the ACK tests run it on
# SQLite and Postgres.
from django.db.models.fields.tuple_lookups import Tuple, TupleIn
from django.http import HttpResponseNotAllowed, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from . import collections, editing, events, item_notes, listfmt, names, notes, permissions, pins, sharing, tags
from .models import (
    ChangeLog,
    Collection,
    File,
    SyncDevice,
    SyncFileIdentity,
    SyncFileState,
    validate_name,
)
from .paths import LISTS_ROOT, NOTES_ROOT, shared_folder, sync_path
from .sharing import SHARED_ROOT, UnknownUser, find_user
from .storage import get_store, revision_key
from .syncjournal import metadata, reconcile, sync_atomic

MAX_BYTES = 25 * 1024 * 1024
MAX_JSON = 36 * 1024 * 1024
MAX_COUNTER = (1 << 63) - 1
# Pins an ACK checks per query: two parameters each, well inside SQLite's and
# psycopg's limits.
ACK_PIN_BATCH = 500


class ApiProblem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def oauth_token(request):
    """The request's bearer token if it may use the sync API, else None.

    One query: the token, its user, and whether a revoked device holds its
    refresh family. It runs on every sync request and every stream
    reconnect, and as three round trips it was most of /api/sync/changes'
    CPU and nearly all of /api/sync/stream's. Nothing is cached: a revoked or
    expired token, a deactivated user, or a revoked device stops working on
    the very next request."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    checksum = hashlib.sha256(token.encode()).hexdigest()
    family = Coalesce(
        # The refresh token issued alongside this access token, else the one
        # it was refreshed from (token_family below, as SQL).
        Subquery(
            get_refresh_token_model()
            .objects.filter(access_token=OuterRef("pk"))
            .order_by("pk")
            .values("token_family")[:1]
        ),
        "source_refresh_token__token_family",
    )
    found = (
        get_access_token_model()
        .objects.select_related("user")
        .annotate(
            sync_family=family,
            # SyncDevice.is_revoked. Covers a registry revoke made outside
            # DELETE (admin, shell) and any token minted in the family while
            # DELETE was revoking it.
            sync_family_revoked=Exists(
                SyncDevice.objects.filter(
                    token_family=OuterRef("sync_family"), revoked_at__isnull=False
                )
            ),
        )
        .filter(token_checksum=checksum)
        .first()
    )
    if (
        found is None
        or found.user is None
        or not found.user.is_active
        or not found.is_valid(["vjournal"])
    ):
        return None
    audience = settings.NATIVE_SYNC_RESOURCE_URL
    if not found.allows_audience(audience):
        return None
    if found.sync_family_revoked:
        return None
    return found


def oauth_user(request):
    found = oauth_token(request)
    return None if found is None else found.user


def token_family(access_token):
    """The refresh-token family an access token was issued in, if any."""
    if hasattr(access_token, "sync_family"):
        return access_token.sync_family  # oauth_token() looked it up.
    paired = (
        get_refresh_token_model()
        .objects.filter(access_token=access_token)
        .values_list("token_family", flat=True)
        .first()
    )
    if paired is not None:
        return paired
    source = access_token.source_refresh_token
    return None if source is None else source.token_family


def api(view):
    @login_not_required
    @csrf_exempt
    @wraps(view)
    def run(request, *args, **kwargs):
        if not settings.NATIVE_SYNC_ENABLED:
            return JsonResponse({"error": "native sync is not enabled"}, status=503)
        user = oauth_user(request)
        observability.set_user(user)
        if user is None:
            return JsonResponse(
                {"error": "valid scoped OAuth bearer required"},
                status=401,
                headers={"WWW-Authenticate": 'Bearer scope="vjournal"'},
            )
        try:
            response = view(request, user, *args, **kwargs)
            response["Cache-Control"] = "private, no-store"
            return response
        except ApiProblem as exc:
            return JsonResponse({"error": exc.message}, status=exc.status)
        except File.DoesNotExist:
            return JsonResponse({"error": "not found"}, status=404)
        except PermissionDenied:
            return JsonResponse({"error": "permission denied"}, status=403)
        except (ValidationError, listfmt.ListFormatError, UnknownUser, IntegrityError):
            return JsonResponse(
                {"error": "invalid path, list or collision"}, status=422
            )

    return run


def _json(request):
    try:
        data = request.read(MAX_JSON + 1)
        if len(data) > MAX_JSON:
            raise ApiProblem(413, "request too large")
        body = json.loads(data)
        if not isinstance(body, dict):
            raise ValueError
        return body
    except (ValueError, UnicodeError):
        raise ApiProblem(400, "expected a JSON object") from None


def _counter(raw, status=400):
    if not isinstance(raw, str) or re.fullmatch(r"[0-9]+", raw) is None:
        raise ApiProblem(status, "invalid integer precondition or cursor")
    value = int(raw)
    if value > MAX_COUNTER:
        raise ApiProblem(status, "counter out of range")
    return value


def _preconditions(request):
    tag = request.headers.get("If-Match", "")
    if re.fullmatch(r'"[0-9]+"', tag) is None:
        raise ApiProblem(428, "quoted If-Match revision required")
    return _counter(tag[1:-1], 428), _counter(request.headers.get("X-VJ-Version"), 428)


def _visible(user, file_id):
    file = File.objects.select_related("folder", "owner").filter(pk=file_id).first()
    if file is None or not permissions.can_read(user, file):
        if SyncFileState.objects.filter(user=user, file_id=file_id).exists():
            raise PermissionDenied
        raise File.DoesNotExist
    return file


def _document(user, file, number=None):
    number = file.revision if number is None else number
    image = metadata(user, file, revision=number)
    if image is None:
        raise File.DoesNotExist
    return {
        "meta": image,
        "content": base64.b64encode(
            get_store().get(revision_key(file.id, number))
        ).decode(),
    }


@api
def changes(request, user):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    cursor = _counter(request.GET.get("cursor", "0"))
    limit = _counter(request.GET.get("limit", "100"))
    if not 1 <= limit <= 1000:
        raise ApiProblem(400, "limit must be 1..1000")
    with sync_atomic() as clock:
        reconcile(
            clock
        )  # bootstraps pre-existing files and preserves former recipients
        if cursor < clock.retention_floor:
            raise ApiProblem(410, "cursor expired; snapshot required")
        if cursor > clock.watermark:
            raise ApiProblem(400, "cursor is ahead of server")
        rows = list(
            ChangeLog.objects.filter(
                user=user, seq__gt=cursor, seq__lte=clock.watermark
            )[: limit + 1]
        )
        more = len(rows) > limit
        selected = rows[:limit]
        return JsonResponse(
            {
                "changes": [
                    {"seq": c.seq, "op": c.op, "file": c.metadata} for c in selected
                ],
                "cursor": selected[-1].seq if more else clock.watermark,
                "has_more": more,
            }
        )


@api
def snapshot(request, user):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    with sync_atomic() as clock:
        reconcile(clock)
        images = list(
            SyncFileState.objects.filter(user=user).values_list("metadata", flat=True)
        )
        return JsonResponse({"files": images, "cursor": clock.watermark})


def _portable_path(path):
    if not isinstance(path, str) or not path or len(path.encode()) > 4096:
        raise ApiProblem(422, "invalid path")
    path = unicodedata.normalize("NFC", path)
    parts = path.split("/")
    for part in parts:
        validate_name(part)
        if (
            len(part.encode()) > 255
            or part.lower() in (".vj", ".git")
            or part.endswith((".", " "))
            or re.search(r'[<>:"|?*\\\x00-\x1f\x7f-\x9f]', part)
            or re.fullmatch(
                r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0]
            )
        ):
            raise ApiProblem(422, "path is not portable")
    return path


def _target(user, path, kind):
    """(owner, folder, name) for a path in the native layout
    (apps.files.paths): Notes/<name>, Lists/<name>, or a shared folder
    under Shared/<owner>/. Folders are only for sharing, so Notes/ and
    Lists/ have none, and a new folder is only made inside a shared one."""
    parts = path.split("/")
    if parts[0] in (NOTES_ROOT, LISTS_ROOT):
        if len(parts) != 2:
            raise ApiProblem(422, f"{parts[0]}/ has no folders; folders are for sharing, under {SHARED_ROOT}/")
        if (parts[0] == LISTS_ROOT) != (kind == File.Kind.LIST):
            raise ApiProblem(422, f"lists go in {LISTS_ROOT}/, notes and files in {NOTES_ROOT}/")
        return user, None, parts[1]
    if parts[0] != SHARED_ROOT:
        raise ApiProblem(422, f"paths start with {NOTES_ROOT}/, {LISTS_ROOT}/ or {SHARED_ROOT}/")
    if len(parts) < 4:
        # Shared/<owner>/<name> is a file shared on its own: there's no
        # folder to put a new one in.
        raise ApiProblem(422, f"new files under {SHARED_ROOT}/ go inside a shared folder")
    try:
        owner = find_user(parts[1])
    except UnknownUser:
        raise PermissionDenied from None
    try:
        folder = shared_folder(user, owner, parts[2:-1])
    except ValidationError as exc:
        raise ApiProblem(422, exc.messages[0]) from None
    return owner, folder, parts[-1]


def _write_content(body):
    kind = body.get("kind")
    path = _portable_path(body.get("path"))
    if (
        kind not in File.Kind.values
        or not isinstance(body.get("content"), str)
        or type(body.get("restore", False)) is not bool
    ):
        raise ApiProblem(422, "invalid file envelope")
    if (kind == File.Kind.NOTE and not path.lower().endswith(".md")) or (
        kind == File.Kind.LIST and not path.lower().endswith(".list")
    ):
        raise ApiProblem(422, "kind and extension disagree")
    try:
        data = base64.b64decode(body["content"], validate=True)
    except (ValueError, binascii.Error):
        raise ApiProblem(422, "invalid base64") from None
    if len(data) > MAX_BYTES or (
        kind == File.Kind.NOTE and len(data) > editing.MAX_NOTE_BYTES
    ):
        raise ApiProblem(413, "file too large")
    if kind in (File.Kind.NOTE, File.Kind.LIST):
        try:
            raw = data.decode("utf-8")
        except UnicodeError:
            raise ApiProblem(422, "text must be UTF-8") from None
        if kind == File.Kind.LIST:
            doc = listfmt.parse(raw)
            # Preserve byte-identical existing IDs; only hand-written drafts normalize.
            if not all(
                re.search(r" \^[a-z0-9]+$", line)
                for line in raw.replace("\r\n", "\n").split("\n")
                if line.startswith("- [")
            ):
                data = listfmt.serialize(doc).encode()
    return path, kind, data


@api
def file(request, user, file_id):
    if request.method == "GET":
        with sync_atomic() as clock:
            reconcile(clock)
            return JsonResponse(_document(user, _visible(user, file_id)))
    if request.method not in ("PUT", "DELETE"):
        return HttpResponseNotAllowed(["GET", "PUT", "DELETE"])
    base, version = _preconditions(request)
    body = _json(request) if request.method == "PUT" else None
    parsed = _write_content(body) if body is not None else None
    with sync_atomic() as clock:
        reconcile(clock)
        current = (
            File.objects.select_for_update(of=("self",))
            .select_related("owner", "folder")
            .filter(pk=file_id)
            .first()
        )
        if current is None:
            if SyncFileIdentity.objects.filter(id=file_id).exists():
                raise ApiProblem(422, "a retired UUID cannot be reused")
            if request.method == "DELETE" or base != 0 or version != 0:
                raise File.DoesNotExist
        else:
            role = permissions.grant_role(user, current)
            if role not in (permissions.OWNER, permissions.EDIT):
                if SyncFileState.objects.filter(user=user, file_id=file_id).exists():
                    raise PermissionDenied
                raise File.DoesNotExist
            if current.is_deleted and role != permissions.OWNER:
                raise PermissionDenied
            image = metadata(user, current)
            if image is None:
                # Uninitialized legacy rows have no immutable revision/CAS image.
                raise File.DoesNotExist
            if current.revision != base or image["version"] != version:
                return JsonResponse(_document(user, current), status=409)
        if request.method == "DELETE":
            if current.owner_id != user.pk:
                raise PermissionDenied
            if current.soft_delete():
                current.save(update_fields=["deleted_at", "updated_at"])
        else:
            path, kind, data = parsed
            if current is not None and current.kind != kind:
                raise ApiProblem(422, "file kind is immutable")
            current_path = (
                unicodedata.normalize("NFC", sync_path(user, current))
                if current
                else None
            )
            if (
                current is not None
                and current.is_deleted
                and not body.get("restore", False)
            ):
                raise ApiProblem(410, "explicit restore required")
            if current is not None and path == current_path:
                owner, folder, name = current.owner, current.folder, current.name
            else:
                if current is not None and current.owner_id != user.pk:
                    raise PermissionDenied
                owner, folder, name = _target(user, path, kind)
                if current is not None and owner.pk != current.owner_id:
                    raise PermissionDenied
            # Names are unique per owner (apps.files.names): a new, moved or
            # restored file whose name the owner already uses gets a number,
            # and the response carries the path it ended up at. A file that
            # stays put keeps its name.
            if current is None or path != current_path or current.is_deleted:
                name = names.free_name(owner, name, exclude=current)
            if current is None:
                current = File.objects.create(
                    id=file_id,
                    owner=owner,
                    folder=folder,
                    name=name,
                    kind=kind,
                    revision=1,
                )
                notes._put_revision(current, 1, data, user, [{"op": "sync_create"}])
            else:
                fields = []
                if notes.current_sha256(current) != hashlib.sha256(data).hexdigest():
                    current.revision += 1
                    notes._put_revision(
                        current, current.revision, data, user, [{"op": "sync_write"}]
                    )
                    fields.append("revision")
                renamed_from = None
                if (
                    current.folder_id != (folder.pk if folder else None)
                    or current.name != name
                ):
                    renamed_from = current.name if current.name != name else None
                    current.folder, current.name = folder, name
                    fields += ["folder", "name"]
                if current.restore():
                    fields.append("deleted_at")
                if fields:
                    current.save(update_fields=fields + ["updated_at"])
                if renamed_from and kind == File.Kind.LIST:
                    item_notes.relabel(current, renamed_from, author=user)
            if kind == File.Kind.NOTE:
                notes.index_note(current, data)
        notes.resolve_links(current.owner)
        file_key, number = current.id, current.revision
        transaction.on_commit(lambda: events.publish(file_key, number), robust=True)
        reconcile(clock)
        return JsonResponse(_document(user, current))


@api
def file_tags(request, user, file_id):
    """PATCH {"add": [...], "remove": [...]}: an attachment's stored tags
    (apps.files.tags). Adds and removes, not a whole list, so two devices
    tagging at once both land. Returns the file's FileMeta, tags included;
    other devices get it as an update in the change feed."""
    if request.method != "PATCH":
        return HttpResponseNotAllowed(["PATCH"])
    body = _json(request)
    add, remove = body.get("add", []), body.get("remove", [])
    if not all(isinstance(v, list) and len(v) <= 100 and all(isinstance(t, str) for t in v) for v in (add, remove)):
        raise ApiProblem(400, "add and remove are lists of tag names")
    file = _visible(user, file_id)
    if file.deleted_at is not None:
        raise ApiProblem(410, "deleted")
    if file.kind not in tags.STORED_KINDS:
        raise ApiProblem(422, "only attachments and lists have stored tags; a note's are in its text")
    if not permissions.can_edit(user, file):
        raise PermissionDenied
    if add:
        tags.add(file, add)
    if remove:
        tags.remove(file, remove)
    file.refresh_from_db()
    return JsonResponse(metadata(user, file))


@api
def related(request, user, file_id):
    """GET: notes close in meaning to this note, for the app's side panel,
    which can't work it out offline: {"files": [{"id", "path", "title"}]},
    closest first, paths as this person syncs them. Empty when the server
    has no embedding model."""
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    file = _visible(user, file_id)
    if file.kind != File.Kind.NOTE or file.deleted_at is not None:
        raise File.DoesNotExist
    from . import semantic

    return JsonResponse(
        {
            "files": [
                {"id": str(e.file.id), "path": unicodedata.normalize("NFC", sync_path(user, e.file)), "title": title[:200]}
                for e, title in semantic.similar_for(user, file)
            ]
        }
    )


def _shares(user, file):
    return JsonResponse(
        {
            "shares": [
                {
                    "username": s.user.username,
                    "display_name": s.user.get_full_name() or s.user.username,
                    "role": s.role,
                }
                for s in sharing.shares_of(user, file)
            ],
            "people": sharing.people_with(user, file),
        }
    )


def _shareable(user, file_id):
    """A list the caller owns, as the web's Share page takes one."""
    file = _visible(user, file_id)
    if file.deleted_at is not None:
        raise File.DoesNotExist
    if file.owner_id != user.pk:
        raise PermissionDenied
    if file.kind != File.Kind.LIST:
        raise ApiProblem(422, "only lists are shared on their own")
    return file


@api
def file_shares(request, user, file_id):
    """GET: who a list of yours is shared with. POST {"username": "...",
    "role": "edit"|"read"}: share it, or change their access. Both answer
    {"shares": [...], "people": [...]}: `people` counts its folders' too."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    file = _shareable(user, file_id)
    if request.method == "POST":
        body = _json(request)
        username = body.get("username")
        if not isinstance(username, str) or not username.strip():
            raise ApiProblem(422, "username is required")
        try:
            sharing.share(user, file, username, body.get("role", "edit"))
        except (ValidationError, UnknownUser) as exc:
            raise ApiProblem(422, exc.messages[0] if isinstance(exc, ValidationError) else str(exc)) from None
    return _shares(user, file)


@api
def file_share_remove(request, user, file_id, username):
    """DELETE: take someone's access to a list away."""
    if request.method != "DELETE":
        return HttpResponseNotAllowed(["DELETE"])
    file = _shareable(user, file_id)
    try:
        sharing.unshare(user, file, username)
    except (ValidationError, UnknownUser) as exc:
        raise ApiProblem(422, exc.messages[0] if isinstance(exc, ValidationError) else str(exc)) from None
    return _shares(user, file)


@api
def revision(request, user, file_id, number):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    with sync_atomic() as clock:
        reconcile(clock)
        return JsonResponse(_document(user, _visible(user, file_id), number))


@api
def devices(request, user):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    name = _json(request).get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ApiProblem(422, "device name must be 1..100 characters")
    found = oauth_token(request)
    family = None if found is None else token_family(found)
    d = SyncDevice.objects.create(user=user, name=name.strip(), token_family=family)
    return JsonResponse({"id": str(d.id), "name": d.name})


@api
def pin_list(request, user):
    """The home screen's pins (pins.py): "today" and file ids, in order.
    PUT replaces them and returns what was kept."""
    if request.method == "PUT":
        raw = _json(request).get("pins")
        try:
            kept = pins.set_pins(user, raw)
        except ValidationError as exc:
            raise ApiProblem(422, exc.messages[0]) from None
        return JsonResponse({"pins": kept})
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET", "PUT"])
    return JsonResponse({"pins": pins.keys(user)})


def _collection_entry(user, collection_id):
    for entry in collections.visible_collections(user, include_archived=True):
        if entry.collection.pk == collection_id:
            return entry
    raise File.DoesNotExist


@api
def collections_list(request, user):
    """GET: every collection visible to the caller (owned and shared with them).
    POST: create a collection owned by the caller."""
    if request.method == "GET":
        entries = collections.visible_collections(user, include_archived=True)
        return JsonResponse(
            {"collections": [collections.serialize_collection(e) for e in entries]}
        )
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    body = _json(request)
    try:
        coll = collections.create_collection(
            user,
            tag=body.get("tag", ""),
            name=body.get("name", ""),
            colour=body.get("colour", Collection.Colour.TEAL),
            description=body.get("description", ""),
            overview_note=body.get("overview_note_id"),
            hide_prefix=body.get("hide_prefix", ""),
        )
    except ValidationError as exc:
        raise ApiProblem(422, exc.messages[0]) from None
    entry = _collection_entry(user, coll.pk)
    return JsonResponse(collections.serialize_collection(entry))


@api
def collection_detail(request, user, collection_id):
    """GET, PATCH, DELETE one collection."""
    if request.method not in ("GET", "PATCH", "DELETE"):
        return HttpResponseNotAllowed(["GET", "PATCH", "DELETE"])
    entry = _collection_entry(user, collection_id)
    if request.method == "GET":
        return JsonResponse(collections.serialize_collection(entry))
    if request.method == "DELETE":
        collections.delete_collection(user, entry.collection)
        return JsonResponse({"deleted": True})
    body = _json(request)
    kwargs = {}
    for key, arg in (
        ("name", "name"),
        ("colour", "colour"),
        ("description", "description"),
        ("overview_note_id", "overview_note"),
        ("hide_prefix", "hide_prefix"),
        ("is_archived", "is_archived"),
    ):
        if key in body:
            kwargs[arg] = body[key]
    try:
        collections.update_collection(user, entry.collection, **kwargs)
    except ValidationError as exc:
        raise ApiProblem(422, exc.messages[0]) from None
    return JsonResponse(collections.serialize_collection(_collection_entry(user, collection_id)))


@api
def collection_shares(request, user, collection_id):
    """POST {"username": "...", "role": "edit"|"read"}: share a collection."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    entry = _collection_entry(user, collection_id)
    body = _json(request)
    username = body.get("username")
    role = body.get("role", "edit")
    if not isinstance(username, str) or not username.strip():
        raise ApiProblem(422, "username is required")
    try:
        sharing.share(user, entry.collection, username, role)
    except (ValidationError, UnknownUser) as exc:
        msg = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
        raise ApiProblem(422, msg) from None
    return JsonResponse(collections.serialize_collection(_collection_entry(user, collection_id)))


@api
def collection_share_remove(request, user, collection_id, username):
    """DELETE: remove someone's access to a collection."""
    if request.method != "DELETE":
        return HttpResponseNotAllowed(["DELETE"])
    entry = _collection_entry(user, collection_id)
    try:
        sharing.unshare(user, entry.collection, username)
    except (ValidationError, UnknownUser) as exc:
        msg = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
        raise ApiProblem(422, msg) from None
    return JsonResponse(collections.serialize_collection(_collection_entry(user, collection_id)))


def _device_image(device):
    return {
        "id": str(device.id),
        "name": device.name,
        "ack_seq": device.ack_seq,
        "bases": device.pinned_bases,
        "folders": device.folders,
        "revoked": device.is_revoked,
    }


@api
def device(request, user, device_id):
    if request.method not in ("GET", "DELETE"):
        return HttpResponseNotAllowed(["GET", "DELETE"])
    with sync_atomic():
        device = (
            SyncDevice.objects.select_for_update()
            .filter(user=user, id=device_id)
            .first()
        )
        if device is None:
            raise File.DoesNotExist
        if request.method == "DELETE":
            if device.revoke():
                device.save(update_fields=["revoked_at"])
            if device.token_family is not None:
                # Lost-device logout: the refresh token and every access token in
                # the device's family stop working, not just its ACKs. Devices
                # registered before binding have no family and keep registry-only
                # revocation.
                family = device.token_family
                transaction.on_commit(
                    lambda: get_refresh_token_model().revoke_family(family), robust=True
                )
            return JsonResponse({"revoked": True})
        return JsonResponse(_device_image(device))


@api
def acknowledge(request, user, device_id):
    from itertools import batched
    from uuid import UUID
    from .models import Revision

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    body = _json(request)
    cursor = _counter(str(body.get("cursor")))
    bases = body.get("bases")
    if not isinstance(bases, list) or len(bases) > 100_000:
        raise ApiProblem(422, "bases must be a bounded complete list")
    pins = {}
    for pin in bases:
        if not isinstance(pin, dict):
            raise ApiProblem(422, "invalid base pin")
        try:
            id = UUID(str(pin.get("id")))
        except ValueError:
            raise ApiProblem(422, "invalid pin UUID") from None
        number = _counter(str(pin.get("revision")), 422)
        if not 1 <= number <= 2_147_483_647 or id in pins:
            raise ApiProblem(422, "invalid/duplicate base pin")
        pins[id] = number
    folders = body.get("folders")
    if folders is not None:
        if not isinstance(folders, list) or len(folders) > 256:
            raise ApiProblem(422, "invalid folder picks")
        normalized = {}
        for folder in folders:
            if not isinstance(folder, str):
                raise ApiProblem(422, "invalid folder pick")
            folder = _portable_path(folder.rstrip("/"))
            normalized.setdefault(folder.lower(), folder)
        folders = [normalized[key] for key in sorted(normalized)]
    with sync_atomic() as clock:
        reconcile(clock)
        device = (
            SyncDevice.objects.select_for_update()
            .filter(user=user, id=device_id)
            .first()
        )
        if device is None:
            raise File.DoesNotExist
        if device.is_revoked:
            raise PermissionDenied
        if cursor > clock.watermark:
            raise ApiProblem(400, "ACK is ahead of watermark")
        if cursor < device.ack_seq:
            raise ApiProblem(409, "ACK cannot regress")
        known = set()
        for batch in batched(pins, 500):
            known.update(
                SyncFileState.objects.filter(user=user, file_id__in=batch).values_list(
                    "file_id", flat=True
                )
            )
        if known != set(pins):
            raise ApiProblem(422, "pin is not a previously visible file")
        # Every pin's revision must exist. (file, number) is unique, so a batch
        # is fine when it matches exactly as many rows as it has pins. One
        # query per batch, whatever revisions the pins are at: grouping by
        # revision number made this one COUNT per distinct number, the
        # biggest CPU cost of the busiest endpoint.
        for batch in batched(pins.items(), ACK_PIN_BATCH):
            if Revision.objects.filter(
                TupleIn(Tuple("file_id", "number"), batch)
            ).count() != len(batch):
                raise ApiProblem(422, "pin revision is unavailable")
        device.ack_seq = cursor
        device.pinned_bases = [
            {"id": str(id), "revision": pins[id]} for id in sorted(pins)
        ]
        device.folders = folders
        device.last_seen = timezone.now()
        device.save(update_fields=["ack_seq", "pinned_bases", "folders", "last_seen"])
        return JsonResponse(_device_image(device))


# A stream lasts this long; the client reconnects (Last-Event-ID is its cursor).
STREAM_SECONDS = 30
# Between wake-ups, how often a stream checks anyway that nothing was missed
# while the listener reconnected. One indexed read.
CHECK_SECONDS = 5
# How often a stream looks up its token again. Opening the stream already ran
# the token check (oauth_token), and when that was several queries, redoing
# it every CHECK_SECONDS cost a fifth of the server's CPU for nothing: a stream only says "something changed", never
# what, and everything it points to (/api/sync/changes) checks the token
# itself. At STREAM_SECONDS it's never redone; the reconnect does it.
TOKEN_CHECK_SECONDS = STREAM_SECONDS


async def _stream(user_id, cursor, request):
    """Nudge the device when its own change feed has moved past `cursor`.

    It waits on events.publish (syncjournal publishes each person's newest
    seq when their journal rows commit), so it neither polls the database
    every second nor wakes for other people's changes. Each check is one
    indexed read, plus the token lookup every TOKEN_CHECK_SECONDS, and gives
    the connection back."""
    # stream() (@api) checked the token just now.
    token_checked = time.monotonic()

    def newest():
        nonlocal token_checked
        close_old_connections()
        try:
            if time.monotonic() - token_checked >= TOKEN_CHECK_SECONDS:
                active = oauth_user(request)
                if active is None or active.pk != user_id:
                    return None
                token_checked = time.monotonic()
            seq = (
                ChangeLog.objects.filter(user_id=user_id, seq__gt=cursor)
                .order_by("-seq")
                .values_list("seq", flat=True)
                .first()
            )
            return seq or 0
        finally:
            close_old_connections()

    deadline = time.monotonic() + STREAM_SECONDS
    async with events.subscribe(events.user_key(user_id)) as queue:
        first = True
        while True:
            # A revoked token ends the stream at its next token check.
            latest = await sync_to_async(newest)()
            if latest is None:
                return
            if latest > cursor:
                yield f"event: change\nid: {latest}\ndata: {latest}\n\n"
                cursor = latest
            elif not first:
                yield ": keepalive\n\n"
            first = False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(queue.get(), timeout=min(CHECK_SECONDS, remaining))
            except TimeoutError:
                pass


@api
def stream(request, user):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    cursor = _counter(request.headers.get("Last-Event-ID", "0"))
    # Return the pooled connection used by @api's oauth_user() before handing
    # off to the async SSE generator: response.close() won't run until the
    # stream finishes, and events.subscribe() can wait several seconds.
    close_old_connections()
    response = StreamingHttpResponse(
        _stream(user.pk, cursor, request), content_type="text/event-stream"
    )
    response["X-Accel-Buffering"] = "no"
    return response
