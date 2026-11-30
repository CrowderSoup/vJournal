"""The web UI: phone-first, server-rendered.

Every control is a plain form, so it all works without JavaScript.
static/web/app.js upgrades the list page: taps post in the background and
swap in the re-rendered items instead of reloading the page.

Everything goes through apps.files.services and sharing, like the MCP tools.
"""

from __future__ import annotations

import difflib
import json
import re
import urllib.parse
import uuid
from datetime import timedelta
from html import unescape

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, strip_tags
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.files import attaching, daily, editing, exporting, importing, uploads, item_notes, listfmt, notefmt, permissions, pins, reading, services, sharing
from apps.files import search as note_search
from apps.files import tags as file_tags
from apps.files.models import File, Folder, Link, NoteMeta, Share, Tag
from apps.files.notes import content_type_for, note_title
from apps.files.paths import PathNotFound, display_path, folder_tag, in_share, resolve_folder, shared_folder_paths
from apps.files.storage import get_store, revision_key

from . import markdown, pwa
from .context_processors import Shell
from .titles import DATED as _DATED
from .titles import display_title, is_hidden

FETCH_HEADER = "fetch"  # X-Requested-With from static/web/app.js


@login_required
def home(request):
    shell = Shell(request)
    tiles = _pin_tiles(request.user, notes=shell.has_notes)
    if shell.has_notes:
        # Today's note pinned is already a tile: one way to it, not two.
        today_pinned = any(tile["key"] == pins.TODAY for tile in tiles)
        shortcuts = [
            *([] if today_pinned else [{"label": "Today's note", "icon": "calendar", "url": reverse("today")}]),
            {"label": "Notes", "icon": "note", "url": reverse("notes")},
            {"label": "Lists", "icon": "list", "url": reverse("lists")},
            {"label": "Shared", "icon": "people", "url": reverse("shared")},
            {"label": "Tags", "icon": "hash", "url": reverse("tags")},
        ]
    else:
        # Recently deleted is in the account menu now.
        shortcuts = [
            {"label": "Lists", "icon": "list", "url": reverse("lists")},
            {"label": "New list", "icon": "plus", "url": reverse("new") + "#list"},
            {"label": "Shared", "icon": "people", "url": reverse("shared")},
        ]
    return render(request, "web/home.html", {"shell": shell, "shortcuts": shortcuts, "pins": tiles})


def _pin_tiles(user, *, notes: bool = True) -> list[dict]:
    """The home screen's tiles. Today's note is left off for someone who
    keeps only lists (`notes` False), as the rest of the notes are."""
    tiles = []
    for pin in pins.resolve(user):
        if pin.kind == pins.TODAY:
            if notes:
                tiles.append({"key": pin.key, "title": pin.title, "icon": "calendar", "url": reverse("today")})
        elif pin.kind == File.Kind.LIST:
            tiles.append({"key": pin.key, "title": pin.title, "icon": "list", "url": reverse("list", args=[pin.file.id])})
        else:
            title = display_title(pin.file.name, pin.title)
            tiles.append({"key": pin.key, "title": title, "icon": "note", "url": reverse("note", args=[pin.file.id])})
    return tiles


@login_required
def pins_page(request):
    """What's pinned to the home screen, to reorder or unpin, and the
    switch for today's note. Notes and lists are pinned from their own
    pages."""
    if request.method == "POST":
        current = pins.keys(request.user)
        key, op = request.POST.get("key", ""), request.POST.get("op", "")
        if op == "today":
            if pins.TODAY in current:
                pins.unpin(request.user, pins.TODAY)
            else:
                pins.set_pins(request.user, [pins.TODAY, *current])
        elif op == "remove":
            pins.unpin(request.user, key)
        elif op in ("up", "down") and key in current:
            at = current.index(key)
            to = at - 1 if op == "up" else at + 1
            if 0 <= to < len(current):
                current[at], current[to] = current[to], current[at]
                pins.set_pins(request.user, current)
        return redirect("pins")
    tiles = _pin_tiles(request.user)
    return render(
        request,
        "web/settings/general.html",
        {
            "settings_tab": "general",
            "tiles": tiles,
            "today_pinned": any(t["key"] == pins.TODAY for t in tiles),
        },
    )


@login_required
@require_POST
def toggle_pin(request, file_id):
    """Pin a note or list to the home screen, or unpin it."""
    file = File.objects.filter(pk=file_id, kind__in=pins.PINNABLE).first()
    if file is None or not permissions.can_read(request.user, file):
        raise Http404
    if pins.is_pinned(request.user, file.id):
        pins.unpin(request.user, file.id)
        messages.success(request, "Unpinned from home.")
    else:
        pins.pin(request.user, file.id)
        messages.success(request, "Pinned to home.")
    return redirect("list" if file.kind == File.Kind.LIST else "note", file_id=file.id)


@login_required
def lists_index(request):
    """The Lists tab: your lists, then the lists other people share with
    you (on their own or in a folder), each most recently edited first, so a
    shared shopping list is one tap from the bar, not three under Shared."""
    visible = [e for e in sharing.visible_files(request.user) if not is_hidden(e.path)]
    own = [e for e in visible if e.role == permissions.OWNER]
    shared = [e for e in visible if e.role != permissions.OWNER]
    own.sort(key=lambda e: e.file.updated_at, reverse=True)
    shared.sort(key=lambda e: e.file.updated_at, reverse=True)
    return render(request, "web/lists.html", {"own": own, "shared": shared})


@login_required
def new(request):
    """New note, list, or folder. The picker offers top-level folders (yours,
    then ones shared with you to edit); "New here" on a folder page passes
    ?folder= to preselect a deeper one."""
    addable = sharing.addable_folders(request.user)
    chosen = request.GET.get("folder", "")
    top = [(f, path) for f, path in addable if path.count("/") == 2]
    picked = next(((f, path) for f, path in addable if str(f.pk) == chosen), None)
    if picked and picked not in top:
        top.insert(0, picked)
    templates = daily.templates(request.user)
    return render(request, "web/new.html", {"folders": top, "chosen": chosen, "templates": templates})


