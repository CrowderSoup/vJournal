"""Notes and attachments: storing them and indexing what notes contain.

Writes follow apps.files.services: the new object goes into the store
first, and the database points at it only when the transaction commits.
Contents are stored byte for byte. Nothing here rewrites a note, so syntax
vJournal doesn't understand (callouts, Dataview, ...) survives as written.

A note's links, tags, and frontmatter are re-extracted (apps.files.notefmt)
in the same transaction that makes a revision current, so the index always
matches NoteMeta.revision. So are its chunks for semantic search
(apps.files.semantic), whose embeddings follow after the commit.

Links resolve the way Obsidian resolves them, among the owner's live files:

1. `./x` and `../x` are relative to the linking note's folder.
2. A link without an extension means the .md note first, then a file with
   exactly that name ([[photo.png]], or an attachment with no extension),
   then a list ([[Groceries]] for Groceries.list).
3. A full path from the vault root wins ([[Projects/Plan]]).
4. Otherwise any file whose path ends with the link ([[Plan]] or
   [[Projects/Plan]] for Work/Projects/Plan.md). If several match, the one in
   the linking note's folder, then the shortest path.

Matching ignores case. A link that matches nothing is kept with no target,
and resolve_links() picks it up once the file exists. A link that names a
folder the file isn't in resolves by name, when only one file has it.

A note whose frontmatter says `list: "[[Groceries]]"` is a note on one of
that list's items. resolve_links() records the list (File.item_list) when
it's the note owner's own, and the note is then shared with the list.
"""

from __future__ import annotations

from .syncjournal import _mark, sync_atomic

import mimetypes
import posixpath
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from django.contrib.postgres.search import SearchVector
from django.db import connection, transaction
from django.db.models import Q, TextField, Value
from django.utils import timezone

from . import names, notefmt, semantic
from .models import File, Folder, Link, NoteMeta, Revision, Tag, validate_name
from .services import Conflict, sha256
from .storage import MARKDOWN, get_store, revision_key

NOTE_SUFFIX = ".md"
LIST_SUFFIX = ".list"
# The frontmatter key that names an item note's list.
LIST_KEY = "list"
KINDS = (File.Kind.NOTE, File.Kind.ATTACHMENT)
# Postgres text search configuration: English stemming, so "running" finds "run".
SEARCH_CONFIG = "english"
# A tsvector holds at most 1 MB. Notes are far smaller; this only guards
# against a pasted log or dump.
MAX_INDEXED_CHARS = 500_000


@dataclass
class WriteResult:
    file: File
    changed: bool  # a new revision was written
    restored: bool = False  # it had been deleted and is live again


def kind_for(name: str) -> str:
    return File.Kind.NOTE if name.lower().endswith(NOTE_SUFFIX) else File.Kind.ATTACHMENT


def content_type_for(file: File) -> str:
    if file.kind != File.Kind.ATTACHMENT:
        return MARKDOWN
    guessed, _ = mimetypes.guess_type(file.name)
    return guessed or "application/octet-stream"


def create_file(owner, folder: Folder | None, name: str, data: bytes, *, author=None, ops: list) -> File:
    """A new note or attachment (by its name), at revision 1. A name the
    owner already uses gets a number (apps.files.names)."""
    validate_name(name)
    with sync_atomic():
        name = names.free_name(owner, name)
        file = File.objects.create(owner=owner, folder=folder, name=name, kind=kind_for(name), revision=1)
        _put_revision(file, 1, data, author, ops)
        if file.kind == File.Kind.NOTE:
            index_note(file, data)
    return file


