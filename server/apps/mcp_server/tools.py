"""vJournal's MCP tools. Every action the UI can do, an agent can do.

Each tool runs as the person whose OAuth token the client presented, and goes
through the same services as everything else (apps.files.services and
apps.files.sharing), so permissions, revisions, and conflicts work the same.

Lists are referred to by path as you see them (`Groceries`,
`Shared/aaron/Household/Groceries`) or by id (apps.files.paths). Item
edits return the list's new revision. Pass it back as base_revision on the next
edit and a change someone else made in between becomes a conflict instead of
being silently overwritten.

Notes work the same way: read_note returns the revision, and update_note
needs it back. Appends need none, so two of them never collide.
"""

from __future__ import annotations

import datetime
import logging
import time
import uuid
from functools import wraps

import sentry_sdk
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, close_old_connections, connection, transaction
from django.urls import reverse
from apps.files.syncjournal import sync_atomic
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

import observability
from observability import profiling
from apps.files import collections, daily, editing, exporting, item_notes, listfmt, memory, services, sharing
from apps.files import notefmt, permissions, reading
from apps.files import tags as file_tags
from apps.files import search as note_search
from apps.files.models import Collection, File
from apps.files.paths import (
    PathNotFound,
    display_path,
    resolve,
    resolve_deleted_file,
    resolve_file,
    resolve_folder,
)