@login_required
@require_POST
def create_list(request):
    folder = _folder_or_none(request.POST.get("folder"))
    try:
        state = services.create_list(request.user, request.POST.get("title", ""), folder=folder)
    except (listfmt.ListFormatError, ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
        return redirect(_new_url(folder))
    except IntegrityError:
        messages.error(request, "There's already a list with that name there.")
        return redirect(_new_url(folder))
    return redirect("list", file_id=state.file.id)


@login_required
@require_POST
def create_folder(request):
    parent = _folder_or_none(request.POST.get("parent"))
    try:
        created = sharing.create_folder(
            request.user,
            request.POST.get("name", "").strip(),
            parent=parent,
            usernames=re.split(r"[\s,]+", request.POST.get("share_with", "")),
        )
    except sharing.UnknownUser as exc:
        messages.error(request, f"There's nobody called {exc.username!r} on vJournal.")
        return redirect(_new_url(parent))
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
        return redirect(_new_url(parent))
    except IntegrityError:
        messages.error(request, "There's already a folder with that name there.")
        return redirect(_new_url(parent))
    messages.success(request, "Folder created. Everything in it is shared.")
    return redirect(_folder_url(request.user, created))


@login_required
def list_detail(request, file_id):
    state = _get_list(request, file_id)
    return render(request, "web/list.html", _list_context(request, state))


@login_required
@require_POST
def list_op(request, file_id):
    """One edit from a form: toggle, add, rename, move, remove, clear_checked,
    set_title. Background requests get the re-rendered items back; plain
    form posts are redirected to the list."""
    if request.content_type == "application/json":
        return _list_ops_json(request, file_id)
    if request.POST.get("op") == "note":
        return _item_note(request, file_id)
    ops = _ops_from_form(request.POST)
    background = request.headers.get("X-Requested-With") == FETCH_HEADER
    try:
        state = services.edit_list(request.user, file_id, ops)
    except File.DoesNotExist:
        raise Http404 from None
    except (listfmt.ListFormatError, listfmt.ItemNotFound, PermissionDenied) as exc:
        if background:
            return JsonResponse({"error": _message(exc)}, status=400)
        messages.error(request, _message(exc))
        return redirect("list", file_id=file_id)
    if background:
        return JsonResponse(_list_json(request, state))
    return redirect("list", file_id=file_id)


def _list_ops_json(request, file_id):
    """Edits from the list view (static/web/list.js, @vjournal/list): a JSON
    body of {"ops": [...]}, as listfmt.apply_op takes them. The answer is the
    list as it is now."""
    try:
        ops = json.loads(request.body).get("ops")
    except (ValueError, AttributeError):
        ops = None
    if not isinstance(ops, list) or not ops or len(ops) > 200:
        return JsonResponse({"error": "That didn't work. Try again."}, status=400)
    try:
        state = services.edit_list(request.user, file_id, ops)
    except File.DoesNotExist:
        raise Http404 from None
    except (listfmt.ListFormatError, listfmt.ItemNotFound, PermissionDenied) as exc:
        return JsonResponse({"error": _message(exc)}, status=400)
    return JsonResponse(_list_json(request, state))


def _item_note(request, file_id):
    """Open the item's note, making it first if there isn't one. A new note
    opens in the editor."""
    try:
        note = item_notes.note_for_item(request.user, file_id, request.POST.get("id", ""))
    except File.DoesNotExist:
        raise Http404 from None
    except (listfmt.ListFormatError, listfmt.ItemNotFound, PermissionDenied, ValidationError) as exc:
        messages.error(request, _message(exc))
        return redirect("list", file_id=file_id)
    url = reverse("note", args=[note.id])
    text = get_store().get(note.storage_key).decode("utf-8", errors="replace")
    empty = not text[notefmt.split_frontmatter(text)[1] :].strip()  # just its `list:` line
    return redirect(f"{url}?edit=1" if note.revision == 1 and empty else url)


@login_required
@require_POST
def delete_list(request, file_id):
    """Two posts: the first asks, the second (confirm=yes) deletes."""
    state = _get_list(request, file_id)
    if state.file.owner_id != request.user.pk:
        messages.error(request, "only the owner can delete a list")
        return redirect("list", file_id=file_id)
    if request.POST.get("confirm") != "yes":
        return render(request, "web/delete.html", _list_context(request, state))
    try:
        services.delete_list(request.user, file_id)
    except File.DoesNotExist:
        raise Http404 from None
    except PermissionDenied as exc:
        messages.error(request, _message(exc))
        return redirect("list", file_id=file_id)
    messages.success(request, "List deleted.")
    return redirect("lists")


@login_required
def recently_deleted(request):
    """Lists and notes the owner deleted, newest first.
    Restoring one brings it back for them."""
    notes = (
        File.objects.filter(owner=request.user, kind=File.Kind.NOTE, deleted_at__isnull=False)
        .select_related("folder")
        .order_by("-deleted_at")[:50]
    )
    return render(
        request,
        "web/deleted.html",
        {"settings_tab": "deleted", "deleted": services.deleted_lists(request.user), "deleted_notes": list(notes)},
    )


@login_required
def export_page(request):
    """Where you take everything with you: your notes, lists and
    attachments as a zip of Markdown files (apps.files.exporting)."""
    owned = File.objects.filter(owner=request.user, deleted_at__isnull=True)
    counts = {kind: owned.filter(kind=kind).count() for kind in File.Kind.values}
    return render(request, "web/export.html", {"settings_tab": "data", "counts": counts})


@login_required
def export_download(request):
    return _export_response(request.user)


def export_link(request, token):
    """A download link from the MCP export_notes tool: no session, the
    signed token names whose export it is, and it expires
    (exporting.LINK_MAX_AGE)."""
    owner = exporting.owner_for_token(token)
    if owner is None:
        raise Http404
    return _export_response(owner)


def _export_response(owner):
    response = FileResponse(
        exporting.build(owner),
        as_attachment=True,
        filename=exporting.filename(owner, timezone.localdate()),
        content_type="application/zip",
    )
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
def import_page(request):
    """Bring notes in from a zip: a vJournal export, or an Obsidian vault
    zipped up. Uploading shows what would happen (a dry run); nothing is
    written until you confirm."""
    if request.method != "POST":
        return render(request, "web/import.html", {"settings_tab": "data"})
    upload = request.FILES.get("zip")
    if upload is None:
        return render(request, "web/import.html", {"settings_tab": "data", "error": "Choose a zip file to import."}, status=400)
    if upload.size > uploads.MAX_UPLOAD_BYTES:
        error = f"That file is bigger than {uploads.MAX_UPLOAD_BYTES // 1024 // 1024} MB."
        return render(request, "web/import.html", {"settings_tab": "data", "error": error}, status=400)
    token = uploads.keep(request.user, upload)
    try:
        report = importing.import_zip(uploads.path_for(request.user, token), request.user, dry_run=True)
    except importing.CantImport as exc:
        uploads.discard(request.user, token)
        return render(request, "web/import.html", {"settings_tab": "data", "error": str(exc)}, status=400)
    return render(
        request,
        "web/import.html",
        {"settings_tab": "data", "preview": _import_report(report), "token": token, "upload_name": upload.name},
    )


@login_required
@require_POST
def import_confirm(request):
    token = request.POST.get("token", "")
    path = uploads.path_for(request.user, token)
    if path is None:
        messages.error(request, "That upload has expired. Upload the zip again.")
        return redirect("import")
    try:
        report = importing.import_zip(path, request.user)
    except importing.CantImport as exc:
        messages.error(request, str(exc))
        return redirect("import")
    finally:
        uploads.discard(request.user, token)
    done = _import_report(report)
    messages.success(
        request,
        f"Imported {done['created']} file{'s' if done['created'] != 1 else ''}."
        + (f" {done['unchanged']} were already here." if done["unchanged"] else ""),
    )
    return redirect("notes")


def _import_report(report: importing.Report) -> dict:
    return {
        "created": len(report.created),
        "unchanged": report.unchanged,
        "renamed": report.renamed,
        "skipped": report.skipped,
    }


@login_required
@require_POST
def restore_list(request, file_id):
    try:
        state = services.restore_list(request.user, file_id)
    except (File.DoesNotExist, PermissionDenied):
        raise Http404 from None
    except ValidationError as exc:
        messages.error(request, _message(exc))
        return redirect("deleted")
    messages.success(request, "List restored.")
    return redirect("list", file_id=state.file.id)


@login_required
def list_items(request, file_id):
    """The list as it is now, for refreshing after someone else's edit."""
    return JsonResponse(_list_json(request, _get_list(request, file_id)))


@login_required
def share_page(request, kind, target_id):
    target = _share_target(request, kind, target_id)
    if request.method == "POST":
        username = request.POST.get("username", "")
        try:
            if request.POST.get("action") == "remove":
                tag = folder_tag(target.path.split("/")) if kind == "folder" else None
                sharing.unshare(request.user, target, username)
                if kind == "folder" and not Folder.objects.filter(pk=target.pk).exists():
                    # That was the last share: the folder was emptied (apps.files.flatten).
                    messages.success(
                        request,
                        f"Nobody shares {target.name} now, so it's gone. "
                        f"Its notes and lists are back with yours{f', tagged #{tag}' if tag else ''}.",
                    )
                    return redirect("shared")
                messages.success(request, f"{username} no longer has access.")
            else:
                share = sharing.share(request.user, target, username, request.POST.get("role", "edit"))
                messages.success(request, f"Shared with {share.user.username} ({share.role}).")
        except (sharing.UnknownUser, ValidationError, PermissionDenied) as exc:
            messages.error(request, _message(exc))
        return redirect(request.path)
    return render(
        request,
        "web/share.html",
        {
            "target": target,
            "kind": kind,
            "path": display_path(request.user, target),
            "shares": sharing.shares_of(request.user, target),
            "back": reverse("list", args=[target.id]) if kind == "list" else _folder_url(request.user, target),
        },
    )


# --- search, notes (read-only) ---------------------------------------------------


SEARCH_LIMIT = 50
# The type, date and sort filters, as (value, label). The first is the default.
SEARCH_TYPES = [("", "All"), ("notes", "Notes"), ("lists", "Lists"), ("files", "Files")]
SEARCH_CHANGED = [("", "Any time"), ("week", "This week"), ("month", "This month")]
SEARCH_SORTS = [("", "Best match"), ("recent", "Recent")]
_CHANGED_DAYS = {"week": 7, "month": 31}


@login_required
def search(request):
    """One search over lists and notes: words, a #tag, a folder, a type and
    how recently it changed. Typing in the box or picking a filter fetches
    just the results (static/web/app.js), so they update as you go; without
    JavaScript it's a plain form. An empty search lists everything, most
    recently changed first: the sidebar's Show more lands here."""
    get = request.GET
    params = {
        "query": get.get("q", "").strip(),
        "tag": get.get("tag", "").strip().lstrip("#"),
        "folder": get.get("path", "").strip().strip("/"),
        "kind": _choice(get.get("type"), SEARCH_TYPES),
        "changed": _choice(get.get("changed"), SEARCH_CHANGED),
        "sort": _choice(get.get("sort"), SEARCH_SORTS),
    }
    context = {**params, **_search_results(request.user, **params)}
    if request.headers.get("X-Requested-With") == FETCH_HEADER:
        html = render_to_string("web/_search_results.html", context, request=request)
        return JsonResponse({"html": html, "count": context["count"]})
    context.update(
        types=SEARCH_TYPES,
        changes=SEARCH_CHANGED,
        sorts=SEARCH_SORTS,
        all_tags=_tag_counts(request.user),
    )
    if params["tag"] and notefmt.tag_key(params["tag"]) not in {t["key"] for t in context["all_tags"]}:
        context["all_tags"].insert(0, {"key": notefmt.tag_key(params["tag"]), "name": params["tag"], "count": 0})
    return render(request, "web/search.html", context)


def _choice(value, choices) -> str:
    return value if value in {v for v, _ in choices} else ""


def _search_results(user, *, query: str, tag: str, folder: str, kind: str, changed: str, sort: str) -> dict:
    since = timezone.now() - timedelta(days=_CHANGED_DAYS[changed]) if changed else None
    recent = sort == "recent" or not query
    rows = []
    if kind != "lists":
        hits = note_search.search(
            user,
            query,
            tags=[tag] if tag else (),
            path=folder or None,
            since=since,
            order="recent" if recent else "relevance",
            limit=SEARCH_LIMIT,
            files=kind in ("", "files"),
        )
        for hit in hits:
            if is_hidden(hit.entry.path):
                continue
            is_file = hit.entry.file.kind == File.Kind.ATTACHMENT
            if kind == "files" and not is_file:
                continue
            rows.append(
                {
                    "kind": "attachment" if is_file else "note",
                    "icon": ("image" if markdown.is_image(hit.entry.file) else "file") if is_file else "note",
                    "url": reverse("file" if is_file else "note", args=[hit.entry.file.id]),
                    "title": hit.title if is_file else display_title(hit.entry.path, hit.title),
                    "owner": _owner_of(hit.entry),
                    "updated_at": hit.entry.file.updated_at,
                    "snippet": _snippet_html(hit.snippet),
                    "tags": hit.tags[:3],
                }
            )
    lists = []
    if kind not in ("notes", "files") and not tag:  # lists have no tags
        words = query.casefold().split()
        prefix = folder.casefold()
        for entry in sharing.visible_files(user):
            name = entry.file.name.removesuffix(".list")
            if is_hidden(entry.path) or not all(w in name.casefold() for w in words):
                continue
            if prefix and not entry.path.casefold().startswith(prefix + "/"):
                continue
            if since and entry.file.updated_at < since:
                continue
            lists.append(entry)
        counts = _item_counts([e.file for e in lists])
        lists = [
            {
                "kind": "list",
                "url": reverse("list", args=[e.file.id]),
                "title": e.file.name.removesuffix(".list"),
                "owner": _owner_of(e),
                "updated_at": e.file.updated_at,
                "counts": counts.get(e.file.id),
            }
            for e in lists
        ]
        lists.sort(key=lambda r: r["updated_at"], reverse=True)
    # A list whose name has the words is likely what you're after, so lists
    # lead when ranking by match. Recent mixes both by date.
    results = lists + rows
    if recent:
        results.sort(key=lambda r: r["updated_at"], reverse=True)
    results = results[:SEARCH_LIMIT]
    filtered = bool(query or tag or folder or kind or changed)
    return {"results": results, "recent": recent, "filtered": filtered, "count": len(results)}


def _owner_of(entry) -> str:
    return "" if entry.role == permissions.OWNER else entry.file.owner.username


def _item_counts(files) -> dict:
    """Each list's (items left to do, items), from its text."""
    if not files:
        return {}
    counts = {}
    for file, data in zip(files, get_store().get_many([f.storage_key for f in files]), strict=True):
        try:
            doc = listfmt.parse(data.decode("utf-8", errors="replace"))
        except listfmt.ListFormatError:
            continue
        counts[file.id] = (sum(1 for item in doc.items if not item.checked), len(doc.items))
    return counts


def _tag_counts(user) -> list[dict]:
    """Your tags, most used first, as the Tags page and the search filter
    show them."""
    visible = [e for e in sharing.visible_files(user, kinds=(File.Kind.NOTE, File.Kind.ATTACHMENT)) if not is_hidden(e.path)]
    notes_open = {e.file.id for e in visible if e.file.kind == File.Kind.NOTE}
    files = [e.file.id for e in visible if e.file.kind == File.Kind.ATTACHMENT]
    # key -> (name, files with it): notes' own tags, and files' tags,
    # stored or from the notes that embed them.
    counted: dict = {}
    for file_id, key, name in Tag.objects.filter(file_id__in=notes_open).filter(Q(in_frontmatter=True) | Q(in_body=True)).values_list("file_id", "key", "name"):
        counted.setdefault(key, [name, set()])[1].add(file_id)
    for file_id, names in file_tags.file_tags(files, notes_open).items():
        for name in names:
            counted.setdefault(notefmt.tag_key(name), [name, set()])[1].add(file_id)
    rows = [{"key": key, "name": name, "count": len(ids)} for key, (name, ids) in counted.items()]
    rows.sort(key=lambda r: (-r["count"], r["key"]))
    return rows


@login_required
def today(request):
    """Today's daily note (Daily/2026/11/07.md), made from the daily
    template the first time, the way Obsidian makes it when you open it."""
    try:
        file, created = daily.daily_note(request.user)
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
        return redirect("notes")
    # Made just now: open it to write, like a new note, with the cursor at
    # the end of whatever the template put in.
    url = reverse("note", kwargs={"file_id": file.id})
    return redirect(f"{url}?edit=1" if created else url)


@login_required
def receive(request):
    """Add to vJournal: what another app shared (Android's share sheet, via
    the manifest's share_target) goes into today's note, a list, or a new
    note. The share arrives as a GET; saving is a normal form post."""
    if request.method == "POST":
        return _receive_save(request)
    title = request.GET.get("title", "")
    text = _shared_text(title, request.GET.get("text", ""), request.GET.get("url", ""))
    return _receive_page(request, text, _shared_name(title, text))


@csrf_exempt
def receive_share(request):
    """The share sheet's POST, when the service worker didn't take it (the
    app was just installed, or the worker was updating). Without a CSRF
    token it saves nothing: text goes on to /add, and files are asked for
    again."""
    query = {k: request.POST.get(k, "") for k in ("title", "text", "url") if request.POST.get(k)}
    if request.FILES:
        query["lost"] = "1"
    return redirect(reverse("receive") + ("?" + urllib.parse.urlencode(query) if query else ""))


def _receive_page(request, text: str, name: str, *, status=200):
    lists = [e for e in sharing.visible_files(request.user) if e.role != permissions.READ]
    return render(
        request,
        "web/receive.html",
        {
            "text": text,
            "name": name,
            "lists": lists,
            "shared": request.GET.get("shared", "").isdigit(),
            # Files with only a title: the title names them, there's no text.
            "shared_text": bool(request.GET.get("text") or request.GET.get("url")),
            "lost": request.GET.get("lost") == "1",
            "accept": ",".join(pwa.SHARED_TYPES),
        },
        status=status,
    )


def _receive_save(request):
    text = request.POST.get("text", "").strip()
    where = request.POST.get("where", "")
    if not text:
        messages.error(request, "There's nothing to add.")
        return redirect("receive")
    try:
        if where == "today":
            file, _ = daily.daily_note(request.user)
            editing.append_to_note(request.user, file.id, text)
            messages.success(request, "Added to today's note.")
            return redirect("note", file_id=file.id)
        if where == "note":
            state = editing.create_note(request.user, request.POST.get("name", "").strip() or _shared_name("", text), text)
            return redirect("note", file_id=state.file.id)
        if where.startswith("list:"):
            file_id = uuid.UUID(where.removeprefix("list:"))
            lines = [line.strip().removeprefix("- ").strip() for line in text.splitlines()]
            services.edit_list(request.user, file_id, [{"op": "add", "text": line, "section": None} for line in lines if line])
            messages.success(request, "Added to the list.")
            return redirect("list", file_id=file_id)
    except (ValueError, File.DoesNotExist):
        raise Http404 from None
    except (ValidationError, PermissionDenied, listfmt.ListFormatError) as exc:
        messages.error(request, _message(exc))
        return _receive_page(request, text, request.POST.get("name", ""), status=400)
    raise Http404


def _shared_text(title: str, text: str, url: str) -> str:
    """One block from a share's parts. Apps fill them unevenly: most put the
    link in text, some repeat the title there, a few send only the url."""
    parts = []
    for part in (title.strip(), text.strip(), url.strip()):
        if part and not any(part in seen for seen in parts):
            parts.append(part)
    return "\n".join(parts)


def _shared_name(title: str, text: str) -> str:
    """A name for a new note: the share's title, else its first line."""
    first = title.strip() or next((line.strip() for line in text.splitlines() if line.strip()), "")
    name = re.sub(r"[\\/:*?\"<>|#^\[\]]+", " ", first)
    name = re.sub(r"\s+", " ", name).strip()[:80].strip()
    return name or f"Shared {timezone.localdate():%Y-%m-%d}"


@login_required
def tags(request):
    return render(request, "web/tags.html", {"tags": _tag_counts(request.user)})


NOTES_PAGE = 100


@login_required
def notes_home(request):
    """The Notes tab: your notes and files, flat, most recently changed
    first. Browse further with search, tags and links. Folders only show
    under Shared, so an old ?path= link goes there. Searching lives at
    /search/; old links with ?q= or ?tag= go there."""
    if request.GET.get("q") or request.GET.get("tag"):
        return redirect(reverse("search") + "?" + request.GET.urlencode())
    if folder := request.GET.get("path", "").strip().strip("/"):
        return redirect(_shared_url(folder))
    own = [
        e
        for e in sharing.visible_files(request.user, kinds=(File.Kind.NOTE, File.Kind.ATTACHMENT))
        if e.role == permissions.OWNER and not is_hidden(e.path)
    ]
    own.sort(key=lambda e: e.file.updated_at, reverse=True)
    try:
        page = max(1, int(request.GET.get("page", "1")))
    except ValueError:
        page = 1
    shown = own[(page - 1) * NOTES_PAGE : page * NOTES_PAGE]
    titles = dict(
        NoteMeta.objects.filter(file_id__in=[e.file.id for e in shown]).values_list("file_id", "frontmatter")
    )
    rows = [
        {
            "url": reverse("note" if e.file.kind == File.Kind.NOTE else "file", args=[e.file.id]),
            "kind": e.file.kind,
            "image": e.file.kind == File.Kind.ATTACHMENT and markdown.is_image(e.file),
            "title": display_title(e.path, note_title(e.file, titles.get(e.file.id) or {}))
            if e.file.kind == File.Kind.NOTE
            else e.file.name,
            "updated_at": e.file.updated_at,
        }
        for e in shown
    ]
    return render(
        request,
        "web/notes.html",
        {
            "rows": rows,
            "count": len(own),
            "page": page,
            "next_page": page + 1 if page * NOTES_PAGE < len(own) else None,
            "prev_page": page - 1 if page > 1 else None,
        },
    )


@login_required
def shared(request):
    """The Shared tab. Without ?path=: what's shared with you, one row per
    person, and what you share. With ?path=: a folder, one level at a time,
    the only place folders show."""
    user = request.user
    folder = request.GET.get("path", "").strip().strip("/")
    if folder:
        return _folder_page(request, folder)

    entries = sharing.visible_files(user, kinds=(File.Kind.LIST, File.Kind.NOTE, File.Kind.ATTACHMENT))
    people: dict[str, dict[str, int]] = {}
    for entry in entries:
        if entry.role != permissions.OWNER and not is_hidden(entry.path):
            c = people.setdefault(entry.file.owner.username, {"list": 0, "note": 0, "attachment": 0})
            c[entry.file.kind] += 1
    for _, path in sharing.addable_folders(user):
        owner = path.split("/")[1]
        if owner.lower() != user.username.lower():
            people.setdefault(owner, {"list": 0, "note": 0, "attachment": 0})
    with_you = [
        {"name": name, "url": _shared_url(f"{sharing.SHARED_ROOT}/{name}"), "summary": _summary(c["list"], c["note"])}
        for name, c in sorted(people.items(), key=lambda kv: kv[0].lower())
    ]

    by_target: dict = {}
    shares = list(
        Share.objects.filter(Q(file__owner=user, file__deleted_at__isnull=True) | Q(folder__owner=user))
        .select_related("file", "folder", "user")
        .order_by("user__username")
    )
    # Every shared folder's path at once, not two queries a folder.
    folder_paths = shared_folder_paths(user, [s.folder for s in shares if s.folder_id])
    for share in shares:
        target = share.target
        row = by_target.get(target.pk)
        if row is None:
            if share.file_id:
                kind = target.kind
                name = target.name.removesuffix(".list") if kind == File.Kind.LIST else target.name.removesuffix(".md")
                url = reverse("list" if kind == File.Kind.LIST else "note", args=[target.id])
            else:
                path = folder_paths.get(target.pk) or display_path(user, target)
                kind, name, url = "folder", target.name, _shared_url(path)
            row = by_target[target.pk] = {"kind": kind, "name": name, "url": url, "people": []}
        row["people"].append(share.user.username + (" (read-only)" if share.role == Share.Role.READ else ""))
    you_share = sorted(by_target.values(), key=lambda r: r["name"].lower())
    for row in you_share:
        row["people"] = ", ".join(row["people"])
    return render(request, "web/shared.html", {"with_you": with_you, "you_share": you_share})


def _folder_page(request, folder: str):
    """A folder: its subfolders, then the lists and notes directly in it."""
    user = request.user
    entries = sharing.visible_files(user, kinds=(File.Kind.LIST, File.Kind.NOTE))
    # Folders count even when empty: a new Household folder has nothing in it yet.
    folder_paths = [path for _, path in sharing.addable_folders(user)]
    prefix = f"{folder}/"

    counts: dict[str, dict[str, int]] = {}
    for path in folder_paths:
        if path.startswith(prefix):
            counts.setdefault(path[len(prefix) :].split("/", 1)[0], {"list": 0, "note": 0})
    lists_here, notes_here = [], []
    for entry in entries:
        if not entry.path.startswith(prefix) or is_hidden(entry.path):
            continue
        rest = entry.path[len(prefix) :]
        if "/" in rest:
            sub = counts.setdefault(rest.split("/", 1)[0], {"list": 0, "note": 0})
            sub[entry.file.kind] += 1
        elif entry.file.kind == File.Kind.LIST:
            lists_here.append(entry)
        else:
            notes_here.append(entry)

    try:
        current = resolve_folder(user, folder)
    except PathNotFound:
        current = None
    if current is not None and not in_share(current):
        current = None  # a folder nobody shares has no page
    if current is None and not counts and not lists_here and not notes_here:
        raise Http404

    titles = dict(NoteMeta.objects.filter(file_id__in=[e.file.id for e in notes_here]).values_list("file_id", "frontmatter"))
    # Dated notes (a daily folder) newest first, then the rest by title.
    dated = sorted((e for e in notes_here if _DATED.search(e.path)), key=lambda e: e.path, reverse=True)
    undated = [e for e in notes_here if not _DATED.search(e.path)]
    notes = [
        {
            "id": e.file.id,
            "title": display_title(e.path, note_title(e.file, titles.get(e.file.id) or {})),
            "updated_at": e.file.updated_at,
            "read_only": e.role == "read",
        }
        for e in dated
    ] + sorted(
        (
            {
                "id": e.file.id,
                "title": note_title(e.file, titles.get(e.file.id) or {}),
                "updated_at": e.file.updated_at,
                "read_only": e.role == "read",
            }
            for e in undated
        ),
        key=lambda n: n["title"].lower(),
    )
    subfolders = [
        {"name": name, "url": _shared_url(f"{prefix}{name}"), "summary": _summary(c["list"], c["note"])}
        for name, c in sorted(counts.items(), key=lambda kv: kv[0].lower())
    ]
    crumbs = _crumbs(folder)
    parent = crumbs[-2][1] if len(crumbs) > 1 else ""
    return render(
        request,
        "web/folder.html",
        {
            "folder": folder,
            "name": folder.rsplit("/", 1)[-1],
            "back_url": _shared_url(parent),
            "crumbs": [(name, _shared_url(path)) for name, path in crumbs],
            "subfolders": subfolders,
            "lists": sorted(lists_here, key=lambda e: e.file.name.lower()),
            "notes": notes,
            "current": current,
            "can_add": current is not None and permissions.can_add_to_folder(user, current),
            "can_share": current is not None and current.owner_id == user.pk,
            "empty": not subfolders and not lists_here and not notes,
        },
    )


def _in_shared(path: str) -> bool:
    return path == sharing.SHARED_ROOT or path.startswith(sharing.SHARED_ROOT + "/")


def _shared_url(path: str) -> str:
    """The Shared tab, or a folder in it. Shared and Shared/<owner> are the
    tab itself and a person's top level."""
    if not path or path == sharing.SHARED_ROOT:
        return reverse("shared")
    return reverse("shared") + "?" + urllib.parse.urlencode({"path": path})


def _summary(lists: int, notes: int) -> str:
    parts = []
    if lists:
        parts.append(f"{lists} list{'s' if lists != 1 else ''}")
    if notes:
        parts.append(f"{notes} note{'s' if notes != 1 else ''}")
    return " · ".join(parts) or "Empty"


@login_required
def note_detail(request, file_id):
    vault = reading.Vault.for_user(request.user)
    entry = vault.entries.get(file_id)
    if entry is None or entry.file.kind != File.Kind.NOTE:
        raise Http404
    file = entry.file
    text = get_store().get(file.storage_key).decode("utf-8", errors="replace")
    meta = NoteMeta.objects.filter(file=file).first()
    frontmatter = meta.frontmatter if meta else {}
    title = display_title(entry.path, note_title(file, frontmatter))
    html = _render_note(vault, entry, text, title)
    folder = entry.path.rpartition("/")[0]
    backlinks = reading.backlinks_in(vault, entry)
    for source in backlinks["backlinks"]:
        source["title"] = display_title(source["path"], source["title"])
        for link in source["links"]:
            link["context"] = " ".join(note_search.plain_text(link["context"]).split())
    seen: set = set()
    targets = []
    for link in file.links_out.all():
        if link.target_id and link.target_id not in seen and link.target_id != file.id:
            target = vault.entries.get(link.target_id)
            if target is not None and target.file.kind == File.Kind.NOTE:
                seen.add(link.target_id)
                targets.append(target)
    frontmatters = (
        dict(NoteMeta.objects.filter(file_id__in=seen).values_list("file_id", "frontmatter")) if seen else {}
    )
    links_out = [
        {
            "id": target.file.id,
            "title": display_title(target.path, note_title(target.file, frontmatters.get(target.file.id) or {})),
        }
        for target in targets
    ]
    return render(
        request,
        "web/note.html",
        {
            "entry": entry,
            "title": title,
            "html": html,
            "outline": _outline(html),
            "properties": [(k, _property(v)) for k, v in frontmatter.items() if k not in ("title", "tags", "tag", "aliases")],
            "tags": list(Tag.objects.filter(file=file).values_list("name", flat=True)),
            "backlinks": backlinks,
            "links_out": links_out,
            "back_url": _shared_url(folder) if _in_shared(entry.path) else reverse("notes"),
            "crumbs": [(name, _shared_url(path)) for name, path in _crumbs(folder)] if _in_shared(entry.path) else [],
            "can_edit": entry.role in (permissions.OWNER, permissions.EDIT),
            "is_owner": entry.role == permissions.OWNER,
            "path_without_md": entry.path.removesuffix(".md"),
            "from_list": _from_list(request.user, file),
            "pinned": pins.is_pinned(request.user, file.id),
            # The page is the editor (app.js mounts it over the rendered
            # note), read-only for readers, as in the native app.
            "text": text,
            "revision": file.revision,
            "title_in_text": _opens_with_title(text, title),
        },
    )


def _from_list(user, note):
    """The list and item a note belongs to, for "From Camping trip · Tent"."""
    found = item_notes.list_for_note(user, note)
    if found is None:
        return None
    lst, item = found
    return {"id": lst.id, "title": services.get_list(user, lst.id).doc.title, "item": item.text if item else ""}


@login_required
def note_edit(request, file_id):
    """The whole note in a textarea. Saving sends the revision it started
    from; if someone (another device, or an agent) saved since, the editor
    comes back with your text and theirs to compare, and nothing is lost."""
    entry = _editable_note(request, file_id)
    file = entry.file
    if request.method == "POST":
        text = request.POST.get("text", "")
        try:
            base = int(request.POST.get("base_revision", ""))
        except ValueError:
            base = -1
        try:
            state = editing.update_note(request.user, file.id, text, base_revision=base)
        except services.Conflict as exc:
            file.refresh_from_db()
            theirs = get_store().get(file.storage_key).decode("utf-8", errors="replace")
            return _editor_page(
                request,
                entry,
                text,
                exc.current_revision,
                status=409,
                theirs=theirs,
                changes=_changes_since(file, base, theirs),
                conflict=True,
            )
        except ValidationError as exc:
            messages.error(request, _message(exc))
            return _editor_page(request, entry, text, base, status=400)
        # The note page edits in place. A redirect would push /edit onto
        # history, and Back would return to the editor.
        if request.headers.get("X-Requested-With") == FETCH_HEADER:
            # The note page keeps editing: it needs the revision it now holds.
            saved = HttpResponse(status=204)
            saved["X-Revision"] = str(state.revision)
            return saved
        return redirect("note", file_id=file.id)
    text = get_store().get(file.storage_key).decode("utf-8", errors="replace")
    return _editor_page(request, entry, text, file.revision)


@login_required
@require_GET
def note_link(request, file_id):
    """Where a link in this note goes, for the editor: {"url", "kind",
    "image"}, resolved the way the note page resolves it, for whoever is
    reading. 404 when it names nothing they can open."""
    vault = reading.Vault.for_user(request.user)
    entry = vault.entries.get(file_id)
    if entry is None or entry.file.kind != File.Kind.NOTE:
        raise Http404
    target, _, subpath = request.GET.get("to", "").strip().partition("#")
    linker = markdown.Linker.for_entries(vault.entries.values(), entry)
    # [[#Heading]] is this note.
    file = linker.resolve(target) if target else entry.file
    if file is None:
        raise Http404
    found = {
        "url": linker.url(file, subpath),
        "kind": file.kind,
        "image": file.kind == File.Kind.ATTACHMENT and markdown.is_image(file),
    }
    if file.kind == File.Kind.ATTACHMENT:
        found["page"] = reverse("file", args=[file.id])  # where a click goes
    return JsonResponse(found)


@login_required
@require_GET
def note_related(request, file_id):
    """Notes close in meaning to this one, for its side panel: loaded when
    the panel opens, since it asks the embedding model."""
    vault = reading.Vault.for_user(request.user)
    entry = vault.entries.get(file_id)
    if entry is None or entry.file.kind != File.Kind.NOTE:
        raise Http404
    from apps.files import semantic

    found = [
        {"title": display_title(e.path, title), "url": reverse("note", args=[e.file.id])}
        for e, title in semantic.similar_for(request.user, entry.file)
        if not is_hidden(e.path)
    ]
    return JsonResponse({"similar": found})


@login_required
@require_POST
def note_preview(request, file_id):
    """The editor's Preview: the text as the note page would show it."""
    entry = _editable_note(request, file_id)
    vault = reading.Vault.for_user(request.user)
    text = request.POST.get("text", "")
    parsed = notefmt.parse(text)
    title = display_title(entry.path, note_title(entry.file, parsed.frontmatter if parsed.frontmatter_valid else {}))
    html = _render_note(vault, vault.entries.get(entry.file.id, entry), text, title)
    return JsonResponse({"title": title, "html": html})


@login_required
@require_POST
def create_note(request):
    """New note: a name, a folder, and optionally a template. Opens the editor."""
    name = request.POST.get("name", "").strip()
    folder = _folder_or_none(request.POST.get("folder"))
    template = request.POST.get("template", "").strip()
    path = f"{display_path(request.user, folder)}/{name}" if folder is not None else name
    try:
        if template:
            state = daily.create_from_template(request.user, template, path)
        else:
            state = editing.create_note(request.user, path, "")
    except (ValidationError, PermissionDenied, File.DoesNotExist) as exc:
        messages.error(request, _message(exc) if not isinstance(exc, File.DoesNotExist) else "You can't add notes there.")
        return redirect(_new_url(folder))
    # Land on the note and let the page open the editor. A separate /edit
    # visit is what Back kept returning to.
    return redirect(f"{reverse('note', kwargs={'file_id': state.file.id})}?edit=1")


@login_required
@require_POST
def note_move(request, file_id):
    entry = _editable_note(request, file_id)
    try:
        state = editing.move_note(request.user, entry.file.id, request.POST.get("path", ""))
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
    else:
        messages.success(request, f"Moved to {state.path.removesuffix('.md')}.")
    return redirect("note", file_id=entry.file.id)


@login_required
@require_POST
def note_delete(request, file_id):
    entry = _editable_note(request, file_id)
    folder = entry.path.rpartition("/")[0]
    try:
        editing.delete_note(request.user, entry.file.id)
    except PermissionDenied as exc:
        messages.error(request, _message(exc))
        return redirect("note", file_id=entry.file.id)
    messages.success(request, "Note deleted. Find it in Recently deleted to bring it back.")
    return redirect(_shared_url(folder) if _in_shared(entry.path) else reverse("notes"))


@login_required
@require_POST
def restore_note(request, file_id):
    try:
        state = editing.restore_note(request.user, file_id)
    except (File.DoesNotExist, PermissionDenied):
        raise Http404 from None
    except ValidationError as exc:
        messages.error(request, _message(exc))
        return redirect("deleted")
    messages.success(request, "Note restored.")
    return redirect("note", file_id=state.file.id)


@login_required
@require_POST
def upload(request):
    """Add photos or files (apps.files.attaching): from the share sheet's
    page (/add), or from a note, where the editor embeds them. Fields:
    `files` (one or more), and `note` (an id) or `where=today` to embed
    them there. From the editor (fetch) the answer is JSON: each file's
    name, its ![[embed]] and its page."""
    uploads = request.FILES.getlist("files")
    fetch = request.headers.get("X-Requested-With") == FETCH_HEADER
    note = None
    if note_id := request.POST.get("note"):
        try:
            note = File.objects.filter(pk=note_id, kind=File.Kind.NOTE, deleted_at__isnull=True).first()
        except ValidationError:
            note = None
        if note is None or not permissions.can_edit(request.user, note):
            raise Http404
    today = request.POST.get("where") == "today"
    added, problems = [], []
    if request.POST.get("where") == "note" and uploads and note is None:
        # The share page's "Save as a new note": a note holding them.
        name = request.POST.get("name", "").strip() or f"Shared {timezone.localtime():%Y-%m-%d %H%M}"
        try:
            note = editing.create_note(request.user, name, "").file
        except ValidationError as exc:
            problems.append(_message(exc))
            uploads = []
    if not uploads:
        problems.append("Choose a photo or a file first.")
    for upload in uploads[:20]:
        if upload.size > attaching.MAX_BYTES:
            problems.append(f"{upload.name}: bigger than {attaching.MAX_BYTES // 1024 // 1024} MB.")
            continue
        try:
            # Embedding goes after each file, so the order is the order chosen.
            file, target = attaching.attach(request.user, upload.name, upload.read(), note=note, today=today)
        except ValidationError as exc:
            problems.append(f"{upload.name}: {_message(exc)}")
            continue
        note = target if target is not None else note
        today = False if target is not None else today
        added.append(file)
    if fetch:
        return JsonResponse(
            {
                "files": [
                    {"name": f.name, "embed": attaching.embed(f), "page": reverse("file", args=[f.id]), "url": reverse("attachment", args=[f.id])}
                    for f in added
                ],
                "problems": problems,
            },
            status=200 if added or not problems else 400,
        )
    for problem in problems:
        messages.error(request, problem)
    if added:
        messages.success(request, f"Added {len(added)} file{'s' if len(added) != 1 else ''}.")
    if note is not None and added:
        return redirect("note", file_id=note.id)
    if len(added) == 1:
        return redirect("file", file_id=added[0].id)
    return redirect("notes" if added else "receive")


@login_required
def file_page(request, file_id):
    """A file (an image or a PDF) beside your notes: what it is, its tags,
    and the notes it's in. Tags are stored on the file (apps.files.tags);
    it also has the tags of the notes that embed it, shown apart because
    they're changed in those notes. POST add=<tags> or remove=<tag>."""
    vault = reading.Vault.for_user(request.user)
    entry = vault.entries.get(file_id)
    if entry is None or entry.file.kind != File.Kind.ATTACHMENT:
        raise Http404
    file = entry.file
    can_edit = entry.role in (permissions.OWNER, permissions.EDIT)
    if request.method == "POST":
        if not can_edit:
            raise PermissionDenied
        try:
            if added := request.POST.get("add", "").replace(",", " ").split():
                file_tags.add(file, [t.lstrip("#") for t in added])
            if removed := request.POST.get("remove", "").strip():
                file_tags.remove(file, [removed])
        except ValidationError as exc:
            messages.error(request, _message(exc))
        return redirect("file", file_id=file.id)
    notes_open = {k for k, e in vault.entries.items() if e.file.kind == File.Kind.NOTE}
    from_notes = file_tags.inherited([file.id], notes_open).get(file.id, [])
    stored = file_tags.stored(file)
    stored_keys = {notefmt.tag_key(t) for t in stored}
    sources = (
        Link.objects.filter(target=file, source_id__in=notes_open)
        .order_by("source_id")
        .values_list("source_id", flat=True)
        .distinct()
    )
    frontmatters = dict(NoteMeta.objects.filter(file_id__in=list(sources)).values_list("file_id", "frontmatter"))
    in_notes = sorted(
        (
            {
                "id": vault.entries[source].file.id,
                "title": display_title(vault.entries[source].path, note_title(vault.entries[source].file, frontmatters.get(source) or {})),
            }
            for source in sources
        ),
        key=lambda n: n["title"].casefold(),
    )
    return render(
        request,
        "web/file.html",
        {
            "entry": entry,
            "image": markdown.is_image(file),
            "size": file.revisions.filter(number=file.revision).values_list("size", flat=True).first(),
            "stored": stored,
            "from_notes": [t for t in from_notes if notefmt.tag_key(t) not in stored_keys],
            "in_notes": in_notes,
            "can_edit": can_edit,
            "back_url": _shared_url(entry.path.rpartition("/")[0]) if _in_shared(entry.path) else reverse("notes"),
        },
    )


@login_required
def attachment(request, file_id):
    """An attachment's bytes. Images show inline; anything else downloads.

    Served from vJournal's own origin, so the response can't be allowed to
    run anything: a sandboxed CSP, no sniffing, and non-images as downloads
    (an .html or .svg in a vault is someone's file, not our page)."""
    file = File.objects.filter(pk=file_id, kind=File.Kind.ATTACHMENT, deleted_at__isnull=True).first()
    if file is None or not permissions.can_read(request.user, file):
        raise Http404
    content_type = content_type_for(file)
    response = HttpResponse(get_store().get(file.storage_key), content_type=content_type)
    disposition = "inline" if content_type.startswith("image/") else "attachment"
    response["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{urllib.parse.quote(file.name)}"
    response["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response


_HEADING = re.compile(r'<h([1-4]) id="([^"]+)">(.*?)</h\1>', re.S)


_LEADING_H1 = re.compile(r'^\s*<h1 id="[^"]*">(.*?)</h1>\n?', re.S)


def _render_note(vault, entry, text: str, title: str) -> str:
    body = text[notefmt.split_frontmatter(text)[1] :]
    html = markdown.render(body, markdown.Linker.for_entries(vault.entries.values(), entry))
    return _without_title_heading(html, title)


def _changes_since(file, base: int, theirs: str) -> list[tuple[str, str]]:
    """What changed between the revision the editor opened and now, as
    ("+" or "-", line) pairs: only the changed lines, in order."""
    if not 1 <= base <= file.revision:
        return []
    try:
        before = get_store().get(revision_key(file.id, base)).decode("utf-8", errors="replace")
    except Exception:  # an object gone from the store: show no diff, not an error
        return []
    diff = difflib.ndiff(before.splitlines(), theirs.splitlines())
    return [(line[0], line[2:]) for line in diff if line[:1] in ("+", "-")]


def _editable_note(request, file_id) -> sharing.Entry:
    """The note, if this person can edit it. Not found otherwise, even for
    readers: the edit pages are for editors."""
    file = File.objects.filter(pk=file_id, kind=File.Kind.NOTE, deleted_at__isnull=True).select_related("owner", "folder").first()
    if file is None or not permissions.can_edit(request.user, file):
        raise Http404
    role = permissions.file_role(request.user, file)
    return sharing.Entry(file=file, path=display_path(request.user, file), role=role)


_FIRST_HEADING = re.compile(r"\A\s*#[ \t]+(.*?)[ \t#]*$", re.MULTILINE)


def _opens_with_title(text: str, title: str) -> bool:
    """Whether the note's text starts with "# <its title>", so the page
    shouldn't show the title again above the editor. The native app's
    opensWithTitle does the same."""
    body = text[notefmt.split_frontmatter(text)[1] :]
    m = _FIRST_HEADING.match(body)
    return bool(m) and m.group(1).strip().casefold() == title.strip().casefold()


def _without_title_heading(html: str, title: str):
    """Most notes open with "# Their title". The page already shows the
    title, so drop that heading rather than show it twice."""
    m = _LEADING_H1.match(html)
    if m and unescape(strip_tags(m.group(1))).strip().casefold() == title.strip().casefold():
        return html[m.end() :]
    return html


def _outline(html: str) -> list[dict]:
    """The note's headings, for "On this page"."""
    items = []
    for level, anchor, inner in _HEADING.findall(html):
        text = strip_tags(inner).strip()
        if text:
            items.append({"level": int(level), "id": anchor, "text": unescape(text)})
    if len(items) < 2:
        return []
    top = min(i["level"] for i in items)
    for i in items:
        i["depth"] = min(i["level"] - top, 2)
    return items


def _crumbs(folder: str) -> list[tuple[str, str]]:
    parts = [p for p in folder.split("/") if p]
    return [(name, "/".join(parts[: i + 1])) for i, name in enumerate(parts)]


def _snippet_html(snippet: str):
    """Search snippets mark matches with <mark>, around text from the note
    itself. Escape everything, then put the marks back."""
    escaped = escape(snippet)
    return mark_safe(escaped.replace("&lt;mark&gt;", "<mark>").replace("&lt;/mark&gt;", "</mark>"))


def _property(value) -> str:
    if isinstance(value, list):
        return ", ".join(_property(v) for v in value)
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_property(v)}" for k, v in value.items())
    return "" if value is None else str(value)


# --- helpers -------------------------------------------------------------------


def _get_list(request, file_id) -> services.ListState:
    try:
        return services.get_list(request.user, file_id)
    except File.DoesNotExist:
        raise Http404 from None


def _list_context(request, state) -> dict:
    return {
        "state": state,
        "path": display_path(request.user, state.file),
        "can_edit": permissions.can_edit(request.user, state.file),
        "is_owner": state.file.owner_id == request.user.pk,
        "list_data": _list_json(request, state),
        "shared_with": _shared_with(request.user, state.file),
        "pinned": pins.is_pinned(request.user, state.file.id),
    }


def _list_json(request, state) -> dict:
    """The list for @vjournal/list's view: its items as listfmt has them,
    and each linked note this person can open, with its first words."""
    attached = item_notes.notes_for_items(request.user, state.file, state.doc)
    return {
        "revision": state.revision,
        "title": state.doc.title,
        "can_edit": permissions.can_edit(request.user, state.file),
        "items": [item.as_dict() for item in state.doc.items],
        "notes": {
            item_id: {"href": reverse("note", args=[note.file.id]), "snippet": note.snippet}
            for item_id, note in attached.items()
        },
    }


def _shared_with(user, file) -> str:
    """Who else has this list, for the line under its title (owner only)."""
    if file.owner_id != user.pk:
        return ""
    names = {s.user.username for s in sharing.shares_of(user, file)}
    folder = file.folder
    while folder is not None:
        names |= {s.user.username for s in sharing.shares_of(user, folder)}
        folder = folder.parent
    return ", ".join(sorted(names))


# A pasted list: "- milk", "* [ ] eggs", "1. bread". The marker isn't the item.
_LIST_MARKER = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")


def _ops_from_form(data) -> list[dict]:
    kind = data.get("op", "")
    if kind == "toggle":
        # The form says what the item looked like when it was tapped, so a
        # double tap or a stale page can't flip it back.
        return [{"op": "uncheck" if data.get("checked") == "1" else "check", "id": data.get("id", "")}]
    op = {"op": kind}
    for field in ("id", "text", "title", "note"):
        if data.get(field) is not None:
            op[field] = data[field]
    if kind in ("add", "move"):
        op["section"] = (data.get("new_section") or "").strip() or data.get("section") or None
    text = op.get("text")
    if kind == "rename" and text:
        # The box wraps, so a line break can only be a slip. Items are one line.
        op["text"] = " ".join(text.split())
    if kind == "add" and text and ("\n" in text or "\r" in text):
        # Several lines pasted into the add box are several items.
        lines = [_LIST_MARKER.sub("", line).strip() for line in text.splitlines()]
        lines = [line for line in lines if line]
        if lines:
            return [{**op, "text": line} for line in lines]
    return [op]


def _folder_or_none(value):
    if not value:
        return None
    try:
        return Folder.objects.get(pk=uuid.UUID(value))
    except (ValueError, Folder.DoesNotExist):
        raise Http404 from None


def _share_target(request, kind, target_id):
    model = {"list": File, "folder": Folder}.get(kind)
    if model is None:
        raise Http404
    target = model.objects.filter(pk=target_id).select_related("owner").first()
    if target is None or target.owner_id != request.user.pk:
        raise Http404  # only owners share, and nobody else learns it exists
    if isinstance(target, File) and target.deleted_at is not None:
        raise Http404
    return target


def _message(exc) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(exc.messages)
    return str(exc) or "You can't do that."


def _new_url(folder) -> str:
    """Back to New, still aimed at the folder the form was using."""
    if folder is None:
        return reverse("new")
    return reverse("new") + "?" + urllib.parse.urlencode({"folder": str(folder.pk)})


def _folder_url(user, folder) -> str:
    return _shared_url(display_path(user, folder))


def _editor_page(request, entry, text, revision, *, status=200, **extra):
    """The note editor. `title` is the name the note page shows, not the file name."""
    meta = NoteMeta.objects.filter(file=entry.file).first()
    frontmatter = meta.frontmatter if meta else {}
    context = {
        "entry": entry,
        "text": text,
        "revision": revision,
        "title": display_title(entry.path, note_title(entry.file, frontmatter)),
        **extra,
    }
    # fetch gets the bar and the fields only, so the note page can swap them
    # in without leaving /n/<id>/.
    template = "web/_editor.html" if request.headers.get("X-Requested-With") == FETCH_HEADER else "web/note_edit.html"
    return render(request, template, context, status=status)
