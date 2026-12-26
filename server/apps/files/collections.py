"""Collections: tags promoted into first-class home pages.

A collection is an owner's named page for a tag (`tag_key`). A file belongs
to the collection when it is owned by the collection's owner and has that tag
(or a nested tag `#<tag>/...`), or — for an attachment — is embedded in a live
note of the collection's owner that has that tag.

Because membership comes from tags, one note can belong to several collections
at once (overlapping sets), and nothing moves into a folder. Sharing a
collection gives recipients access to every file in it; removing the tag or
unsharing stops sharing it unless it's shared another way.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Exists, F, OuterRef, Q

from . import listfmt, notefmt, notes, permissions, search as note_search, sharing
from . import tags as file_tags
from .models import Collection, File, Link, NoteMeta, Share, Tag
from .notes import note_title
from .paths import display_path
from .storage import get_store
from .syncjournal import list_titles, sync_atomic

VALID_COLOURS = tuple(Collection.Colour.values)
MAX_NAME_LEN = 120
MAX_TAG_LEN = 120
MAX_PREFIX_LEN = 120
MAX_DESC_LEN = 1000
OVERVIEW_EXCERPT_CHARS = 260


class CollectionNotFound(LookupError):
    def __init__(self, ref: str):
        super().__init__(f"no collection matching {ref!r}")
        self.ref = ref


@dataclass
class CollectionEntry:
    collection: Collection
    role: str
    shares: list[Share] = field(default_factory=list)


@dataclass
class CollectionNote:
    file: File
    title: str
    display_title: str
    tags: list[str]
    subtags: list[str]
    path: str
    updated_at: object


@dataclass
class CollectionFile:
    file: File
    name: str
    tags: list[str]
    source_note_title: str = ""
    matched_tag: str = ""
    is_image: bool = False


@dataclass
class CollectionList:
    file: File
    title: str
    done: int
    total: int
    tags: list[str]


@dataclass
class SectionGroup:
    key: str
    label: str
    items: list[CollectionNote]


@dataclass
class CollectionOverlap:
    entry: CollectionEntry
    both_count: int
    this_only_count: int
    other_only_count: int


@dataclass
class CollectionOverview:
    file: File
    title: str
    excerpt: str
    path: str


@dataclass
class CollectionContents:
    entry: CollectionEntry
    overview: CollectionOverview | None
    sections: list[SectionGroup]
    unsectioned: list[CollectionNote]
    notes: list[CollectionNote]
    files: list[CollectionFile]
    lists: list[CollectionList]
    overlaps: list[CollectionOverlap]


def clean_tag(raw: str) -> tuple[str, str]:
    """Validate and return (display_tag, tag_key) without leading #."""
    if not isinstance(raw, str):
        raise ValidationError("Tag must be a string.")
    name = notefmt.clean_tag(raw.strip().lstrip("#"))
    if name is None:
        raise ValidationError(f"{raw!r} isn't a valid tag.")
    key = notefmt.tag_key(name)
    if len(name) > MAX_TAG_LEN or len(key) > MAX_TAG_LEN:
        raise ValidationError(f"Tag must be at most {MAX_TAG_LEN} characters.")
    return name, key


def clean_name(raw: str | None, fallback_tag: str) -> str:
    text = (raw or "").strip()
    if not text:
        text = fallback_tag.rsplit("/", 1)[-1]
    if len(text) > MAX_NAME_LEN:
        raise ValidationError(f"Collection name must be at most {MAX_NAME_LEN} characters.")
    return text


def clean_colour(raw: str | None) -> str:
    value = (raw or Collection.Colour.TEAL).strip().lower()
    if value not in VALID_COLOURS:
        raise ValidationError(f"Colour must be one of {', '.join(VALID_COLOURS)}.")
    return value


def clean_description(raw: str | None) -> str:
    text = (raw or "").strip()
    if len(text) > MAX_DESC_LEN:
        raise ValidationError(f"Description must be at most {MAX_DESC_LEN} characters.")
    return text


def clean_prefix(raw: str | None) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValidationError("Prefix must be a string.")
    # Preserve trailing space (e.g. "vFitness - "), trim only leading newlines/tabs.
    text = raw.lstrip("\r\n").rstrip("\r\n")
    if len(text) > MAX_PREFIX_LEN:
        raise ValidationError(f"Prefix must be at most {MAX_PREFIX_LEN} characters.")
    return text


def matches_tag(file_tag_key: str, collection_tag_key: str) -> bool:
    return file_tag_key == collection_tag_key or file_tag_key.startswith(collection_tag_key + "/")


def section_key(file_tag_key: str, collection_tag_key: str) -> str | None:
    prefix = collection_tag_key + "/"
    if not file_tag_key.startswith(prefix):
        return None
    rest = file_tag_key[len(prefix) :]
    return rest.split("/", 1)[0] or None