from .auth import SCOPE, DjangoTokenVerifier

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
vJournal holds plain-text lists (groceries, packing, household chores) that \
people share. A list is a title and items, optionally grouped in sections. \
Items have a stable id: use it to check, rename, move, or remove them. Dateless \
checklists belong here; anything with a due date, owner, or status is a vTodo \
task instead. There are no folders for your own things: a note or list goes \
by its name (names are unique per person), and #tags group notes. A Collection \
is a tag promoted into a home page (list_collections, get_collection): nested \
tags like #vfitness/spec become sections inside it. File notes, lists and \
files into one with add_to_collection (out with remove_from_collection), and \
see what isn't filed yet with list_unfiled (the Inbox). Names that repeat \
the collection ("vFitness - spec") lose the prefix with drop_collection_prefix. \
Sharing a collection shares everything with its tag. Folders are only for sharing: what's in a \
shared folder, yours included, appears under Shared/<owner>/<folder>/, and a \
file shared on its own or via a collection under Shared/<owner>/. vJournal \
also holds notes (Markdown): find them with search, open one with read_note, \
and see what links to it with backlinks. To jot something down for today, use \
append_to_daily. To change a note, prefer append_to_note; update_note replaces \
the whole text and needs the revision from read_note. Write Markdown with \
[[wikilinks]] to other notes, #tags, and frontmatter between --- lines. For \
long-term agent memories across conversations, use remember, recall, and \
forget: any note tagged #agent-memory is a memory, visible and editable like \
any other note."""

server = MCPServer(
    "vjournal",
    instructions=INSTRUCTIONS,
    token_verifier=DjangoTokenVerifier(),
    auth=AuthSettings(
        issuer_url=f"{settings.PUBLIC_URL}/o",
        resource_server_url=settings.MCP_RESOURCE_URL,
        required_scopes=[SCOPE],
        # DjangoTokenVerifier checks the token's audience itself.
        validate_token_resource=False,
    ),
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


def current_user():
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("not signed in")
    try:
        return get_user_model().objects.get(pk=token.subject, is_active=True)
    except get_user_model().DoesNotExist:
        raise ToolError("not signed in") from None


def tool(annotations: ToolAnnotations):
    """Register a synchronous Django function as an async MCP tool, with the
    caller's user as its first argument and expected failures turned into
    messages an agent can act on."""

    read_only = bool(annotations.read_only_hint)

    def decorate(fn):
        @wraps(fn)
        async def run(*args, **kwargs):
            # A worker thread of its own, not the one thread all MCP requests
            # would share (see DjangoTokenVerifier.verify_token): one slow
            # search or export shouldn't stall everyone else's calls. Each call
            # does all its work, transaction included, in that one thread.
            # The span (observability/) wraps the thread hop, so the tool's SQL
            # nests under it in the trace.
            with sentry_sdk.start_span(op="mcp.tool", name=fn.__name__):
                return await sync_to_async(_call, thread_sensitive=False)(fn, args, kwargs, read_only)

        # MCPServer reads the signature and docstring; hide the user parameter.
        import inspect

        sig = inspect.signature(fn)
        run.__signature__ = sig.replace(parameters=list(sig.parameters.values())[1:])
        return server.tool(annotations=annotations)(run)

    return decorate


def _call(fn, args, kwargs, read_only):
    # Tools run in a worker thread, outside Django's request cycle, so do what
    # that cycle does: drop connections that are stale or past CONN_MAX_AGE
    # before and after, or an idle connection the database has since closed
    # breaks the next call.
    close_old_connections()
    start = time.monotonic()
    try:
        # Profile samples labelled with the tool (observability/profiling.py).
        # request_thread lets the request's wall-clock profile ("POST /mcp")
        # see this thread too.
        with profiling.request_thread(label=False), profiling.endpoint(f"tool {fn.__name__}"):
            return _run(fn, args, kwargs, read_only)
    finally:
        close_old_connections()
        # GlitchTip keeps only aggregate timings, so the tool span alone can't
        # say which call was slow. This log line, with its trace id, can.
        seconds = time.monotonic() - start
        if seconds >= settings.MCP_SLOW_TOOL_SECONDS:
            log.warning("MCP tool %s took %.1fs", fn.__name__, seconds)


def _run(fn, args, kwargs, read_only):
    user = current_user()
    observability.set_user(user)
    try:
        if read_only:
            # Reads don't need a transaction or native sync's clock lock, and
            # staying outside atomic() lets slow non-DB work (ONNX embeddings,
            # S3 fetches) release the pooled DB connection instead of holding a
            # pool slot and PgBouncer transaction open.
            return fn(user, *args, **kwargs)
        # One transaction per writing tool call: a tool that does two things
        # (create a folder, then share it) does both or neither.
        with transaction.atomic():
            _limit_lock_waits()
            with sync_atomic():
                return fn(user, *args, **kwargs)
    except OperationalError as exc:
        if getattr(getattr(exc, "__cause__", None), "sqlstate", None) != LOCK_NOT_AVAILABLE:
            sentry_sdk.capture_exception()
            raise
        log.warning("MCP tool %s gave up waiting for a lock", fn.__name__)
        raise ToolError(
            "vJournal is busy saving other changes right now. Nothing was changed; try again in a moment."
        ) from None
    except services.Conflict as exc:
        raise ToolError(
            f"It changed since the revision you sent; it's now at revision {exc.current_revision}. "
            "Read it again (get_list or read_note) and redo the edit if it still makes sense."
        ) from None
    except collections.CollectionNotFound as exc:
        raise ToolError(
            f"{exc}. Use list_collections to see your collections."
        ) from None
    except (PathNotFound, File.DoesNotExist):
        raise ToolError(
            "Nothing there that you can open. Use list_files to see your lists, or search to find notes."
        ) from None
    except listfmt.ItemNotFound as exc:
        raise ToolError(f"No item with id {exc.item_id!r} in that list. Read it with get_list.") from None
    except (listfmt.ListFormatError, sharing.UnknownUser) as exc:
        raise ToolError(str(exc)) from None
    except ValidationError as exc:
        raise ToolError("; ".join(exc.messages)) from None
    except PermissionDenied as exc:
        raise ToolError(str(exc) or "You don't have permission to do that.") from None
    except ToolError:
        raise
    except Exception:
        # A bug, not a mistake the agent can fix. The MCP server turns it into
        # an error result, so nothing else would report it.
        sentry_sdk.capture_exception()
        raise


LOCK_NOT_AVAILABLE = "55P03"


def _limit_lock_waits():
    """Give up on a lock after settings.MCP_LOCK_TIMEOUT_SECONDS, for the rest
    of this transaction, so a client gets "busy, try again" before its own
    timeout instead of no answer at all."""
    if connection.vendor == "postgresql":
        ms = int(settings.MCP_LOCK_TIMEOUT_SECONDS * 1000)
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = {ms}")


def _list_result(user, state) -> dict:
    data = state.as_dict()
    data["path"] = display_path(user, state.file)
    # An item's note as a path this person can pass to read_note, or null
    # if it has none they can open.
    attached = item_notes.notes_for_items(user, state.file, state.doc)
    for item in data["items"]:
        found = attached.get(item["id"])
        item["note"] = display_path(user, found.file) if found else None
    return data


def _edit(user, list_ref: str, ops: list[dict], base_revision: int | None) -> dict:
    file = resolve_file(user, list_ref)
    result = services.edit_list(user, file.id, ops, base_revision=base_revision)
    data = _list_result(user, result)
    data["changed"] = result.changed
    data["results"] = result.results
    return data


# --- finding things ----------------------------------------------------------


@tool(READ_ONLY)
def list_files(user) -> dict:
    """Everything you can open: your own lists, then lists others share with
    you (under Shared/<owner>/), with your role on each (owner, edit, read)."""
    return {"files": [entry.as_dict() for entry in sharing.visible_files(user)]}


@tool(READ_ONLY)
def get_list(user, list: str) -> dict:
    """Read a list: its title, current revision, items (id, text, checked,
    section, note) and its `sections` in order, empty ones too. `note` is the path of the item's note, for read_note, or
    null. `list` is a path such as "Groceries" or
    "Shared/aaron/Household/Groceries", or a list id."""
    file = resolve_file(user, list)
    return _list_result(user, services.get_list(user, file.id))


@tool(READ_ONLY)
def search(
    user,
    query: str = "",
    tags: list[str] | None = None,
    collection: str | None = None,
    path: str | None = None,
    limit: int = 10,
) -> dict:
    """Search your notes and files (images, PDFs), and those shared with
    you. Lists aren't searched: use list_files for those.

    `query` is words, with English stemming; "exact phrase", -excluded, and
    or work. Titles count most, then tags and headings, folders, and the
    body. Meaning counts too: "burned out" finds a note about being
    exhausted at work, so describe what you're after in plain words.
    Quotes or -excluded mean exact words only. Leave it empty to list
    notes, most recently changed first. `tags`
    keeps notes that have every one ("project" also matches
    #project/vjournal). `collection` narrows to a collection (by name, tag,
    or id). `path` keeps notes in that shared folder or below it,
    e.g. "Shared/aaron/Recipes". `limit` is 1 to 50.

    A file is found by its name and its tags: its own (tag_file) and those
    of the notes that embed it, so a photo in a #trip note is a #trip photo.

    Each result has its kind ("note" or "attachment"), path, title, tags,
    and for a note a snippet with matches in <mark></mark> (or, for a match
    by meaning, the passage that matched)."""
    tag_filters = list(tags or ())
    if collection:
        coll = collections.resolve_collection(user, collection).collection
        tag_filters.append(coll.tag_key)
    hits = note_search.search(user, query, tags=tag_filters, path=path, limit=limit)
    return {"results": [hit.as_dict() for hit in hits]}


@tool(EDIT)
def tag_file(user, file: str, add: list[str] | None = None, remove: list[str] | None = None) -> dict:
    """Tag a file (image or PDF) or a list: `add` and `remove` tag names,
    without the #. `file` is its path as you see it (as search or list_files
    shows it) or its id. A note's tags are in its text: change those with
    append_to_note or update_note instead.

    Returns the file's path, its own `tags`, and (for attachments)
    `from_notes`: the tags it also has from the notes that embed it."""
    target = resolve_file(user, file)
    if target.kind not in file_tags.STORED_KINDS:
        raise ValidationError("That's a note. A note's tags are in its text.")
    if not permissions.can_edit(user, target):
        raise PermissionDenied("It's shared with you read-only.")
    if add:
        file_tags.add(target, add)
    if remove:
        file_tags.remove(target, remove)
    stored = file_tags.stored(target)
    if target.kind == File.Kind.ATTACHMENT:
        vault = reading.Vault.for_user(user)
        readable = {k for k, e in vault.entries.items() if e.file.kind == File.Kind.NOTE}
        keys = {notefmt.tag_key(t) for t in stored}
        inherited = file_tags.inherited([target.id], readable).get(target.id, [])
        from_notes = [t for t in inherited if notefmt.tag_key(t) not in keys]
        shown_path = vault.entries[target.id].path
    else:
        from_notes = []
        shown_path = display_path(user, target)
    return {
        "path": shown_path,
        "tags": stored,
        "from_notes": from_notes,
    }


@tool(READ_ONLY)
def read_note(user, note: str) -> dict:
    """Read a note: its full text, title, frontmatter, tags, and outgoing
    links. `note` is a path as you see it ("vJournal spec",
    "Shared/aaron/Recipes/Lasagna"; .md optional), an id, or a name the way a
    [[wikilink]] names it ("vJournal spec", or "[[vJournal spec#Phases]]"),
    resolved as Obsidian would.

    Each link has `target` as written and `path`, the note or attachment it
    points to (null if it points at nothing you can open). Read a linked
    note by passing its path back here."""
    return reading.read_note(user, note)


@tool(READ_ONLY)
def backlinks(user, note: str) -> dict:
    """The notes that link to a note (named as for read_note), each with
    the line around every link to it. Up to 50 notes; `more` is true if
    there are others."""
    return reading.backlinks(user, note)


@tool(READ_ONLY)
def export_notes(user) -> dict:
    """A link to download everything you own in vJournal as a zip of
    Markdown files: notes as they are, lists as Markdown checklists, and
    attachments. Any Markdown editor, Obsidian included, opens it as a
    folder. Sharing, history and deleted files aren't in it. The link works
    without signing in, for an hour: give it to the person, don't post it
    anywhere else."""
    owned = File.objects.filter(owner=user, deleted_at__isnull=True)
    return {
        "url": settings.PUBLIC_URL + reverse("export-link", args=[exporting.link_token(user)]),
        "expires_in_minutes": exporting.LINK_MAX_AGE // 60,
        "files": {kind: owned.filter(kind=kind).count() for kind in File.Kind.values},
    }


# --- notes -------------------------------------------------------------------


def _note(user, ref: str) -> File:
    return reading.Vault.for_user(user).find_note(ref).file


def _note_result(state: editing.NoteState) -> dict:
    return state.as_dict()


@tool(EDIT)
def create_note(
    user,
    path: str,
    text: str = "",
    template: str | None = None,
    collection: str | None = None,
    section: str | None = None,
) -> dict:
    """Create a note. `path` is its name ("Garden plan"; .md is added), or
    a path inside a shared folder ("Shared/aaron/Trips/Packing" puts it in
    a folder aaron shares with you for editing). There are no other
    folders: to group notes, give them a #tag or pass `collection` (a
    collection's name, tag, or id) and optionally `section` (e.g. "spec"
    tags it `#vfitness/spec`). With `template` (a name from list_templates),
    the note starts as that template filled in and `text` is added after it.

    Names are unique per person, ignoring case, and can't contain
    : * ? " < > |. A taken name gets a number ("Garden plan 2"); the
    result's `path` says where the note went."""
    tag_to_add = None
    if collection:
        coll = collections.resolve_collection(user, collection).collection
        if section and section.strip():
            sec = section.strip().lstrip("#/")
            tag_to_add = f"{coll.tag}/{sec}"
        else:
            tag_to_add = coll.tag
    if template:
        state = daily.create_from_template(user, template, path)
        if text.strip():
            state = editing.append_to_note(user, state.file.id, text)
        if tag_to_add:
            updated = file_tags.retag(state.text, add=[tag_to_add])
            if updated != state.text:
                state = editing.update_note(user, state.file.id, updated, base_revision=state.revision)
        return _note_result(state)
    if tag_to_add:
        text = file_tags.retag(text, add=[tag_to_add])
    return _note_result(editing.create_note(user, path, text))


