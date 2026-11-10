"""Turn what a person or an agent typed into a file or folder.

A reference is a file id, or a path as that person sees it:

- `Groceries` or `Groceries.list`: one of their own, at the top level
- `Household/Groceries`: inside one of their folders
- `Shared/aaron/Household/Groceries`: something aaron shares with them

The `.list` suffix is optional. A deleted list is not found, including for
its owner; restoring one uses resolve_deleted_file. Anything the person
can't read is reported as not found, so a path never reveals that someone
else's file exists.
"""

from __future__ import annotations

import uuid

from . import permissions
from .models import File, Folder
from .sharing import SHARED_ROOT, UnknownUser, find_user


class PathNotFound(LookupError):
    def __init__(self, ref: str):
        super().__init__(f"nothing at {ref!r} that you can open")
        self.ref = ref


def resolve(user, ref: str) -> File | Folder:
    ref = (ref or "").strip()
    try:
        file_id = uuid.UUID(ref)
    except ValueError:
        target = _resolve_path(user, ref)
    else:
        target = File.objects.select_related("folder", "owner").filter(pk=file_id).first()
    if target is None or not _can_see(user, target):
        raise PathNotFound(ref)
    return target


def resolve_file(user, ref: str) -> File:
    target = resolve(user, ref)
    if not isinstance(target, File):
        raise PathNotFound(ref)
    return target


def resolve_deleted_file(user, ref: str) -> File:
    """A deleted list, by id or by the path it had.

    Does not check that the caller may restore it. services.restore_list
    refuses editors and hides the list from everyone else.
    """
    ref = (ref or "").strip()
    try:
        file_id = uuid.UUID(ref)
    except ValueError:
        target = _resolve_path(user, ref, deleted_only=True)
    else:
        target = File.objects.select_related("folder", "owner").filter(pk=file_id, kind=File.Kind.LIST).first()
    if not isinstance(target, File):
        raise PathNotFound(ref)
    return target


def resolve_folder(user, ref: str | None) -> Folder | None:
    """None or "" means the top level of your own tree."""
    if not (ref or "").strip(" /"):
        return None
    target = resolve(user, ref)
    if not isinstance(target, Folder):
        raise PathNotFound(ref)
    return target


def display_path(user, target: File | Folder) -> str:
    """The path as this person sees it."""
    if target.owner_id == user.pk:
        return target.path
    return f"{SHARED_ROOT}/{target.owner.username}/{target.path}"


def _resolve_path(user, ref: str, *, deleted_only: bool = False) -> File | Folder | None:
    parts = [p for p in ref.strip("/").split("/") if p]
    if not parts:
        return None
    owner = user
    if parts[0] == SHARED_ROOT and len(parts) >= 3:
        try:
            owner = find_user(parts[1])
        except UnknownUser:
            return None
        parts = parts[2:]

    folder = None
    for name in parts[:-1]:
        folder = Folder.objects.filter(owner=owner, parent=folder, name=name).first()
        if folder is None:
            return None

    last = parts[-1]
    files = File.objects.select_related("folder", "owner").filter(owner=owner, folder=folder)
    if deleted_only:
        # Several deleted lists can share a name. The newest is the one to restore.
        files = files.filter(deleted_at__isnull=False).order_by("-deleted_at")
    else:
        files = files.filter(deleted_at__isnull=True)
    for name in (last, f"{last}.list"):
        found = files.filter(name=name).first()
        if found is not None:
            return found
    if deleted_only:
        return None
    return Folder.objects.select_related("owner").filter(owner=owner, parent=folder, name=last).first()


def _can_see(user, target) -> bool:
    if isinstance(target, File):
        return permissions.can_read(user, target)
    return permissions.folder_role(user, target) is not None