def section_label(key: str) -> str:
    words = key.replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else key


def strip_prefix(title: str, hide_prefix: str) -> str:
    if not hide_prefix:
        return title
    if title.casefold().startswith(hide_prefix.casefold()):
        trimmed = title[len(hide_prefix) :].lstrip()
        if trimmed:
            return trimmed
    return title


def detect_prefix(titles: Iterable[str], name: str) -> str:
    """Suggest a prefix to hide when multiple notes share `<name> - ` or `<name>: `."""
    titles = list(titles)
    base = name.strip()
    if not base or len(titles) < 2:
        return ""
    for sep in (" - ", " — ", ": "):
        candidate = f"{base}{sep}"
        cf = candidate.casefold()
        matches = [t for t in titles if t.casefold().startswith(cf) and len(t) > len(candidate)]
        if len(matches) >= 2:
            # Keep the exact casing of the first match.
            return matches[0][: len(candidate)]
    return ""


def suggest_prefixes(user, names: dict[str, str]) -> dict[str, str]:
    """detect_prefix for several tags at once, for the Tags page's Make a
    collection: `names` maps a tag key to the collection name it suggests.
    A tag's notes are those with it or a tag nested under it, as a
    collection's are."""
    if not names:
        return {}
    note_ids: dict[str, set] = {key: set() for key in names}
    rows = Tag.objects.filter(
        file__owner=user, file__kind=File.Kind.NOTE, file__deleted_at__isnull=True
    ).values_list("file_id", "key")
    for file_id, key in rows:
        parts = key.split("/")
        for i in range(1, len(parts) + 1):
            if (ancestor := "/".join(parts[:i])) in note_ids:
                note_ids[ancestor].add(file_id)
    wanted = {fid for ids in note_ids.values() if len(ids) >= 2 for fid in ids}
    if not wanted:
        return {}
    fms = dict(NoteMeta.objects.filter(file_id__in=wanted).values_list("file_id", "frontmatter"))
    titles = {f.pk: note_title(f, fms.get(f.pk) or {}) for f in File.objects.filter(pk__in=wanted)}
    out = {}
    for key, ids in note_ids.items():
        if len(ids) >= 2 and (prefix := detect_prefix(sorted(titles[i] for i in ids if i in titles), names[key])):
            out[key] = prefix
    return out


def _resolve_overview_note(owner, note_ref) -> File | None:
    if note_ref is None or note_ref == "":
        return None
    if isinstance(note_ref, File):
        note = note_ref
    else:
        try:
            uid = uuid.UUID(str(note_ref).strip())
        except ValueError:
            raise ValidationError("Overview note must be a valid note id.") from None
        note = File.objects.filter(
            pk=uid, owner=owner, kind=File.Kind.NOTE, deleted_at__isnull=True
        ).first()
    if note is None or note.owner_id != owner.pk or note.kind != File.Kind.NOTE or note.is_deleted:
        raise ValidationError("Overview note must be one of your notes.")
    return note


def create_collection(
    user,
    *,
    tag: str,
    name: str = "",
    colour: str = Collection.Colour.TEAL,
    description: str = "",
    overview_note=None,
    hide_prefix: str = "",
) -> Collection:
    if getattr(user, "is_agent", False):
        raise PermissionDenied("Only the account owner can create collections.")
    tag_name, tag_key = clean_tag(tag)
    cleaned_name = clean_name(name, tag_name)
    cleaned_colour = clean_colour(colour)
    cleaned_desc = clean_description(description)
    cleaned_prefix = clean_prefix(hide_prefix)
    overview = _resolve_overview_note(user, overview_note)
    try:
        with sync_atomic():
            return Collection.objects.create(
                owner=user,
                tag=tag_name,
                tag_key=tag_key,
                name=cleaned_name,
                colour=cleaned_colour,
                description=cleaned_desc,
                overview_note=overview,
                hide_prefix=cleaned_prefix,
            )
    except IntegrityError:
        raise ValidationError(f"You already have a collection for #{tag_name}.") from None


_UNSET = object()


def update_collection(
    user,
    collection: Collection,
    *,
    name=_UNSET,
    colour=_UNSET,
    description=_UNSET,
    overview_note=_UNSET,
    hide_prefix=_UNSET,
    is_archived=_UNSET,
) -> Collection:
    if collection.owner_id != user.pk:
        raise PermissionDenied("Only the owner can edit a collection.")
    fields: list[str] = []
    if name is not _UNSET:
        collection.name = clean_name(name, collection.tag)
        fields.append("name")
    if colour is not _UNSET:
        collection.colour = clean_colour(colour)
        fields.append("colour")
    if description is not _UNSET:
        collection.description = clean_description(description)
        fields.append("description")
    if overview_note is not _UNSET:
        collection.overview_note = _resolve_overview_note(user, overview_note)
        fields.append("overview_note")
    if hide_prefix is not _UNSET:
        collection.hide_prefix = clean_prefix(hide_prefix)
        fields.append("hide_prefix")
    if is_archived is not _UNSET:
        if not isinstance(is_archived, bool):
            raise ValidationError("is_archived must be a boolean.")
        collection.is_archived = is_archived
        fields.append("is_archived")
    if fields:
        with sync_atomic():
            collection.save(update_fields=fields + ["updated_at"])
    return collection


