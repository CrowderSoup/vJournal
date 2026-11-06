"""The web UI: phone-first, server-rendered.

Every control is a plain form, so it all works without JavaScript.
static/web/app.js upgrades the list page: taps post in the background and
swap in the re-rendered items instead of reloading the page.

Everything goes through apps.files.services and sharing, like the MCP tools.
"""

from __future__ import annotations

import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.files import listfmt, permissions, services, sharing
from apps.files.models import File, Folder
from apps.files.paths import display_path

FETCH_HEADER = "fetch"  # X-Requested-With from static/web/app.js


@login_required
def home(request):
    entries = sharing.visible_files(request.user)
    folders = sharing.addable_folders(request.user)
    return render(
        request,
        "web/home.html",
        {
            "own": [e for e in entries if e.role == permissions.OWNER],
            "shared": [e for e in entries if e.role != permissions.OWNER],
            "folders": folders,
            "own_folders": [(f, path) for f, path in folders if f.owner_id == request.user.pk],
        },
    )


@login_required
@require_POST
def create_list(request):
    folder = _folder_or_none(request.POST.get("folder"))
    try:
        state = services.create_list(request.user, request.POST.get("title", ""), folder=folder)
    except (listfmt.ListFormatError, ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
        return redirect("home")
    except IntegrityError:
        messages.error(request, "There's already a list with that name there.")
        return redirect("home")
    return redirect("list", file_id=state.file.id)


@login_required
@require_POST
def create_folder(request):
    parent = _folder_or_none(request.POST.get("parent"))
    try:
        sharing.create_folder(request.user, request.POST.get("name", "").strip(), parent=parent)
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _message(exc))
    except IntegrityError:
        messages.error(request, "There's already a folder with that name there.")
    return redirect("home")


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
    op = _op_from_form(request.POST)
    background = request.headers.get("X-Requested-With") == FETCH_HEADER
    try:
        state = services.edit_list(request.user, file_id, [op])
    except File.DoesNotExist:
        raise Http404 from None
    except (listfmt.ListFormatError, listfmt.ItemNotFound, PermissionDenied) as exc:
        if background:
            return JsonResponse({"error": _message(exc)}, status=400)
        messages.error(request, _message(exc))
        return redirect("list", file_id=file_id)
    if background:
        return JsonResponse(_fragment(request, state))
    return redirect("list", file_id=file_id)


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
    return redirect("home")


@login_required
def recently_deleted(request):
    """Lists the owner deleted. Restoring one brings it back for them."""
    return render(request, "web/deleted.html", {"deleted": services.deleted_lists(request.user)})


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
    """The items fragment, for refreshing after someone else's edit."""
    return JsonResponse(_fragment(request, _get_list(request, file_id)))


@login_required
def share_page(request, kind, target_id):
    target = _share_target(request, kind, target_id)
    if request.method == "POST":
        username = request.POST.get("username", "")
        try:
            if request.POST.get("action") == "remove":
                sharing.unshare(request.user, target, username)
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
            "back": reverse("list", args=[target.id]) if kind == "list" else reverse("home"),
        },
    )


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
        "groups": _grouped(state.doc),
        "sections": state.doc.sections(),
        "checked_count": sum(1 for i in state.doc.items if i.checked),
    }


def _fragment(request, state) -> dict:
    return {
        "revision": state.revision,
        "title": state.doc.title,
        "sections": state.doc.sections(),
        "html": render_to_string("web/_items.html", _list_context(request, state), request=request),
    }


def _grouped(doc) -> list[tuple[str | None, list]]:
    groups = [(None, [i for i in doc.items if i.section is None])]
    groups += [(name, [i for i in doc.items if i.section == name]) for name in doc.sections()]
    return [(name, items) for name, items in groups if items]


def _op_from_form(data) -> dict:
    kind = data.get("op", "")
    if kind == "toggle":
        # The form says what the item looked like when it was tapped, so a
        # double tap or a stale page can't flip it back.
        return {"op": "uncheck" if data.get("checked") == "1" else "check", "id": data.get("id", "")}
    op = {"op": kind}
    for field in ("id", "text", "title"):
        if data.get(field) is not None:
            op[field] = data[field]
    if kind in ("add", "move"):
        op["section"] = (data.get("new_section") or "").strip() or data.get("section") or None
    return op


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