@tool(EDIT)
def append_to_note(user, note: str, text: str, heading: str | None = None) -> dict:
    """Add text to a note (named as for read_note) on new lines, at the end,
    or at the end of the section under `heading` ("Notes" or "## Notes").
    A heading that isn't there is added. Needs no revision."""
    return _note_result(editing.append_to_note(user, _note(user, note).id, text, heading=heading))


@tool(EDIT)
def append_to_daily(user, text: str, heading: str | None = None, date: str | None = None) -> dict:
    """Add text to the daily note, today's unless `date` (YYYY-MM-DD) says
    otherwise, at the end or under `heading`. The note is made from the
    daily template if it doesn't exist yet. The result says whether it was
    `created`."""
    try:
        day = datetime.date.fromisoformat(date) if date else None
    except ValueError:
        raise ValidationError("date must look like 2026-11-07.") from None
    file, created = daily.daily_note(user, day)
    data = _note_result(editing.append_to_note(user, file.id, text, heading=heading))
    return {**data, "created": created}


@tool(EDIT)
def update_note(user, note: str, text: str, base_revision: int) -> dict:
    """Replace a note's whole text. `base_revision` is the revision you read
    (read_note returns it); if the note changed since, nothing is written
    and you get the new revision, so read it again first. To add to a note,
    use append_to_note instead."""
    return _note_result(editing.update_note(user, _note(user, note).id, text, base_revision=base_revision))


