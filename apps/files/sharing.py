"""Sharing files and folders with other people, by vJournal username.

- Ad-hoc: share one file with a person, to read or to edit.
- Shared folders: share a folder, and everything inside it (files and
  subfolders, including ones added later) follows.

Only the owner shares. What's shared with you shows up as
Shared/<owner>/<path>, the owner's own path for it.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from . import permissions
from .models import File, Folder, Share, validate_name
from .notes import file_path, folder_paths

SHARED_ROOT = "Shared"


class UnknownUser(LookupError):
    def __init__(self, username: str):
        super().__init__(f"no vJournal user named {username!r} (they need to sign in once first)")
        self.username = username


def find_user(username: str):
    User = get_user_model()
    try:
        return User.objects.get(username__iexact=(username or "").strip())
    except User.DoesNotExist:
        raise UnknownUser(username) from None


def create_folder(user, name: str, *, parent: Folder | None = None) -> Folder:
    """A folder of yours, or a subfolder in a folder shared with you for editing
    (which, like everything in that folder, belongs to its owner)."""
    if parent is not None and not permissions.can_add_to_folder(user, parent):
        raise PermissionDenied("you can't add folders there")
    validate_name(name)
    owner = parent.owner if parent is not None else user
    # Its own savepoint, so a name clash (IntegrityError) doesn't poison the
    # caller's transaction.
    with sync_atomic():
        return Folder.objects.create(owner=owner, parent=parent, name=name)


def share(user, target: File | Folder, username: str, role: str) -> Share:
    """Give someone access, or change the access they have."""
    if role not in Share.Role.values:
        raise ValidationError(f"role must be one of {Share.Role.values}")
    _require_owner(user, target)
    other = find_user(username)
    if other.pk == target.owner_id:
        raise ValidationError("that's the owner")
    field = "file" if isinstance(target, File) else "folder"
    with sync_atomic():
        existing, _ = Share.objects.update_or_create(**{field: target, "user": other}, defaults={"role": role})
    return existing


def unshare(user, target: File | Folder, username: str) -> bool:
    """Take someone's access away. Returns False if they didn't have any."""
    _require_owner(user, target)
    other = find_user(username)
    field = "file" if isinstance(target, File) else "folder"
    deleted, _ = Share.objects.filter(**{field: target, "user": other}).delete()
    return bool(deleted)


def shares_of(user, target: File | Folder) -> list[Share]:
    _require_owner(user, target)
    field = "file" if isinstance(target, File) else "folder"
    return list(Share.objects.filter(**{field: target}).select_related("user").order_by("user__username"))


@dataclass
class Entry:
    file: File
    path: str  # as the viewer sees it
    role: str

    def as_dict(self) -> dict:
        return {
            "id": str(self.file.id),
            "path": self.path,
            "kind": self.file.kind,
            "role": self.role,
            "owner": self.file.owner.username,
            "revision": self.file.revision,
        }


def visible_files(user, kinds=(File.Kind.LIST,)) -> list[Entry]:
    """Everything of these kinds this person can open: their own files, then
    what others share with them under Shared/<owner>/. Deleted files are left
    out.

    Lists only by default: the home page and the MCP list_files tool open
    lists, and an imported vault would bury them under thousands of notes.
    """
    own = list(File.objects.filter(owner=user, deleted_at__isnull=True, kind__in=kinds).select_related("owner"))

    direct = {
        s.file_id: s.role for s in Share.objects.filter(user=user, file__isnull=False).exclude(file__owner=user)
    }
    folder_roles = _folder_roles_for(user)
    live = File.objects.filter(deleted_at__isnull=True, kind__in=kinds)
    shared = live.filter(pk__in=direct.keys()) | live.filter(folder_id__in=folder_roles.keys())
    shared = list(shared.exclude(owner=user).select_related("owner").distinct())

    # Every folder path at once, rather than walking parents file by file:
    # an imported vault has hundreds of notes.
    owners = {f.owner_id for f in own} | {f.owner_id for f in shared}
    folders = folder_paths(Folder.objects.filter(owner_id__in=owners))
    entries = [Entry(file=f, path=file_path(f, folders), role=permissions.OWNER) for f in own]
    for f in shared:
        role = permissions.strongest(None, direct.get(f.id), folder_roles.get(f.folder_id))
        entries.append(Entry(file=f, path=f"{SHARED_ROOT}/{f.owner.username}/{file_path(f, folders)}", role=role))

    entries.sort(key=lambda e: (e.path.startswith(SHARED_ROOT + "/"), e.path.lower()))
    return entries


def _folder_roles_for(user) -> dict:
    """Every folder this person gets through a folder share, including
    subfolders, mapped to the strongest role that reaches it."""
    roles: dict = {}
    frontier = {
        s.folder_id: s.role
        for s in Share.objects.filter(user=user, folder__isnull=False).exclude(folder__owner=user)
    }
    # A list shared on its own brings its notes folder (permissions.folder_role).
    list_roles = dict(
        Share.objects.filter(user=user, file__isnull=False, file__deleted_at__isnull=True)
        .exclude(file__owner=user)
        .values_list("file_id", "role")
    )
    for folder_id, list_id in Folder.objects.filter(notes_for_id__in=list_roles.keys()).values_list("id", "notes_for_id"):
        frontier[folder_id] = permissions.strongest(frontier.get(folder_id), list_roles[list_id])
    while frontier:
        nxt: dict = {}
        for folder_id, role in frontier.items():
            if permissions.strongest(roles.get(folder_id), role) == roles.get(folder_id):
                continue
            roles[folder_id] = role
        children = Folder.objects.filter(parent_id__in=frontier.keys()).values_list("id", "parent_id")
        for child_id, parent_id in children:
            nxt[child_id] = permissions.strongest(nxt.get(child_id), roles[parent_id])
        frontier = nxt
    return roles


def _require_owner(user, target):
    if target.owner_id != user.pk:
        raise PermissionDenied("only the owner can share")


def addable_folders(user) -> list[tuple[Folder, str]]:
    """Folders this person can create lists in, with the path they see:
    their own, then folders shared with them for editing."""
    own = [(f, f.path) for f in Folder.objects.filter(owner=user).select_related("parent")]
    edit_ids = [fid for fid, role in _folder_roles_for(user).items() if role == permissions.EDIT]
    shared = [
        (f, f"{SHARED_ROOT}/{f.owner.username}/{f.path}")
        for f in Folder.objects.filter(pk__in=edit_ids).select_related("owner", "parent")
    ]
    return sorted(own, key=lambda p: p[1].lower()) + sorted(shared, key=lambda p: p[1].lower())
