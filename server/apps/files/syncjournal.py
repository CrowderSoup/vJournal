"""Commit-ordered native sync journal. Opt-in via NATIVE_SYNC_ENABLED.

Every tracked ORM mutation acquires the singleton clock *before* file locks. Service
entry points enclose multi-row operations in the same context. Clock + file changes +
recipient images commit together: a visible watermark has no uncommitted lower seq.

Reconciliation is incremental. Tracked writes (File, Folder, Share, Revision) mark
what they touched; at the end of the outermost sync_atomic block only those files are
reconciled, for the people who held them or might hold them now. A folder stands for
every file under it, and a list for the notes on its items, since both decide paths
and inherited roles. Changes that
bypass the tracked models (a username change, raw SQL, writes made while native sync
was off) are caught up by `manage.py reconcile_native_sync`, which deploys run. Do not
replace the clock with a DB sequence.
"""

from __future__ import annotations

import logging
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum

from django.conf import settings
from django.db import models, transaction
from django.db.models import F

_depth = ContextVar("native_sync_depth", default=0)
# What the current outermost sync_atomic block has touched: file and folder ids.
_dirty: ContextVar[tuple[set, set] | None] = ContextVar("native_sync_dirty", default=None)


def _mark(files=(), folders=(), *, now=False):
    """Record touched rows. `now` expands folders immediately, before a delete
    removes the rows that say which files were under them."""
    dirty = _dirty.get()
    if dirty is None:
        return
    files, folders = set(files), set(folders)
    if now:
        files |= _expand(files, folders)
        folders = set()
    dirty[0].update(files)
    dirty[1].update(folders)


def _collection_file_ids(collections) -> set:
    """Every file of those collections' owners whose tags match any collection
    (plus attachments embedded in matching notes)."""
    from django.db.models import F, Q

    from .models import File, Link, Tag

    pairs = {(c.owner_id, c.tag_key) for c in collections if c is not None}
    if not pairs:
        return set()
    q = Q()
    for owner_id, tag_key in pairs:
        q |= Q(file__owner_id=owner_id) & (Q(key=tag_key) | Q(key__startswith=tag_key + "/"))
    matched = set(Tag.objects.filter(q).values_list("file_id", flat=True))
    if matched:
        embedded = set(
            Link.objects.filter(
                source_id__in=matched,
                embed=True,
                target__kind=File.Kind.ATTACHMENT,
                target__owner_id=F("source__owner_id"),
            ).values_list("target_id", flat=True)
        )
        matched |= embedded
    return matched


def _mark_rows(model, rows, *, now=False):
    from .models import Collection, File, Folder, Revision, Share

    rows = list(rows)
    if model is File:
        _mark(files=[r.pk for r in rows], now=now)
    elif model is Folder:
        _mark(folders=[r.pk for r in rows], now=now)
    elif model is Collection:
        _mark(files=_collection_file_ids(rows), now=now)
    elif model is Revision:
        _mark(files=[r.file_id for r in rows], now=now)
    elif model is Share:
        coll_ids = {r.collection_id for r in rows if r.collection_id}
        coll_files = (
            _collection_file_ids(Collection.objects.filter(pk__in=coll_ids)) if coll_ids else set()
        )
        _mark(
            files=[r.file_id for r in rows if r.file_id] + list(coll_files),
            folders=[r.folder_id for r in rows if r.folder_id],
            now=now,
        )