def delete_collection(user, collection: Collection) -> None:
    if collection.owner_id != user.pk:
        raise PermissionDenied("Only the owner can delete a collection.")
    with sync_atomic():
        collection.delete()


def visible_collections(user, *, include_archived: bool = False) -> list[CollectionEntry]:
    """Collections owned by `user` (or their principal) plus collections shared with them."""
    if not getattr(user, "is_authenticated", False):
        return []
    principal = permissions._principal(user)
    own_qs = Collection.objects.filter(owner=principal).select_related("owner", "overview_note")
    if not include_archived:
        own_qs = own_qs.filter(is_archived=False)
    own = list(own_qs)

    own_shares: dict = {}
    if own:
        for s in (
            Share.objects.filter(collection__in=own)
            .select_related("user")
            .order_by("user__username")
        ):
            own_shares.setdefault(s.collection_id, []).append(s)

    shared_qs = (
        Share.objects.filter(user=principal, collection__isnull=False)
        .exclude(collection__owner=principal)
        .select_related("collection__owner", "collection__overview_note")
    )
    if not include_archived:
        shared_qs = shared_qs.filter(collection__is_archived=False)

    entries: list[CollectionEntry] = []
    for coll in sorted(own, key=lambda c: (c.is_archived, c.name.casefold(), c.tag_key)):
        role = permissions._cap(user, permissions.OWNER)
        entries.append(
            CollectionEntry(
                collection=coll,
                role=role,
                shares=own_shares.get(coll.pk, []) if role == permissions.OWNER else [],
            )
        )
    shared_entries = [
        CollectionEntry(
            collection=s.collection,
            role=permissions._cap(user, s.role),
            shares=[],
        )
        for s in shared_qs
    ]
    shared_entries.sort(key=lambda e: (e.collection.name.casefold(), e.collection.tag_key))
    entries.extend(shared_entries)
    return entries


def resolve_collection(user, ref: str) -> CollectionEntry:
    """Resolve by UUID, tag (with or without #), or name (case-insensitive)."""
    raw = (ref or "").strip()
    if not raw:
        raise CollectionNotFound(ref)
    entries = visible_collections(user, include_archived=True)
    try:
        uid = uuid.UUID(raw)
    except ValueError:
        uid = None
    if uid is not None:
        for entry in entries:
            if entry.collection.pk == uid:
                return entry
        raise CollectionNotFound(ref)

    key = notefmt.tag_key(raw.lstrip("#"))
    low = raw.casefold()
    # Prefer own collections over shared ones when matching by tag or name.
    ordered = sorted(entries, key=lambda e: e.role != permissions.OWNER)
    for entry in ordered:
        if entry.collection.tag_key == key:
            return entry
    for entry in ordered:
        if entry.collection.name.casefold() == low:
            return entry
    raise CollectionNotFound(ref)


def collection_counts(user, entries: list[CollectionEntry]) -> dict[uuid.UUID, int]:
    """{collection.id: distinct live note+file+list count} for the sidebar."""
    if not entries:
        return {}
    by_owner: dict = {}
    for entry in entries:
        by_owner.setdefault(entry.collection.owner_id, []).append(entry.collection)

    q = Q()
    for owner_id, colls in by_owner.items():
        for coll in colls:
            q |= Q(file__owner_id=owner_id) & (
                Q(key=coll.tag_key) | Q(key__startswith=coll.tag_key + "/")
            )
    if not q:
        return {e.collection.pk: 0 for e in entries}

    # Count distinct live notes, files, lists matching each collection's tag.
    seen: dict[uuid.UUID, set] = {e.collection.pk: set() for e in entries}
    note_sets: dict[uuid.UUID, set] = {e.collection.pk: set() for e in entries}
    rows = Tag.objects.filter(q, file__deleted_at__isnull=True).values_list(
        "file_id", "file__owner_id", "file__kind", "key"
    )
    for file_id, owner_id, kind, key in rows:
        for coll in by_owner.get(owner_id, ()):
            if matches_tag(key, coll.tag_key):
                seen[coll.pk].add(file_id)
                if kind == File.Kind.NOTE:
                    note_sets[coll.pk].add(file_id)

    # Also include attachments embedded in matched notes.
    all_notes = set().union(*note_sets.values()) if note_sets else set()
    if all_notes:
        note_to_colls: dict = {}
        for coll_id, nids in note_sets.items():
            for nid in nids:
                note_to_colls.setdefault(nid, []).append(coll_id)
        for source_id, target_id in Link.objects.filter(
            source_id__in=all_notes,
            embed=True,
            target__kind=File.Kind.ATTACHMENT,
            target__deleted_at__isnull=True,
            target__owner_id=F("source__owner_id"),
        ).values_list("source_id", "target_id"):
            for coll_id in note_to_colls.get(source_id, ()):
                seen[coll_id].add(target_id)

    return {coll_id: len(fids) for coll_id, fids in seen.items()}