@tool(EDIT)
def move_note(user, note: str, new_path: str) -> dict:
    """Rename a note ("Old plan"), or move it into one of your shared
    folders ("Shared/<you>/Trips/Old plan") or out of one (just the name).
    Links that name it without a folder ([[Old plan]]) keep working;
    nothing else is rewritten. Only the owner can. A name the owner
    already uses gets a number; the result's `path` says which."""
    return _note_result(editing.move_note(user, _note(user, note).id, new_path))


@tool(DESTRUCTIVE)
def delete_note(user, note: str) -> dict:
    """Delete a note. Only the owner can. It can be brought back with
    restore_note, with its history."""
    return editing.delete_note(user, _note(user, note).id)


@tool(EDIT)
def restore_note(user, note: str) -> dict:
    """Bring back a note you deleted: its name ("Plan") or its id."""
    ref = (note or "").strip()
    try:
        file_id = uuid.UUID(ref)
    except ValueError:
        wanted = editing.note_name(ref.strip("/").rsplit("/", 1)[-1]).lower()
        deleted = File.objects.filter(owner=user, kind=File.Kind.NOTE, deleted_at__isnull=False)
        matches = sorted((f for f in deleted if f.name.lower() == wanted), key=lambda f: f.deleted_at, reverse=True)
        if not matches:
            raise PathNotFound(note)
        file_id = matches[0].id
    return _note_result(editing.restore_note(user, file_id))


@tool(READ_ONLY)
def list_templates(user) -> dict:
    """The note templates you can pass to create_note: your notes tagged
    #template."""
    return {"templates": daily.templates(user)}


# --- agent memory ------------------------------------------------------------