def write_file(
    file_id, data: bytes, *, author=None, ops: list, restore: bool = False, base_revision: int | None = None
) -> WriteResult:
    """Make `data` the file's current contents.

    Writes a revision only if the bytes differ from the current revision, so
    writing the same thing twice changes nothing. With restore=True a
    deleted file comes back (raises IntegrityError if another live file has
    taken its path). With base_revision, raises services.Conflict if the
    file has moved past it.
    """
    with sync_atomic():
        file = File.objects.select_for_update(of=("self",)).select_related("folder").get(pk=file_id, kind__in=KINDS)
        if base_revision is not None and file.revision != base_revision:
            raise Conflict(file.revision)
        fields = []
        restored = restore and file.restore()
        if restored:
            fields.append("deleted_at")
            if names.restore_name(file):
                fields.append("name")

        changed = current_sha256(file) != sha256(data)
        if changed:
            number = file.revision + 1
            _put_revision(file, number, data, author, ops)
            file.revision = number
            fields.append("revision")
        if fields:
            file.save(update_fields=fields + ["updated_at"])
        if file.kind == File.Kind.NOTE and (changed or not index_is_current(file)):
            index_note(file, data)
    return WriteResult(file=file, changed=changed, restored=restored)


def mark_deleted(file: File) -> None:
    """Soft delete, as for lists: the row, revisions, and objects stay.

    File.soft_delete() as one conditional UPDATE, so a file that's already
    deleted keeps its deletion time."""
    now = timezone.now()
    File.objects.filter(pk=file.pk, deleted_at__isnull=True).update(deleted_at=now, updated_at=now)


def current_sha256(file: File) -> str | None:
    digest = Revision.objects.filter(file=file, number=file.revision).values_list("sha256", flat=True).first()
    if digest is None:
        return None
    if not digest:  # written before revisions recorded a hash
        return sha256(get_store().get(file.storage_key))
    return digest


def index_is_current(file: File) -> bool:
    return NoteMeta.objects.filter(
        file=file, revision=file.revision, parser_version=notefmt.PARSER_VERSION
    ).exists()


def index_note(file: File, data: bytes, resolver: LinkResolver | None = None) -> None:
    """Replace the note's frontmatter, links, and tags with what its current
    contents hold. Links resolve against `resolver` if given; otherwise they
    are stored unresolved (except [[#Heading]] in the same note) until
    resolve_links() runs."""
    text = data.decode("utf-8", errors="replace")
    parsed = notefmt.parse(text)
    with sync_atomic():
        NoteMeta.objects.update_or_create(
            file=file,
            defaults={
                "revision": file.revision,
                "parser_version": notefmt.PARSER_VERSION,
                "frontmatter": _clean(parsed.frontmatter),
                "frontmatter_valid": parsed.frontmatter_valid,
            },
        )
        if connection.vendor == "postgresql":
            NoteMeta.objects.filter(pk=file.pk).update(search=_search_vector(file, text, parsed))
            semantic.index_chunks(file, text, parsed)
        old_embeds = set(
            Link.objects.filter(source=file, embed=True, target__isnull=False).values_list("target_id", flat=True)
        )
        Link.objects.filter(source=file).delete()
        source_path = file.path if resolver is not None else ""
        created_links = [
            Link(
                source=file,
                target=_target(file, link.target, source_path, resolver),
                target_path=_clean(link.target),
                subpath=_clean(link.subpath),
                alias=_clean(link.alias),
                embed=link.embed,
                position=link.position,
            )
            for link in parsed.links
        ]
        Link.objects.bulk_create(created_links)
        new_embeds = {l.target_id for l in created_links if l.embed and l.target_id is not None}
        if old_embeds or new_embeds:
            _mark(files=old_embeds | new_embeds)
        _rebuild_tags(file, parsed.tags)


def _rebuild_tags(file: File, parsed_tags) -> None:
    """Replace the tags that come from the text. Stored ones stay."""
    Tag.objects.filter(file=file, stored=False).delete()
    stored = {tag.key: tag for tag in Tag.objects.filter(file=file)}
    new = []
    for ref in parsed_tags:
        key = _clean(ref.key)
        tag = stored.pop(key, None)
        if tag is None:
            new.append(
                Tag(
                    file=file,
                    name=_clean(ref.name),
                    key=key,
                    in_frontmatter=ref.in_frontmatter,
                    in_body=ref.in_body,
                )
            )
        elif (tag.in_frontmatter, tag.in_body) != (ref.in_frontmatter, ref.in_body):
            tag.in_frontmatter, tag.in_body = ref.in_frontmatter, ref.in_body
            tag.save(update_fields=["in_frontmatter", "in_body"])
    # Stored tags the text no longer has.
    Tag.objects.filter(pk__in=[t.pk for t in stored.values() if t.in_frontmatter or t.in_body]).update(
        in_frontmatter=False, in_body=False
    )
    Tag.objects.bulk_create(new)