def _file_ids_for_collection(collection: Collection) -> tuple[set, set, set]:
    """Return (note_ids, list_ids, attachment_ids) for `collection`'s owner."""
    rows = Tag.objects.filter(
        file__owner_id=collection.owner_id,
        file__deleted_at__isnull=True,
    ).filter(
        Q(key=collection.tag_key) | Q(key__startswith=collection.tag_key + "/")
    ).values_list("file_id", "file__kind")

    note_ids: set = set()
    list_ids: set = set()
    att_ids: set = set()
    for file_id, kind in rows:
        if kind == File.Kind.NOTE:
            note_ids.add(file_id)
        elif kind == File.Kind.LIST:
            list_ids.add(file_id)
        elif kind == File.Kind.ATTACHMENT:
            att_ids.add(file_id)

    if note_ids:
        embedded = Link.objects.filter(
            source_id__in=note_ids,
            embed=True,
            target__kind=File.Kind.ATTACHMENT,
            target__deleted_at__isnull=True,
            target__owner_id=collection.owner_id,
        ).values_list("target_id", flat=True)
        att_ids.update(embedded)

    return note_ids, list_ids, att_ids


def _overview_excerpt(note: File) -> str:
    try:
        raw = get_store().get(note.storage_key).decode("utf-8", errors="replace")
    except Exception:
        return ""
    _, body_start = notefmt.split_frontmatter(raw)
    body = note_search.plain_text(raw[body_start:])
    text = " ".join(body.split())
    if len(text) <= OVERVIEW_EXCERPT_CHARS:
        return text
    return text[:OVERVIEW_EXCERPT_CHARS].rsplit(" ", 1)[0].rstrip(".,;:") + "…"


def _list_progress(files: list[File]) -> dict[uuid.UUID, tuple[int, int]]:
    if not files:
        return {}
    raws = get_store().get_many([f.storage_key for f in files])
    out: dict[uuid.UUID, tuple[int, int]] = {}
    for f, data in zip(files, raws):
        try:
            doc = listfmt.parse(data.decode("utf-8", errors="replace"))
            done = sum(1 for item in doc.items if item.checked)
            out[f.pk] = (done, len(doc.items))
        except Exception:
            out[f.pk] = (0, 0)
    return out


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp", ".ico"}


def _is_image_name(name: str) -> bool:
    low = name.lower()
    return any(low.endswith(ext) for ext in _IMAGE_EXTS)