@tool(EDIT)
def remember(
    user,
    topic: str,
    text: str = "",
    tags: list[str] | None = None,
    heading: str | None = None,
    replace: bool = False,
    base_revision: int | None = None,
) -> dict:
    """Save or update an agent memory as a normal vJournal note tagged
    #agent-memory.

    `topic` is the note's name ("Coffee preferences"), a shared path
    ("Shared/aaron/Household/Wi-Fi"), or an existing note's id. If a matching
    note already exists, `text` is appended to it (at the end or under
    `heading`) — or replaces its text when `replace=true` — and #agent-memory
    (plus any extra `tags`) is added if not already present. Omit `text` to
    tag an existing note as a memory without changing its body. If no note
    matches, a new note is created (`text` is required). Pass `base_revision`
    (from recall or read_note) to guard an update against concurrent edits."""
    return memory.remember(
        user,
        topic,
        text,
        tags=tags,
        heading=heading,
        replace=replace,
        base_revision=base_revision,
    ).as_dict()


@tool(READ_ONLY)
def recall(
    user,
    query: str = "",
    tags: list[str] | None = None,
    limit: int = memory.DEFAULT_RECALL_LIMIT,
) -> dict:
    """Recall agent memories: searches notes tagged #agent-memory (including
    nested tags like #agent-memory/preferences) by words and meaning, and
    returns each match with its full text so you don't need follow-up
    read_note calls.

    Leave `query` empty to list the most recently updated memories. Pass
    extra `tags` to narrow further (e.g. ["preferences"] or
    ["agent-memory/work"]). `limit` is 1 to 20 (default 5)."""
    hits = memory.recall(user, query, tags=tags, limit=limit)
    return {"memories": [hit.as_dict() for hit in hits]}


@tool(DESTRUCTIVE)
def forget(user, note: str, delete: bool = False) -> dict:
    """Forget an agent memory (named as for read_note: path, name, wikilink,
    or id).

    By default, removes #agent-memory (and any nested #agent-memory/... tags)
    from the note while keeping the note itself and its other tags. Pass
    `delete=true` to soft-delete the note instead (owner only; reversible
    with restore_note)."""
    return memory.forget(user, note, delete=delete)


# --- lists -------------------------------------------------------------------


@tool(EDIT)
def create_list(
    user,
    title: str,
    folder: str | None = None,
    items: list[str] | None = None,
    collection: str | None = None,
) -> dict:
    """Create a list, optionally inside a shared folder (a path such as
    "Shared/aaron/Household"), in a `collection` (by name, tag, or id), and
    with initial items. A title the owner already uses for a list gets a
    number ("Groceries 2")."""
    coll_tag = None
    if collection:
        coll_tag = collections.resolve_collection(user, collection).collection.tag
    parent = resolve_folder(user, folder)
    state = services.create_list(user, title, folder=parent)
    if coll_tag:
        file_tags.add(state.file, [coll_tag])
    if items:
        return _edit(user, str(state.file.id), [{"op": "add", "text": text} for text in items], None)
    return _list_result(user, state)


@tool(EDIT)
def add_items(user, list: str, items: list[str], section: str | None = None, base_revision: int | None = None) -> dict:
    """Add items to the end of a list, or of one section of it (the section is
    created if it doesn't exist). Returns the new items' ids in `results`."""
    if not items:
        raise ToolError("send at least one item")
    return _edit(user, list, [{"op": "add", "text": text, "section": section} for text in items], base_revision)


@tool(EDIT)
def check_item(user, list: str, item_id: str, base_revision: int | None = None) -> dict:
    """Check an item off. Checking one that's already checked changes nothing."""
    return _edit(user, list, [{"op": "check", "id": item_id}], base_revision)


@tool(EDIT)
def uncheck_item(user, list: str, item_id: str, base_revision: int | None = None) -> dict:
    """Uncheck an item."""
    return _edit(user, list, [{"op": "uncheck", "id": item_id}], base_revision)


@tool(EDIT)
def update_item(
    user,
    list: str,
    item_id: str,
    text: str | None = None,
    section: str | None = None,
    move: bool = False,
    position: int | None = None,
    base_revision: int | None = None,
) -> dict:
    """Rename an item (text) and/or move it. To move, set move=true and give
    the section to move it to (omit for no section) and optionally its 0-based
    position within that section (omit for the end)."""
    ops = []
    if text is not None:
        ops.append({"op": "rename", "id": item_id, "text": text})
    if move:
        ops.append({"op": "move", "id": item_id, "section": section, "position": position})
    if not ops:
        raise ToolError("give new text, or move=true with a section, or both")
    return _edit(user, list, ops, base_revision)


@tool(EDIT)
def add_sections(user, list: str, sections: list[str], base_revision: int | None = None) -> dict:
    """Add empty sections to the end of a list, to fill later (add_items makes
    the section it's given by itself). One that's there already is left alone."""
    return _edit(user, list, [{"op": "add_section", "section": name} for name in sections], base_revision)