def resolve_links(owner) -> int:
    """Point every link in the owner's notes at the file it names now.
    Returns how many links changed target."""
    folders = folder_paths(Folder.objects.filter(owner=owner))
    resolver = LinkResolver.for_owner(owner, folders)
    changed = []
    touched_embeds = set()
    links = Link.objects.filter(source__owner=owner).select_related("source").order_by("pk")
    for link in links.iterator(chunk_size=2000):
        source_path = file_path(link.source, folders)
        target = _target(link.source, link.target_path, source_path, resolver)
        target_id = target.pk if target is not None else None
        if link.target_id != target_id:
            if link.embed:
                if link.target_id is not None:
                    touched_embeds.add(link.target_id)
                if target_id is not None:
                    touched_embeds.add(target_id)
            link.target_id = target_id
            changed.append(link)
    Link.objects.bulk_update(changed, ["target"], batch_size=500)
    if touched_embeds:
        _mark(files=touched_embeds)
    _resolve_item_lists(owner, resolver, folders)
    return len(changed)


def list_link(frontmatter: dict) -> str | None:
    """What an item note's `list: "[[Groceries]]"` links to, or None. An
    unquoted [[Groceries]] reads as a list in a list, and counts too."""
    value = frontmatter.get(LIST_KEY)
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], list) and len(value[0]) == 1:
        value = f"[[{value[0][0]}]]"
    if not isinstance(value, str):
        return None
    m = _LIST_LINK.fullmatch(value.strip())
    return m.group(1).strip() if m else None


_LIST_LINK = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")


def _resolve_item_lists(owner, resolver: LinkResolver, folders: dict) -> None:
    """Point each of the owner's notes at the list its frontmatter names, if
    that's one of the owner's lists. Saved one by one, so the sync journal
    sees who gains or loses the note."""
    named = dict(
        NoteMeta.objects.filter(file__owner=owner, frontmatter__has_key=LIST_KEY).values_list("file_id", "frontmatter")
    )
    notes = File.objects.filter(owner=owner, kind=File.Kind.NOTE).filter(
        Q(pk__in=named.keys()) | Q(item_list__isnull=False)
    )
    for note in notes.select_related("folder"):
        target = list_link(named.get(note.pk) or {})
        found = resolver.resolve(target, file_path(note, folders)) if target else None
        list_id = found.pk if found is not None and found.kind == File.Kind.LIST else None
        if note.item_list_id != list_id:
            note.item_list_id = list_id
            note.save(update_fields=["item_list"])


class LinkResolver:
    """Finds the file a link names, the way Obsidian does (see the module
    docstring), and by its name alone when the folder it names is gone.
    Built from a snapshot of one owner's live files."""

    def __init__(self, files: list[tuple[File, str]]):
        self._by_path: dict[str, list[tuple[File, str]]] = defaultdict(list)
        self._by_name: dict[str, list[tuple[File, str]]] = defaultdict(list)
        for file, path in files:
            self._by_path[_fold(path)].append((file, path))
            self._by_name[_fold(posixpath.basename(path))].append((file, path))

    @classmethod
    def for_owner(cls, owner, folders: dict | None = None) -> LinkResolver:
        if folders is None:
            folders = folder_paths(Folder.objects.filter(owner=owner))
        files = File.objects.filter(owner=owner, deleted_at__isnull=True).only("id", "name", "folder", "kind")
        return cls([(f, file_path(f, folders)) for f in files])

    def resolve(self, target: str, source_path: str) -> File | None:
        wanted = target.replace("\\", "/").strip()
        source_dir = posixpath.dirname(source_path)
        if wanted.startswith(("./", "../")):
            wanted = posixpath.normpath(posixpath.join(source_dir, wanted))
            if wanted == "..":
                return None
            # Above the top: written from a folder the note has since left.
            # The fallback below finds it by name.
            while wanted.startswith("../"):
                wanted = wanted[3:]
        wanted = wanted.strip("/")
        if not wanted:
            return None
        candidates = (
            [wanted] if wanted.lower().endswith(NOTE_SUFFIX) else [wanted + NOTE_SUFFIX, wanted, wanted + LIST_SUFFIX]
        )
        for candidate in candidates:
            if exact := self._by_path.get(_fold(candidate)):
                return _best(exact, candidate, source_dir)
        for candidate in candidates:
            tail = "/" + _fold(candidate)
            matches = [
                (f, p) for f, p in self._by_name.get(_fold(posixpath.basename(candidate)), []) if ("/" + _fold(p)).endswith(tail)
            ]
            if matches:
                return _best(matches, candidate, source_dir)
        # A link that names a folder the note isn't in, such as one it left
        # when folders went away: names are unique per person, so the name
        # alone finds it, as long as only one note has it.
        for candidate in candidates:
            if "/" in candidate:
                matches = self._by_name.get(_fold(posixpath.basename(candidate)), [])
                if len(matches) == 1:
                    return matches[0][0]
        return None