def collection_contents(user, entry: CollectionEntry) -> CollectionContents:
    """Build everything the Collection Home page and MCP get_collection need."""
    coll = entry.collection
    note_ids, list_ids, att_ids = _file_ids_for_collection(coll)

    # Load notes, frontmatter, and tags.
    note_files = list(
        File.objects.filter(pk__in=note_ids, deleted_at__isnull=True)
        .select_related("owner", "folder")
        .order_by("-updated_at", "name")
    )
    fms = dict(NoteMeta.objects.filter(file_id__in=note_ids).values_list("file_id", "frontmatter"))
    tag_map: dict[uuid.UUID, list[tuple[str, str]]] = {}
    for fid, name, key in (
        Tag.objects.filter(file_id__in=note_ids | list_ids | att_ids)
        .order_by("key")
        .values_list("file_id", "name", "key")
    ):
        tag_map.setdefault(fid, []).append((name, key))

    notes: list[CollectionNote] = []
    note_titles_by_id: dict[uuid.UUID, str] = {}
    for f in note_files:
        title = note_title(f, fms.get(f.pk) or {})
        dtitle = strip_prefix(title, coll.hide_prefix)
        note_titles_by_id[f.pk] = dtitle
        ftags = tag_map.get(f.pk, [])
        subs = sorted({s for _, k in ftags if (s := section_key(k, coll.tag_key)) is not None})
        notes.append(
            CollectionNote(
                file=f,
                title=title,
                display_title=dtitle,
                tags=[n for n, _ in ftags],
                subtags=subs,
                path=display_path(user, f),
                updated_at=f.updated_at,
            )
        )

    # Overview note (only if readable by the viewer).
    overview: CollectionOverview | None = None
    ov = coll.overview_note
    if ov is not None and not ov.is_deleted and permissions.can_read(user, ov):
        ov_fm = (
            fms.get(ov.pk)
            if ov.pk in fms
            else (
                NoteMeta.objects.filter(file_id=ov.pk).values_list("frontmatter", flat=True).first()
                or {}
            )
        )
        ov_title = note_title(ov, ov_fm)
        overview = CollectionOverview(
            file=ov,
            title=ov_title,
            excerpt=_overview_excerpt(ov),
            path=display_path(user, ov),
        )

    # Group notes into sections by nested subtags (`#tag/<section>`).
    section_buckets: dict[str, list[CollectionNote]] = {}
    unsectioned: list[CollectionNote] = []
    for item in notes:
        if item.subtags:
            for s in item.subtags:
                section_buckets.setdefault(s, []).append(item)
        else:
            if overview is None or item.file.pk != overview.file.pk:
                unsectioned.append(item)

    sections = [
        SectionGroup(key=k, label=section_label(k), items=items)
        for k, items in sorted(section_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]

    # Attachments (tagged directly OR embedded in a note in this collection).
    att_files = list(
        File.objects.filter(pk__in=att_ids, deleted_at__isnull=True)
        .select_related("owner", "folder")
        .order_by("-updated_at", "name")
    )
    embedded_by: dict[uuid.UUID, uuid.UUID] = {}
    if att_ids and note_ids:
        for target_id, source_id in Link.objects.filter(
            source_id__in=note_ids, target_id__in=att_ids, embed=True
        ).values_list("target_id", "source_id"):
            embedded_by.setdefault(target_id, source_id)

    files_out: list[CollectionFile] = []
    for f in att_files:
        ftags = tag_map.get(f.pk, [])
        matched = next((n for n, k in ftags if matches_tag(k, coll.tag_key)), "")
        src_note = note_titles_by_id.get(embedded_by.get(f.pk), "")
        files_out.append(
            CollectionFile(
                file=f,
                name=f.name,
                tags=[n for n, _ in ftags],
                source_note_title=src_note,
                matched_tag=matched,
                is_image=_is_image_name(f.name),
            )
        )

    # Lists with stored tags matching the collection.
    list_files = list(
        File.objects.filter(pk__in=list_ids, deleted_at__isnull=True)
        .select_related("owner", "folder")
        .order_by("-updated_at", "name")
    )
    progress = _list_progress(list_files)
    list_names = list_titles(list_files)
    lists_out = [
        CollectionList(
            file=f,
            title=list_names[f.pk],
            done=progress.get(f.pk, (0, 0))[0],
            total=progress.get(f.pk, (0, 0))[1],
            tags=[n for n, _ in tag_map.get(f.pk, [])],
        )
        for f in list_files
    ]

    # Overlaps with other visible collections of the same owner.
    overlaps: list[CollectionOverlap] = []
    this_all = note_ids | list_ids | att_ids
    others = [
        e
        for e in visible_collections(user, include_archived=False)
        if e.collection.pk != coll.pk and e.collection.owner_id == coll.owner_id
    ]
    for other in others:
        o_notes, o_lists, o_atts = _file_ids_for_collection(other.collection)
        other_all = o_notes | o_lists | o_atts
        both = len(this_all & other_all)
        if both > 0:
            overlaps.append(
                CollectionOverlap(
                    entry=other,
                    both_count=both,
                    this_only_count=len(this_all - other_all),
                    other_only_count=len(other_all - this_all),
                )
            )
    overlaps.sort(key=lambda o: (-o.both_count, o.entry.collection.name.casefold()))

    return CollectionContents(
        entry=entry,
        overview=overview,
        sections=sections,
        unsectioned=unsectioned,
        notes=notes,
        files=files_out,
        lists=lists_out,
        overlaps=overlaps,
    )


def overlap_notes(
    contents: CollectionContents, other: Collection, *, mode: str = "both"
) -> list[CollectionNote]:
    """Filter `contents.notes` against `other` collection: 'both' or 'only'."""
    other_notes, _, _ = _file_ids_for_collection(other)
    if mode == "only":
        return [n for n in contents.notes if n.file.pk not in other_notes]
    return [n for n in contents.notes if n.file.pk in other_notes]


def collections_for_file(user, file: File, tag_keys: Iterable[str]) -> list[dict]:
    """Collections visible to `user` that `file` belongs to, with section info
    for breadcrumbs (`● vFitness > Spec`)."""
    keys = [notefmt.tag_key(k) for k in tag_keys if k]
    if not keys:
        return []
    out = []
    for entry in visible_collections(user, include_archived=False):
        coll = entry.collection
        if coll.owner_id != file.owner_id:
            continue
        if any(matches_tag(k, coll.tag_key) for k in keys):
            sec = next((s for k in keys if (s := section_key(k, coll.tag_key)) is not None), None)
            out.append(
                {
                    "id": str(coll.pk),
                    "name": coll.name,
                    "tag": coll.tag,
                    "tag_key": coll.tag_key,
                    "colour": coll.colour,
                    "section": section_label(sec) if sec else "",
                    "section_key": sec or "",
                    "collection": coll,
                }
            )
    return out


def shared_collections_for_owner(owner) -> list[dict]:
    """All of `owner`'s collections that are shared with at least one person,
    serialized for the client-side 'This will share...' confirmation warning."""
    shares = list(
        Share.objects.filter(collection__owner=owner)
        .select_related("collection", "user")
        .order_by("collection__name", "user__username")
    )
    if not shares:
        return []
    grouped: dict[uuid.UUID, dict] = {}
    for s in shares:
        coll = s.collection
        item = grouped.setdefault(
            coll.pk,
            {
                "id": str(coll.pk),
                "name": coll.name,
                "tag": coll.tag,
                "tag_key": coll.tag_key,
                "colour": coll.colour,
                "shares": [],
            },
        )
        item["shares"].append(
            {
                "username": s.user.username,
                "display_name": s.user.get_full_name() or s.user.username,
                "role": s.role,
            }
        )
    return list(grouped.values())


def newly_shared_collections(
    owner, old_tag_keys: Iterable[str], new_tag_keys: Iterable[str]
) -> list[dict]:
    """Shared collections of `owner` that match `new_tag_keys` and did NOT
    match `old_tag_keys`. Used to warn before a tag edit shares a file."""
    old_set = {notefmt.tag_key(k) for k in old_tag_keys if k}
    new_set = {notefmt.tag_key(k) for k in new_tag_keys if k}
    if not new_set or new_set <= old_set:
        return []
    triggered = []
    for coll in shared_collections_for_owner(owner):
        tk = coll["tag_key"]
        was_in = any(matches_tag(k, tk) for k in old_set)
        now_in = any(matches_tag(k, tk) for k in new_set)
        if now_in and not was_in:
            triggered.append(coll)
    return triggered


def serialize_collection(entry: CollectionEntry) -> dict:
    """Wire representation for /api/collections and MCP tools."""
    coll = entry.collection
    return {
        "id": str(coll.pk),
        "tag": coll.tag,
        "tag_key": coll.tag_key,
        "name": coll.name,
        "colour": coll.colour,
        "description": coll.description,
        "overview_note_id": str(coll.overview_note_id) if coll.overview_note_id else None,
        "hide_prefix": coll.hide_prefix,
        "is_archived": coll.is_archived,
        "owner": coll.owner.username,
        "role": entry.role,
        "shares": [
            {
                "username": s.user.username,
                "display_name": s.user.get_full_name() or s.user.username,
                "role": s.role,
            }
            for s in entry.shares
        ],
        "updated_at": int(coll.updated_at.timestamp() * 1000),
    }


# --- the Inbox, and filing into and out of collections -------------------------
#
# The Inbox is what someone hasn't put in any of their collections yet: their
# own notes and lists, minus what never belongs in one (vTodo #609). The native
# app works out the same thing from its index (native/ui collections.ts
# `inboxExcluded`), held together by server-collection-fixtures.json
# (scripts/collection_fixtures.py).

INBOX_KINDS = (File.Kind.NOTE, File.Kind.LIST)
# A daily note is named by its date (DAILY_NOTES_FORMAT, 2026-11-07); Dreams
# notes are "Dreams 2026-11-07" (apps.files.importing). Either one numbered
# because its name was taken ("2026-11-07 2", apps.files.normalize) is still
# one.
_DAILY_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}( [0-9]+)?")
_DREAMS_NAME = re.compile(r"dreams [0-9]{4}-[0-9]{2}-[0-9]{2}( [0-9]+)?", re.IGNORECASE)
# The same two, for the database, with the note's .md in any case.
_DAILY_NAME_SQL = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}( [0-9]+)?(\.md)?$"
_DREAMS_NAME_SQL = r"^dreams [0-9]{4}-[0-9]{2}-[0-9]{2}( [0-9]+)?(\.md)?$"
# Tags that mark a note as a tool's own, not something to file.
_INBOX_SKIP_TAGS = ("template", "agent-memory")