@tool(EDIT)
def update_section(
    user,
    list: str,
    section: str,
    name: str | None = None,
    position: int | None = None,
    remove: bool = False,
    base_revision: int | None = None,
) -> dict:
    """Change one of a list's sections, its items along with it: rename it
    (`name`) and/or move it to a 0-based `position` among the sections. Or
    `remove` it: its items stay on the list, in no section."""
    if remove:
        if name is not None or position is not None:
            raise ToolError("remove a section, or rename or move it, not both")
        return _edit(user, list, [{"op": "remove_section", "section": section}], base_revision)
    ops = []
    if position is not None:
        ops.append({"op": "move_section", "section": section, "position": position})
    if name is not None:
        ops.append({"op": "rename_section", "section": section, "name": name})
    if not ops:
        raise ToolError("give a new name, a position, or remove=true")
    return _edit(user, list, ops, base_revision)


@tool(EDIT)
def note_for_item(user, list: str, item_id: str) -> dict:
    """The note attached to a list item, made (empty) if it has none. Use it
    for details that don't fit in an item: a recipe, a link, a gift idea's
    sizes. Returns the note's `path` and whether it was `created`; write to
    it with append_to_note or update_note. A new note names the list in
    its frontmatter (list: "[[Groceries]]"), which shares it with whoever
    the list is shared with: keep that line when you rewrite the note."""
    file = resolve_file(user, list)
    before = item_notes.notes_for_items(user, file, services.get_list(user, file.id).doc).get(item_id)
    note = item_notes.note_for_item(user, file.id, item_id)
    return {"id": str(note.id), "path": display_path(user, note), "created": before is None}


@tool(DESTRUCTIVE)
def delete_list(user, list: str) -> dict:
    """Delete a list you own. It disappears for you and for anyone you shared
    it with, and links to it act as not-found. The file, its shares, and its
    revisions stay so you can restore it. Only the owner can delete."""
    file = resolve_file(user, list)
    path = display_path(user, file)
    result = services.delete_list(user, file.id)
    result["path"] = path
    return result


@tool(EDIT)
def restore_list(user, list: str) -> dict:
    """Restore a list you deleted, by the path it had or by its id. Shares and
    the full revision history come back with it. Only the owner can restore."""
    file = resolve_deleted_file(user, list)
    return _list_result(user, services.restore_list(user, file.id))


@tool(DESTRUCTIVE)
def remove_item(user, list: str, item_id: str, base_revision: int | None = None) -> dict:
    """Remove an item from a list. (Earlier revisions keep it.)"""
    return _edit(user, list, [{"op": "remove", "id": item_id}], base_revision)


@tool(DESTRUCTIVE)
def clear_checked(user, list: str, base_revision: int | None = None) -> dict:
    """Remove every checked item, e.g. after a shopping trip."""
    return _edit(user, list, [{"op": "clear_checked"}], base_revision)


# --- sharing -----------------------------------------------------------------


@tool(EDIT)
def share(user, path: str, username: str, role: str = "edit") -> dict:
    """Share a list, or a folder and everything in it, with someone by their
    vJournal username. role is "read" or "edit". Only the owner can share.
    Sharing again changes their role. To share notes as a group, use
    create_shared_folder."""
    target = resolve(user, path)
    result = sharing.share(user, target, username, role)
    return {"path": display_path(user, target), "username": result.user.username, "role": result.role}


@tool(DESTRUCTIVE)
def unshare(user, path: str, username: str) -> dict:
    """Take someone's access to a list or folder away. Nothing is deleted.
    When nobody is left sharing a folder, its files move out to your
    notes and lists, tagged with the folder's name (#household), and the
    folder goes away."""
    target = resolve(user, path)
    shown = display_path(user, target)  # before an emptied folder goes away
    removed = sharing.unshare(user, target, username)
    return {"path": shown, "username": username, "removed": removed}


@tool(READ_ONLY)
def list_shared(user, path: str | None = None) -> dict:
    """With a path: who has access to that list or folder of yours. Without
    one: everything other people share with you."""
    if path:
        target = resolve(user, path)
        return {
            "path": display_path(user, target),
            "shares": [{"username": s.user.username, "role": s.role} for s in sharing.shares_of(user, target)],
        }
    return {"files": [entry.as_dict() for entry in sharing.visible_files(user) if entry.role != "owner"]}


@tool(EDIT)
def create_shared_folder(
    user, name: str, usernames: list[str] | None = None, role: str = "edit", parent: str | None = None
) -> dict:
    """Create a folder and share it with people in one step. Everything put in
    it later is shared with them too. Folders are only for sharing, so give
    at least one username, unless `parent` is a shared folder (the new
    folder is then shared the way its parent is)."""
    folder = sharing.create_folder(
        user, name, parent=resolve_folder(user, parent), usernames=usernames or [], role=role
    )
    return {
        "path": display_path(user, folder),
        "shares": [{"username": s.user.username, "role": s.role} for s in sharing.shares_of(user, folder)]
        if folder.owner_id == user.pk
        else [],
    }


# --- collections -------------------------------------------------------------