def _expand(file_ids, folder_ids) -> set:
    """Every file whose path or inherited roles can depend on these rows."""
    from .models import File, Folder, Link

    files, folders, seen_files = set(file_ids), set(), set()
    frontier = set(folder_ids)
    while True:
        # Notes on a list's items follow its shares and deletion; attachments
        # embedded in a note follow its collection shares and deletion.
        batch = files - seen_files
        seen_files |= batch
        if batch:
            files |= set(File.objects.filter(item_list__in=batch).values_list("pk", flat=True))
            files |= set(
                Link.objects.filter(
                    source_id__in=batch,
                    embed=True,
                    target__kind=File.Kind.ATTACHMENT,
                ).values_list("target_id", flat=True)
            )
        if not frontier:
            return files
        folders |= frontier
        children = set(
            Folder.objects.filter(parent__in=frontier).values_list("pk", flat=True)
        )
        files |= set(File.objects.filter(folder__in=frontier).values_list("pk", flat=True))
        frontier = children - folders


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
        dirty = _dirty.set((set(), set()))
        try:
            yield clock
            reconcile(clock)
        finally:
            _dirty.reset(dirty)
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
            # Pin the rows first: the update may change what the filter matches.
            rows = self.model._base_manager.filter(pk__in=list(self.values_list("pk", flat=True)))
            _mark_rows(self.model, rows)
            count = super().update(**kwargs)
            # Moving rows changes the folders they sit under.
            _mark_rows(self.model, rows.all())
            return count

    def delete(self):
        with sync_atomic():
            _mark_rows(self.model, self.all(), now=True)
            return super().delete()

    def bulk_create(self, objs, *args, **kwargs):
        with sync_atomic():
            created = super().bulk_create(objs, *args, **kwargs)
            _mark_rows(self.model, created)
            return created

    def bulk_update(self, objs, *args, **kwargs):
        with sync_atomic():
            objs = list(objs)
            _mark_rows(self.model, self.filter(pk__in=[o.pk for o in objs]))
            count = super().bulk_update(objs, *args, **kwargs)
            _mark_rows(self.model, objs)
            return count


class SyncTrackedModel(models.Model):
    """Also covers admin/direct ORM and queryset writes, not just web/MCP calls."""

    objects = models.Manager.from_queryset(SyncQuerySet)()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        with sync_atomic():
            if self.pk is not None and not self._state.adding:
                # A move or reshare also affects where the row used to be.
                _mark_rows(type(self), type(self).objects.filter(pk=self.pk))
            result = super().save(*args, **kwargs)
            _mark_rows(type(self), [self])
            return result

    def delete(self, *args, **kwargs):
        with sync_atomic():
            _mark_rows(type(self), [self], now=True)
            return super().delete(*args, **kwargs)


logger = logging.getLogger(__name__)

# A revision's bytes never change, so a list's title per revision is cached
# rather than read back from storage for every person it's reconciled for.
_LIST_TITLES: dict[tuple, str] = {}


def _list_title(file, number):
    from . import listfmt
    from .storage import get_store, revision_key

    key = (file.id, number)
    if key not in _LIST_TITLES:
        raw = get_store().get(revision_key(file.id, number)).decode("utf-8")
        _keep_list_title(key, listfmt.parse(raw).title)
    return _LIST_TITLES[key]


def _keep_list_title(key, title):
    if len(_LIST_TITLES) >= 4096:
        _LIST_TITLES.clear()
    _LIST_TITLES[key] = title


def list_titles(files) -> dict:
    """What each of these lists is called: the title in its text, which
    Rename changes, as the native app shows it. Not its file name, which is
    only what it was first called. {file id: title}"""
    from . import listfmt
    from .storage import get_store

    files = list(files)
    found = {f.pk: _LIST_TITLES.get((f.pk, f.revision)) for f in files}
    unread = [f for f in files if found[f.pk] is None and f.revision and f.kind == "list"]
    try:
        texts = get_store().get_many([f.storage_key for f in unread])
    except Exception:  # The sidebar is on every page: storage being down mustn't take them all.
        logger.exception("Couldn't read list titles; showing file names")
        texts = []
    for f, raw in zip(unread, texts):
        try:
            found[f.pk] = listfmt.parse(raw.decode("utf-8")).title
        except (UnicodeError, listfmt.ListFormatError):
            continue  # Legacy invalid text: its file name, below.
        _keep_list_title((f.pk, f.revision), found[f.pk])
    return {f.pk: found[f.pk] or f.name.removesuffix(".list") for f in files}


_UNKNOWN = object()


def _display_title(file, number, frontmatter=_UNKNOWN):
    """Display-only metadata for selective sync; source bytes remain authoritative.
    A batch passes the note's indexed frontmatter (or None) to skip the lookup."""
    from . import listfmt, notefmt, notes
    from .models import File, NoteMeta
    from .storage import get_store, revision_key

    title = file.name
    try:
        if file.kind == File.Kind.NOTE:
            fm = frontmatter
            if fm is _UNKNOWN:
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
            title = _list_title(file, number)
    except (UnicodeError, listfmt.ListFormatError):
        pass  # Legacy invalid text remains byte-readable, with a filename hint.
    return title[:200]