def _note_stem(name: str) -> str:
    return name[:-3] if name.lower().endswith(".md") else name


def inbox_excluded(kind: str, name: str, tag_keys: Iterable[str], item_note: bool) -> bool:
    """Whether a file of its owner's is never in the Inbox, whatever its
    tags: daily notes, Dreams, templates, agent memories, notes on list
    items, attachments, and files whose name starts with "_" (hidden).
    `name` is the file's name with its suffix ("2026-11-07.md")."""
    if kind not in INBOX_KINDS:
        return True
    if name.startswith("_"):
        return True
    if kind == File.Kind.NOTE:
        stem = _note_stem(name)
        if _DAILY_NAME.fullmatch(stem) or _DREAMS_NAME.fullmatch(stem):
            return True
        if item_note:
            return True
    for key in tag_keys:
        key = notefmt.tag_key(key)
        if any(key == skip or key.startswith(skip + "/") for skip in _INBOX_SKIP_TAGS):
            return True
    return False


@dataclass
class InboxItem:
    file: File
    title: str
    tags: list[str]
    updated_at: object


def _tag_q(keys: Iterable[str]) -> Q:
    """Tag rows whose key is one of `keys` or under one (matches_tag)."""
    q = Q(pk__in=[])
    for key in keys:
        q |= Q(key=key) | Q(key__startswith=key + "/")
    return q