@tool(READ_ONLY)
def list_collections(user, include_archived: bool = False) -> dict:
    """List your collections and collections shared with you, with item counts.
    A collection is a tag promoted into a home page for notes, lists and files."""
    entries = collections.visible_collections(user, include_archived=include_archived)
    counts = collections.collection_counts(user, entries)
    return {
        "collections": [
            {**collections.serialize_collection(e), "item_count": counts.get(e.collection.pk, 0)}
            for e in entries
        ]
    }


@tool(READ_ONLY)
def get_collection(user, collection: str) -> dict:
    """Read a collection (by name, tag, or id): its metadata, overview note,
    sections (from nested `#<tag>/<section>` tags), unsectioned notes, files,
    lists, and overlapping collections."""
    entry = collections.resolve_collection(user, collection)
    contents = collections.collection_contents(user, entry)
    data = collections.serialize_collection(entry)
    data["overview"] = (
        {
            "id": str(contents.overview.file.id),
            "path": contents.overview.path,
            "title": contents.overview.title,
            "excerpt": contents.overview.excerpt,
        }
        if contents.overview
        else None
    )
    data["sections"] = [
        {
            "key": sec.key,
            "label": sec.label,
            "notes": [
                {
                    "id": str(n.file.id),
                    "path": n.path,
                    "title": n.title,
                    "display_title": n.display_title,
                    "tags": n.tags,
                    "updated_at": n.updated_at.isoformat(),
                }
                for n in sec.items
            ],
        }
        for sec in contents.sections
    ]
    data["unsectioned"] = [
        {
            "id": str(n.file.id),
            "path": n.path,
            "title": n.title,
            "display_title": n.display_title,
            "tags": n.tags,
            "updated_at": n.updated_at.isoformat(),
        }
        for n in contents.unsectioned
    ]
    data["files"] = [
        {
            "id": str(f.file.id),
            "path": display_path(user, f.file),
            "name": f.name,
            "tags": f.tags,
            "source_note_title": f.source_note_title or None,
        }
        for f in contents.files
    ]
    data["lists"] = [
        {
            "id": str(lst.file.id),
            "path": display_path(user, lst.file),
            "title": lst.title,
            "done": lst.done,
            "total": lst.total,
            "tags": lst.tags,
        }
        for lst in contents.lists
    ]
    data["overlaps"] = [
        {
            "id": str(ov.entry.collection.id),
            "name": ov.entry.collection.name,
            "tag": ov.entry.collection.tag,
            "both_count": ov.both_count,
            "this_only_count": ov.this_only_count,
            "other_only_count": ov.other_only_count,
        }
        for ov in contents.overlaps
    ]
    return data


@tool(READ_ONLY)
def list_unfiled(user) -> dict:
    """The Inbox: your notes and lists that aren't in any of your
    collections yet, newest change first. Daily notes, Dreams notes,
    templates, agent memories (#agent-memory) and notes on list items never
    show here, and neither do files (images, PDFs). File them with
    add_to_collection."""
    items = collections.unfiled(user)
    return {
        "items": [
            {
                "id": str(item.file.id),
                "path": display_path(user, item.file),
                "kind": item.file.kind,
                "title": item.title,
                "tags": item.tags,
                "updated_at": item.updated_at.isoformat(),
            }
            for item in items
        ]
    }


def _filing_targets(user, files: list[str]) -> list[File]:
    if not files:
        raise ValidationError("Name at least one note, list or file in `files`.")
    out = []
    for ref in files:
        try:
            out.append(resolve_file(user, ref))
        except PathNotFound:
            out.append(_note(user, ref))
    return out


def _filing_result(user, coll: Collection, results) -> dict:
    return {
        "collection": coll.name,
        "files": [
            {
                "id": str(r.file.id),
                "path": display_path(user, r.file),
                "changed": r.changed,
                **({"note": r.note} if r.note else {}),
            }
            for r in results
        ],
    }


@tool(EDIT)
def add_to_collection(
    user, files: list[str], collection: str, section: str | None = None, confirm_share: bool = False
) -> dict:
    """File notes, lists and files in a collection you own (by name, tag, or
    id), or in one of its sections (`section`, e.g. "spec" for
    #vfitness/spec). `files` are one or more paths or ids, or note names as
    a [[wikilink]] names them. A note gets the collection's tag in its
    frontmatter `tags:` (one new revision); a list or file gets a stored tag.
    Something already in the collection is left as it is, unless you ask
    for a section.

    If the collection is shared, filing shares the files with its people:
    nothing changes until you call again with `confirm_share=True`, and only
    do that when the person you're working for has agreed."""
    coll = collections.resolve_collection(user, collection).collection
    targets = _filing_targets(user, files)
    try:
        results = collections.add_to_collection(user, coll, targets, section=section, confirm_share=confirm_share)
    except collections.ShareConfirmationNeeded as exc:
        names = ", ".join(c["name"] for c in exc.collections)
        who = sorted({s["display_name"] for c in exc.collections for s in c["shares"]})
        raise ToolError(
            f"{names} {'is' if len(exc.collections) == 1 else 'are'} shared with {', '.join(who)}, so filing "
            "these shares them too. Nothing was changed. Ask first, then call again with confirm_share=True."
        ) from None
    return _filing_result(user, coll, results)