def _file_image(file, number, rev=_UNKNOWN, frontmatter=_UNKNOWN, tags=_UNKNOWN):
    """The parts of an image that are the same for everyone who sees the file.
    An attachment's stored tags (apps.files.tags) are in it when it has any:
    leaving the key out otherwise keeps every untagged file's image as it was."""
    from .models import File, Revision
    from .services import sha256
    from .storage import get_store, revision_key

    if rev is _UNKNOWN:
        rev = Revision.objects.filter(file=file, number=number).first()
    if rev is None:
        return None  # a newly-created row whose content is not stored yet
    digest = rev.sha256 or sha256(get_store().get(revision_key(file.id, number)))
    image = {
        "id": str(file.id),
        "kind": file.kind,
        "title": _display_title(file, number, frontmatter),
        "revision": number,
        "content_hash": digest,
        "modified_at": int(file.updated_at.timestamp() * 1000),
        "deleted": file.deleted_at is not None,
    }
    if file.kind in (File.Kind.ATTACHMENT, File.Kind.LIST):
        if tags is _UNKNOWN:
            from .tags import stored

            tags = stored(file)
        if tags:
            image["tags"] = list(tags)
    return image


def _image(base, path, role, version):
    return {
        "version": version,
        **{k: base[k] for k in ("id",)},
        "path": unicodedata.normalize("NFC", path),
        **{k: base[k] for k in ("kind", "title", "revision", "content_hash", "modified_at")},
        "role": role,
        "deleted": base["deleted"],
        **({"tags": base["tags"]} if "tags" in base else {}),
    }


def metadata(user, file, revision=None, role=None, version=None):
    from . import permissions
    from .paths import sync_path

    number = file.revision if revision is None else revision
    base = _file_image(file, number)
    if base is None:
        return None
    if version is None:
        from .models import SyncFileState

        state = SyncFileState.objects.filter(user=user, file_id=file.id).first()
        version = state.metadata.get("version", 0) if state else 0
    return _image(
        base, sync_path(user, file), role or permissions.grant_role(user, file), version
    )


def reconcile(clock, *, file_ids=None):
    """Publish images for what this block touched, or for `file_ids` if given."""
    if file_ids is None:
        dirty = _dirty.get()
        if dirty is None or not (dirty[0] or dirty[1]):
            return
        files, folders = set(dirty[0]), set(dirty[1])
        dirty[0].clear()
        dirty[1].clear()
        file_ids = _expand(files, folders)
    if file_ids:
        _reconcile_files(clock, set(file_ids))
        clock.save(update_fields=["watermark"])


def reconcile_all(chunk=200, progress=None):
    """Catch every file up, in short clock-holding chunks so writes keep flowing."""
    from .models import File, SyncFileState

    live = list(File.objects.order_by("created_at", "pk").values_list("pk", flat=True))
    gone = set(SyncFileState.objects.values_list("file_id", flat=True).distinct())
    ids = live + sorted(gone - set(live), key=str)
    for start in range(0, len(ids), chunk):
        with sync_atomic() as clock:
            if clock is None:
                return
            reconcile(clock, file_ids=ids[start : start + chunk])
        if progress:
            progress(min(start + chunk, len(ids)), len(ids))


class _Folders:
    """Folder chains for a batch of files, loaded a level at a time, not per person."""

    def __init__(self, files):
        from .models import Folder

        self.rows = {}
        wanted = {f.folder_id for f in files if f.folder_id}
        while wanted:
            found = Folder.objects.filter(pk__in=wanted).only("id", "name", "parent_id", "owner_id")
            for folder in found:
                self.rows[folder.pk] = folder
            wanted = {f.parent_id for f in found if f.parent_id} - self.rows.keys()

    def chain(self, folder_id):
        chain = []
        while folder_id is not None:
            folder = self.rows[folder_id]
            chain.append(folder)
            folder_id = folder.parent_id
        return chain


