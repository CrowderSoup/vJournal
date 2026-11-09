"""Commit-ordered native sync journal. Opt-in via NATIVE_SYNC_ENABLED.

Every tracked ORM mutation acquires the singleton clock *before* file locks. Service
entry points enclose multi-row operations in the same context. Clock + file changes +
recipient images commit together: a visible watermark has no uncommitted lower seq.

The initial implementation deliberately recomputes visibility for all active users.
It handles inherited/list-note ACL changes correctly; optimize affected-principal
fanout before large installations. Do not replace the clock with a DB sequence.
"""

from __future__ import annotations

import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.db import models, transaction
from django.db.models import F

_depth = ContextVar("native_sync_depth", default=0)


@contextmanager
def sync_atomic():
    with transaction.atomic():
        if not getattr(settings, "NATIVE_SYNC_ENABLED", False) or _depth.get():
            yield
            return
        from .models import SyncClock

        # Migration seeds this row. UPDATE also obtains SQLite's write reservation
        # before a read; PostgreSQL locks the row until the OUTERMOST commit.
        SyncClock.objects.filter(pk=1).update(watermark=F("watermark"))
        clock = SyncClock.objects.select_for_update().get(pk=1)
        token = _depth.set(1)
        try:
            yield clock
            reconcile(clock)
        finally:
            _depth.reset(token)


class SyncQuerySet(models.QuerySet):
    def get_or_create(self, *args, **kwargs):
        with sync_atomic():
            return super().get_or_create(*args, **kwargs)

    def update_or_create(self, *args, **kwargs):
        with sync_atomic():
            return super().update_or_create(*args, **kwargs)

    def update(self, **kwargs):
        with sync_atomic():
            return super().update(**kwargs)

    def delete(self):
        with sync_atomic():
            return super().delete()

    def bulk_create(self, *args, **kwargs):
        with sync_atomic():
            return super().bulk_create(*args, **kwargs)

    def bulk_update(self, *args, **kwargs):
        with sync_atomic():
            return super().bulk_update(*args, **kwargs)


class SyncTrackedModel(models.Model):
    """Also covers admin/direct ORM and queryset writes, not just web/MCP calls."""

    objects = models.Manager.from_queryset(SyncQuerySet)()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        with sync_atomic():
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        with sync_atomic():
            return super().delete(*args, **kwargs)


def _display_title(file, number):
    """Display-only metadata for selective sync; source bytes remain authoritative."""
    from . import listfmt, notefmt, notes
    from .models import File, NoteMeta
    from .storage import get_store, revision_key

    title = file.name
    try:
        if file.kind == File.Kind.NOTE:
            fm = (
                NoteMeta.objects.filter(file=file, revision=number)
                .values_list("frontmatter", flat=True)
                .first()
            )
            if fm is None:
                raw = get_store().get(revision_key(file.id, number)).decode("utf-8")
                fm = notefmt.parse(raw).frontmatter
            title = notes.note_title(file, fm if isinstance(fm, dict) else {})
        elif file.kind == File.Kind.LIST:
            raw = get_store().get(revision_key(file.id, number)).decode("utf-8")
            title = listfmt.parse(raw).title
    except (UnicodeError, listfmt.ListFormatError):
        pass  # Legacy invalid text remains byte-readable, with a filename hint.
    return title[:200]


def metadata(user, file, revision=None, role=None, version=None):
    from . import permissions
    from .models import Revision
    from .paths import display_path
    from .services import sha256
    from .storage import get_store, revision_key

    number = file.revision if revision is None else revision
    rev = Revision.objects.filter(file=file, number=number).first()
    if rev is None:
        return None  # a newly-created row whose content is not stored yet
    digest = rev.sha256 or sha256(get_store().get(revision_key(file.id, number)))
    if version is None:
        from .models import SyncFileState

        state = SyncFileState.objects.filter(user=user, file_id=file.id).first()
        version = state.metadata.get("version", 0) if state else 0
    return {
        "version": version,
        "id": str(file.id),
        "path": unicodedata.normalize("NFC", display_path(user, file)),
        "kind": file.kind,
        "title": _display_title(file, number),
        "revision": number,
        "content_hash": digest,
        "modified_at": int(file.updated_at.timestamp() * 1000),
        "role": role or permissions.grant_role(user, file),
        "deleted": file.deleted_at is not None,
    }


def reconcile(clock):
    from apps.users.models import User

    from . import permissions
    from .models import File, SyncFileIdentity, SyncFileState

    files = list(File.objects.select_related("owner", "folder").all())
    for file in files:
        SyncFileIdentity.objects.get_or_create(id=file.id)
    for user in User.objects.filter(is_active=True):
        previous = {str(s.file_id): s for s in SyncFileState.objects.filter(user=user)}
        seen = set()
        for file in files:
            key = str(file.id)
            role = permissions.grant_role(user, file)
            old = previous.get(key)
            if role is None:
                continue
            image = metadata(
                user,
                file,
                role=role,
                version=old.metadata.get("version", 0) if old else 0,
            )
            if image is None:
                continue
            seen.add(key)
            if old is not None and old.metadata == image:
                continue
            if old is None:
                op = "delete" if image["deleted"] else "create"
            elif image["deleted"]:
                op = "delete"
            elif old.metadata["role"] != role:
                op = "share_change"
            elif old.metadata["path"] != image["path"]:
                op = "move"
            else:
                op = "update"
            _record(clock, user, file.id, image, op, old)
        for key, old in previous.items():
            if key not in seen and old.metadata["role"] != "revoked":
                image = {**old.metadata, "role": "revoked"}
                _record(clock, user, old.file_id, image, "share_change", old)
    clock.save(update_fields=["watermark"])


def _record(clock, user, file_id, image, op, old):
    from .models import ChangeLog, SyncFileState

    clock.watermark += 1
    image = {**image, "version": clock.watermark}
    ChangeLog.objects.create(
        seq=clock.watermark, user=user, file_id=file_id, op=op, metadata=image
    )
    if old is None:
        SyncFileState.objects.create(user=user, file_id=file_id, metadata=image)
    else:
        old.metadata = image
        old.save(update_fields=["metadata"])