@tool(EDIT)
def remove_from_collection(user, files: list[str], collection: str) -> dict:
    """Take notes, lists and files out of a collection you own: removes its
    tag and every section tag (#<tag>/...) from them. Nothing is deleted.
    A file that's in only because a note in the collection embeds it can't
    be taken out on its own; take it out of that note instead."""
    coll = collections.resolve_collection(user, collection).collection
    results = collections.remove_from_collection(user, coll, _filing_targets(user, files))
    return _filing_result(user, coll, results)


@tool(EDIT)
def drop_collection_prefix(user, collection: str, apply: bool = False, prefix: str | None = None) -> dict:
    """Rename a collection's notes so their names lose a prefix ("vFitness -
    spec-ops" becomes "spec-ops"): by default the collection's hide_prefix.
    Without `apply` it only previews: each note's new name, how many notes
    and lists link to it, and why any are skipped (a name you already use).
    With `apply=True` it renames them and rewrites every [[link]] to them
    in your notes and list items; if a link can't be kept, nothing changes.
    Only the collection's owner can apply it, not an agent working for them:
    show the person the preview and let them apply it."""
    from apps.files import renaming

    coll = collections.resolve_collection(user, collection).collection
    if apply:
        renames = renaming.apply(user, coll, prefix)
    else:
        renames = renaming.plan(user, coll, prefix)
    coll.refresh_from_db()
    return {
        "collection": coll.name,
        "applied": apply,
        "renames": [r.as_dict() for r in renames],
        "hide_prefix": coll.hide_prefix,
    }


@tool(EDIT)
def create_collection(
    user,
    tag: str,
    name: str = "",
    colour: str = "teal",
    description: str = "",
    overview_note: str | None = None,
    hide_prefix: str = "",
) -> dict:
    """Promote a tag into a collection (home page). `tag` is without the #.
    `colour` is teal, copper, plum, moss, or slate. `overview_note` is a note
    path/name/id to pin at the top. `hide_prefix` hides a title prefix like
    "vFitness - " inside the collection without renaming files."""
    ov = _note(user, overview_note) if overview_note else None
    coll = collections.create_collection(
        user,
        tag=tag,
        name=name,
        colour=colour,
        description=description,
        overview_note=ov,
        hide_prefix=hide_prefix,
    )
    entry = collections.resolve_collection(user, str(coll.pk))
    return collections.serialize_collection(entry)


@tool(EDIT)
def update_collection(
    user,
    collection: str,
    name: str | None = None,
    colour: str | None = None,
    description: str | None = None,
    overview_note: str | None = None,
    hide_prefix: str | None = None,
    is_archived: bool | None = None,
) -> dict:
    """Update a collection you own (by name, tag, or id). Pass `overview_note=""`
    to clear the overview note."""
    entry = collections.resolve_collection(user, collection)
    kwargs = {}
    if name is not None:
        kwargs["name"] = name
    if colour is not None:
        kwargs["colour"] = colour
    if description is not None:
        kwargs["description"] = description
    if overview_note is not None:
        kwargs["overview_note"] = _note(user, overview_note) if overview_note.strip() else None
    if hide_prefix is not None:
        kwargs["hide_prefix"] = hide_prefix
    if is_archived is not None:
        kwargs["is_archived"] = is_archived
    collections.update_collection(user, entry.collection, **kwargs)
    return collections.serialize_collection(collections.resolve_collection(user, str(entry.collection.pk)))


@tool(DESTRUCTIVE)
def delete_collection(user, collection: str) -> dict:
    """Delete a collection you own (removes its page and collection shares;
    never deletes any notes, lists, files, or tags)."""
    entry = collections.resolve_collection(user, collection)
    cid, name = str(entry.collection.pk), entry.collection.name
    collections.delete_collection(user, entry.collection)
    return {"id": cid, "name": name, "deleted": True}


@tool(EDIT)
def share_collection(user, collection: str, username: str, role: str = "edit") -> dict:
    """Share a collection you own with someone by their vJournal username
    (`role` is "edit" or "read"). Every note, list and file in the collection
    becomes visible to them."""
    entry = collections.resolve_collection(user, collection)
    sharing.share(user, entry.collection, username, role)
    return collections.serialize_collection(collections.resolve_collection(user, str(entry.collection.pk)))


@tool(DESTRUCTIVE)
def unshare_collection(user, collection: str, username: str) -> dict:
    """Remove someone's access to a collection you own. Nothing is deleted."""
    entry = collections.resolve_collection(user, collection)
    removed = sharing.unshare(user, entry.collection, username)
    data = collections.serialize_collection(collections.resolve_collection(user, str(entry.collection.pk)))
    data["removed"] = removed
    return data