def _unfiled_queryset(principal):
    """inbox_excluded and "in none of their collections", as one query."""
    coll_keys = Collection.objects.filter(owner=principal).values_list("tag_key", flat=True)
    out_tags = _tag_q([*coll_keys, *_INBOX_SKIP_TAGS])
    note = Q(kind=File.Kind.NOTE)
    return (
        File.objects.filter(owner=principal, kind__in=INBOX_KINDS, deleted_at__isnull=True, folder__isnull=True)
        .exclude(name__startswith="_")
        .exclude(note & (Q(name__iregex=_DAILY_NAME_SQL) | Q(name__iregex=_DREAMS_NAME_SQL)))
        .exclude(note & Q(note_meta__frontmatter__has_key=notes.LIST_KEY))
        .exclude(Exists(Tag.objects.filter(out_tags, file=OuterRef("pk"))))
    )


def unfiled_count(user) -> int:
    """How many things are in the Inbox, without loading them."""
    return _unfiled_queryset(permissions._principal(user)).count()


def unfiled(user) -> list[InboxItem]:
    """The Inbox: `user`'s own live notes and lists that are in none of
    their collections (archived ones included: an archived collection still
    holds its notes), newest change first. Files in a shared folder are
    left out, as they already live somewhere."""
    files = list(_unfiled_queryset(permissions._principal(user)).order_by("-updated_at", "name"))
    if not files:
        return []
    ids = [f.pk for f in files]
    tag_names: dict = {}
    for fid, name in Tag.objects.filter(file_id__in=ids).order_by("key").values_list("file_id", "name"):
        tag_names.setdefault(fid, []).append(name)
    note_ids = [f.pk for f in files if f.kind == File.Kind.NOTE]
    fms = dict(NoteMeta.objects.filter(file_id__in=note_ids).values_list("file_id", "frontmatter"))
    list_names = list_titles(f for f in files if f.kind == File.Kind.LIST)
    return [
        InboxItem(
            file=f,
            title=note_title(f, fms.get(f.pk) or {}) if f.kind == File.Kind.NOTE else list_names[f.pk],
            tags=tag_names.get(f.pk, []),
            updated_at=f.updated_at,
        )
        for f in files
    ]


class ShareConfirmationNeeded(Exception):
    """Filing would put files in a shared collection: ask first."""

    def __init__(self, collections: list[dict]):
        names = ", ".join(c["name"] for c in collections)
        super().__init__(f"This shares the files through {names}. Confirm to go ahead.")
        self.collections = collections


@dataclass
class FilingResult:
    file: File
    changed: bool
    note: str = ""


def _owned_collection(user, collection: Collection) -> Collection:
    if collection.owner_id != permissions._principal(user).pk:
        raise PermissionDenied("Only the collection's owner can file things in it.")
    return collection


def _filing_files(user, collection: Collection, files: Iterable[File]) -> list[File]:
    out: dict = {}
    for f in files:
        if f.pk in out:
            continue
        if f.is_deleted:
            raise ValidationError(f"{f.name} is deleted.")
        if f.owner_id != collection.owner_id:
            raise ValidationError(f"{f.name} isn't yours, so it can't be in your collection.")
        if not permissions.can_edit(user, f):
            raise PermissionDenied(f"You can't edit {f.name}.")
        out[f.pk] = f
    return list(out.values())


def _lock(files: list[File]) -> list[File]:
    """The files again, locked for this transaction (in id order, so two
    filings can't deadlock), and still live."""
    locked = {f.pk: f for f in File.objects.select_for_update(of=("self",)).filter(pk__in=[f.pk for f in files]).order_by("pk")}
    out = []
    for f in files:
        current = locked.get(f.pk)
        if current is None or current.is_deleted:
            raise ValidationError(f"{f.name} is deleted.")
        out.append(current)
    return out


def _current_keys(f: File) -> set[str]:
    return set(Tag.objects.filter(file=f).values_list("key", flat=True))