def _roles(file, chain):
    """Everyone's role on this file in one query; the same rules as
    permissions.grant_role, which test_reconciled_images_match_the_slow_path checks."""
    from django.db.models import Q

    from . import permissions
    from .models import File, Link, Share, Tag

    roles = {file.owner_id: permissions.OWNER}
    if chain:
        roles[chain[0].owner_id] = permissions.OWNER  # folder_role's owner check
    found = Q(file=file)
    if chain:
        found |= Q(folder__in=chain)
    for user_id, role in Share.objects.filter(found).values_list("user_id", "role"):
        roles[user_id] = permissions.strongest(roles.get(user_id), role)
    # Collection shares matching the file's tags (or, for an attachment, an
    # owner's live note that embeds it).
    coll_shares = list(
        Share.objects.filter(collection__owner_id=file.owner_id).values_list(
            "user_id", "collection__tag_key", "role"
        )
    )
    if coll_shares:
        keys = set(Tag.objects.filter(file=file).values_list("key", flat=True))
        if file.kind == File.Kind.ATTACHMENT:
            embedder_ids = Link.objects.filter(
                target=file,
                embed=True,
                source__owner_id=file.owner_id,
                source__kind=File.Kind.NOTE,
                source__deleted_at__isnull=True,
            ).values_list("source_id", flat=True)
            keys.update(Tag.objects.filter(file_id__in=embedder_ids).values_list("key", flat=True))
        if keys:
            for user_id, tag_key, role in coll_shares:
                prefix = tag_key + "/"
                if any(k == tag_key or k.startswith(prefix) for k in keys):
                    roles[user_id] = permissions.strongest(roles.get(user_id), role)
    # A note on a list item: whoever holds the list (permissions.item_list_role).
    lst = file.item_list if file.item_list_id else None
    if lst is not None and lst.owner_id == file.owner_id and lst.kind == lst.Kind.LIST and lst.deleted_at is None:
        for user_id, role in _roles(lst, permissions.ancestors(lst.folder)).items():
            roles[user_id] = permissions.strongest(roles.get(user_id), role)
    return roles


def _reconcile_files(clock, file_ids):
    from apps.users.models import User

    from .models import File, Share, SyncFileIdentity, SyncFileState
    from .paths import layout_path, shared_part

    files = {
        f.id: f
        for f in File.objects.select_related("owner", "folder").filter(pk__in=file_ids)
    }
    known = set(
        SyncFileIdentity.objects.filter(pk__in=files).values_list("pk", flat=True)
    )
    SyncFileIdentity.objects.bulk_create(
        [SyncFileIdentity(id=pk) for pk in files.keys() - known], ignore_conflicts=True
    )
    states: dict = {}
    for state in SyncFileState.objects.filter(file_id__in=file_ids):
        states.setdefault(state.file_id, {})[state.user_id] = state
    from functools import reduce
    from operator import or_

    from django.db.models import Q

    from .models import NoteMeta, Revision

    revs = {}
    if files:
        current = reduce(or_, (Q(file_id=f.id, number=f.revision) for f in files.values()))
        revs = {(r.file_id, r.number): r for r in Revision.objects.filter(current)}
    fms = {
        (file_id, number): fm
        for file_id, number, fm in NoteMeta.objects.filter(file_id__in=files).values_list(
            "file_id", "revision", "frontmatter"
        )
    }
    from .tags import stored_many

    stored_tags = stored_many(
        [pk for pk, f in files.items() if f.kind in (File.Kind.ATTACHMENT, File.Kind.LIST)]
    )
    folders = _Folders(files.values())
    chains = {pk: folders.chain(f.folder_id) for pk, f in files.items()}
    shared_ids = set(
        Share.objects.filter(folder_id__in=folders.rows).values_list("folder_id", flat=True)
    )
    roles = {pk: _roles(f, chains[pk]) for pk, f in files.items()}
    wanted = {pk: set(states.get(pk, {})) | set(roles.get(pk, {})) for pk in file_ids}
    people = {
        u.pk: u
        for u in User.objects.filter(
            pk__in=set().union(*wanted.values()), is_active=True
        )
    }
    # Oldest first, so a catch-up hands out sequence numbers in creation order;
    # rows already gone (hard deletes) last.
    order = sorted(files.values(), key=lambda f: (f.created_at, str(f.id)))
    gone = sorted(file_ids - files.keys(), key=str)
    writes = _Writes()
    for pk in [f.id for f in order] + gone:
        file = files.get(pk)
        base = shared = None
        if file is not None:
            key = (pk, file.revision)
            base = _file_image(file, file.revision, revs.get(key), fms.get(key), stored_tags.get(pk, []))
            shared = shared_part(chains[pk], shared_ids)
        for user_id in sorted(wanted[pk]):
            user = people.get(user_id)
            if user is None:
                continue  # inactive people keep their last image, as before
            old = states.get(pk, {}).get(user_id)
            role = roles[pk].get(user_id) if file is not None else None
            image = None
            if role is not None and base is not None:
                seen_as = layout_path(
                    file, file.owner.username, own=user_id == file.owner_id, shared=shared
                )
                version = old.metadata.get("version", 0) if old else 0
                image = _image(base, seen_as, role, version)
            step = transition(old.metadata if old else None, image)
            if step is not None:
                writes.record(clock, user, pk, step[1], step[0], old)
    writes.flush()