def folder_paths(folders) -> dict:
    """Folder id -> path, for a set of folders that includes every parent."""
    rows = {f.pk: (f.parent_id, f.name) for f in folders}
    paths: dict = {}

    def path(folder_id):
        if folder_id not in paths:
            parent, name = rows[folder_id]
            paths[folder_id] = name if parent is None else f"{path(parent)}/{name}"
        return paths[folder_id]

    for folder_id in rows:
        path(folder_id)
    return paths


def file_path(file: File, folders: dict) -> str:
    return f"{folders[file.folder_id]}/{file.name}" if file.folder_id else file.name


# --- helpers ---------------------------------------------------------------------


def _put_revision(file: File, number: int, data: bytes, author, ops: list) -> None:
    get_store().put(revision_key(file.id, number), data, content_type_for(file))
    Revision.objects.create(file=file, number=number, author=author, ops=ops, size=len(data), sha256=sha256(data))


def note_title(file: File, frontmatter: dict) -> str:
    """The frontmatter's title if it has one, otherwise the file name without .md."""
    title = frontmatter.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    name = file.name
    return name[: -len(NOTE_SUFFIX)] if name.lower().endswith(NOTE_SUFFIX) else name


def _search_vector(file: File, text: str, parsed: notefmt.ParsedNote):
    body = text[parsed.body_start :][:MAX_INDEXED_CHARS]
    aliases = parsed.frontmatter.get("aliases") or parsed.frontmatter.get("alias") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    title = " ".join([note_title(file, parsed.frontmatter), file.name, *(a for a in aliases if isinstance(a, str))])
    headings = " ".join(m.group(1) for m in _HEADING.finditer(body))
    # Nested tags (#project/vjournal) count as each part.
    tags = " ".join(t.name.replace("/", " ") for t in parsed.tags)
    folder = file.folder.path.replace("/", " ") if file.folder_id else ""

    def part(value: str, weight: str):
        return SearchVector(Value(_clean(value), output_field=TextField()), weight=weight, config=SEARCH_CONFIG)

    return part(title, "A") + part(f"{tags} {headings}", "B") + part(folder, "C") + part(body, "D")


_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)


def _target(source: File, target_path: str, source_path: str, resolver: LinkResolver | None) -> File | None:
    if not target_path:  # [[#Heading]]: this note
        return source
    if resolver is None:
        return None
    return resolver.resolve(target_path, source_path)


def _best(matches: list[tuple[File, str]], wanted: str, source_dir: str) -> File:
    def rank(match):
        _, path = match
        return (
            not path.endswith(wanted),  # same case as written
            posixpath.dirname(path) != source_dir,  # next to the linking note
            path.count("/"),  # closest to the vault root
            len(path),
            path,
        )

    return min(matches, key=rank)[0]


def _fold(text: str) -> str:
    # NFC first: a vault synced from a Mac can have decomposed file names.
    return unicodedata.normalize("NFC", text).casefold()


def _clean(value):
    """Postgres text and jsonb can't hold NUL characters."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value