def _read_text(f: File) -> str:
    try:
        return get_store().get(f.storage_key).decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError(f"{f.name} isn't text vJournal can edit safely.") from None


def add_to_collection(
    user,
    collection: Collection,
    files: Iterable[File],
    *,
    section: str | None = None,
    confirm_share: bool = False,
) -> list[FilingResult]:
    """Put notes, lists and files in `collection` by giving them its tag,
    or `#<tag>/<section>` with a section. A note gets the tag in its
    frontmatter (`tags:`), as one new revision; a list or a file gets a
    stored tag. Something already in the collection is left alone unless a
    section is asked for. Raises ShareConfirmationNeeded, changing nothing,
    when that would share files through a shared collection and
    `confirm_share` isn't set."""
    _owned_collection(user, collection)
    files = _filing_files(user, collection, files)
    tag = collection.tag
    if section is not None and section.strip():
        sec = notefmt.clean_tag(section.strip().lstrip("#/"))
        if sec is None or "/" in sec:
            raise ValidationError(f"{section!r} isn't a section name. Use letters, numbers, - or _.")
        tag = f"{collection.tag}/{sec}"
    key = notefmt.tag_key(tag)

    def already(keys: set[str]) -> bool:
        if tag != collection.tag:
            return key in keys
        return any(matches_tag(k, collection.tag_key) for k in keys)

    results = []
    with sync_atomic():
        # Everything is decided after locking, so a share or a tag added
        # meanwhile is seen. Raising rolls the whole filing back.
        files = _lock(files)
        current = {f.pk: _current_keys(f) for f in files}
        if not confirm_share:
            triggered: dict = {}
            for f in files:
                keys = current[f.pk]
                if not already(keys):
                    for c in newly_shared_collections(collection.owner, keys, keys | {key}):
                        triggered.setdefault(c["id"], c)
            if triggered:
                raise ShareConfirmationNeeded(list(triggered.values()))
        for f in files:
            if already(current[f.pk]):
                results.append(FilingResult(file=f, changed=False, note="already in it"))
                continue
            if f.kind == File.Kind.NOTE:
                new = file_tags.retag(_read_text(f), add=[tag])
                changed = notes.write_file(f.pk, new.encode(), author=user, ops=[{"op": "file_in", "tags": [tag]}]).changed
            else:
                changed = bool(file_tags.add(f, [tag]))
            results.append(FilingResult(file=f, changed=changed, note="" if changed else "already in it"))
        if any(r.changed and r.file.kind == File.Kind.NOTE for r in results):
            notes.resolve_links(collection.owner)
    return results


def remove_from_collection(user, collection: Collection, files: Iterable[File]) -> list[FilingResult]:
    """Take notes, lists and files out of `collection`: remove its tag and
    every `#<tag>/...` tag from them (a note's frontmatter and body, a list's
    or file's stored tags). A file that's in only because a note in the
    collection embeds it can't be taken out on its own, and neither can a
    note whose tags vJournal can't rewrite safely: both raise, changing
    nothing."""
    _owned_collection(user, collection)
    files = _filing_files(user, collection, files)
    results = []
    with sync_atomic():
        # Read and checked after locking; raising rolls everything back.
        for f in _lock(files):
            if f.kind == File.Kind.NOTE:
                names = [
                    n
                    for n, k in Tag.objects.filter(file=f).values_list("name", "key")
                    if matches_tag(k, collection.tag_key)
                ]
                if not names:
                    results.append(FilingResult(file=f, changed=False, note="not in it"))
                    continue
                new = file_tags.retag(_read_text(f), remove=names)
                left = [t.name for t in notefmt.parse(new).tags if matches_tag(t.key, collection.tag_key)]
                if left:
                    raise ValidationError(
                        f"Couldn't take #{left[0]} out of {f.name} safely. Edit the note to remove it."
                    )
                changed = notes.write_file(f.pk, new.encode(), author=user, ops=[{"op": "file_out", "tags": names}]).changed
            else:
                stored = [
                    n
                    for n, k in Tag.objects.filter(file=f, stored=True).values_list("name", "key")
                    if matches_tag(k, collection.tag_key)
                ]
                if not stored:
                    if f.kind == File.Kind.ATTACHMENT:
                        _, _, att_ids = _file_ids_for_collection(collection)
                        if f.pk in att_ids:
                            raise ValidationError(
                                f"{f.name} is in {collection.name} because a note in it embeds it. "
                                "Take it out of that note instead."
                            )
                    results.append(FilingResult(file=f, changed=False, note="not in it"))
                    continue
                changed = bool(file_tags.remove(f, stored))
            results.append(FilingResult(file=f, changed=changed, note="" if changed else "not in it"))
        if any(r.changed and r.file.kind == File.Kind.NOTE for r in results):
            notes.resolve_links(collection.owner)
    return results