# --- what one person last saw of one file -----------------------------------------
#
# Each (person, file) pair is a small state machine whose state is the image in
# SyncFileState, and each transition is one ChangeLog row:
#
#   UNSEEN --create--> VISIBLE --delete--> DELETED --(share_change|update|move)--> VISIBLE
#   UNSEEN --delete--> DELETED
#   VISIBLE/DELETED --share_change--> REVOKED (access lost; the last image is kept)
#   REVOKED --share_change--> VISIBLE, REVOKED --delete--> DELETED (access back)
#
# VISIBLE --(share_change|move|update)--> VISIBLE for a new role, path, or
# anything else. UNSEEN is never re-entered: the row outlives the file and the
# share, so a device can always learn it lost something.

# The role an image carries once its person has lost access.
REVOKED = "revoked"


class Seen(Enum):
    UNSEEN = "unseen"
    VISIBLE = "visible"
    DELETED = "deleted"
    REVOKED = "revoked"


def seen(image: dict | None) -> Seen:
    """The state a person's last image of a file is in."""
    if image is None:
        return Seen.UNSEEN
    if image["role"] == REVOKED:
        return Seen.REVOKED
    return Seen.DELETED if image["deleted"] else Seen.VISIBLE


def transition(old: dict | None, image: dict | None) -> tuple[str, dict] | None:
    """The journal op and image that take a person from `old` (their last
    image, or None) to `image` (what they'd see now, or None without access).
    None when nothing changes."""
    if image is None:
        if seen(old) in (Seen.UNSEEN, Seen.REVOKED):
            return None
        return "share_change", {**old, "role": REVOKED}
    if old == image:
        return None
    if image["deleted"]:
        return "delete", image
    if seen(old) is Seen.UNSEEN:
        return "create", image
    if old["role"] != image["role"]:
        return "share_change", image
    if old["path"] != image["path"]:
        return "move", image
    return "update", image


class _Writes:
    """Journal rows for one reconcile, written in bulk. Sequence numbers are still
    handed out one by one under the clock, in the order changes are found."""

    def __init__(self):
        self.logs, self.new, self.changed = [], [], []

    def record(self, clock, user, file_id, image, op, old):
        from .models import ChangeLog, SyncFileState

        clock.watermark += 1
        image = {**image, "version": clock.watermark}
        self.logs.append(
            ChangeLog(seq=clock.watermark, user=user, file_id=file_id, op=op, metadata=image)
        )
        if old is None:
            self.new.append(SyncFileState(user=user, file_id=file_id, metadata=image))
        else:
            old.metadata = image
            self.changed.append(old)

    def flush(self):
        from . import events
        from .models import ChangeLog, SyncFileState

        newest: dict = {}
        for log in self.logs:
            newest[log.user_id] = max(newest.get(log.user_id, 0), log.seq)
        # Wake those people's devices (syncapi._stream) once this commits.
        for user_id, seq in newest.items():
            transaction.on_commit(
                lambda user_id=user_id, seq=seq: events.publish(events.user_key(user_id), seq), robust=True
            )
        ChangeLog.objects.bulk_create(self.logs, batch_size=500)
        SyncFileState.objects.bulk_create(self.new, batch_size=500)
        SyncFileState.objects.bulk_update(self.changed, ["metadata"], batch_size=500)
