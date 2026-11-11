"""Sharing files and folders with other people, by vJournal username.

- Ad-hoc: share one file with a person, to read or to edit.
- Shared folders: share a folder, and everything inside it (files and
  subfolders, including ones added later) follows.

Only the owner shares. Folders are only for sharing: a new folder is
shared with someone as it's made, or made inside a shared folder. When the
last share on a folder goes, its files move out to the owner's top level,
tagged with the folder's path (apps.files.flatten). What's in a shared
folder shows up as Shared/<owner>/<folder>/..., for the owner too.
"""

from __future__ import annotations

from .syncjournal import sync_atomic

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F

from . import permissions
from .models import File, Folder, Share, validate_name
from .paths import SHARED_ROOT, UnknownUser, display_path, display_paths, find_user, in_share

__all__ = ["SHARED_ROOT", "UnknownUser", "find_user"]


def create_folder(
    user, name: str, *, parent: Folder | None = None, usernames=(), role: str = Share.Role.EDIT
) -> Folder:
    """A shared folder of yours, shared with `usernames` as it's made, or a
    subfolder inside a shared folder: yours, or one shared with you for
    editing (which, like everything in that folder, belongs to its owner).
    A folder nobody shares is refused: tags group your own notes."""
    if parent is not None and not permissions.can_add_to_folder(user, parent):
        raise PermissionDenied("you can't add folders there")
    usernames = [u.strip() for u in usernames if u and u.strip()]
    if parent is not None and not in_share(parent):
        raise ValidationError("Folders are only for sharing, and that folder isn't shared.")
    if parent is None and not usernames:
        raise ValidationError("Folders are only for sharing: say who to share it with. Use tags to group your own notes.")
    validate_name(name)
    owner = parent.owner if parent is not None else user
    # Its own savepoint, so a name clash (IntegrityError) or an unknown
    # username doesn't leave a folder behind or poison the caller's
    # transaction.
    with sync_atomic():
        folder = Folder.objects.create(owner=owner, parent=parent, name=name)
        for username in usernames:
            share(user, folder, username, role)
    return folder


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
    with sync_atomic():
        deleted, _ = Share.objects.filter(**{field: target, "user": other}).delete()
        if deleted and isinstance(target, Folder) and not in_share(target):
            from .flatten import flatten

            flatten(target, author=user)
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
    list_roles = {}
    if File.Kind.NOTE in kinds:
        # Notes on the items of lists they hold, wherever those notes are.
        lists = File.objects.filter(kind=File.Kind.LIST, deleted_at__isnull=True).exclude(owner=user)
        reachable = lists.filter(pk__in=direct.keys()) | lists.filter(folder_id__in=folder_roles.keys())
        list_roles = {
            lst.pk: permissions.strongest(None, direct.get(lst.pk), folder_roles.get(lst.folder_id))
            for lst in reachable.distinct()
        }
        shared = shared | live.filter(item_list_id__in=list_roles.keys(), owner=F("item_list__owner"))
    shared = list(shared.exclude(owner=user).select_related("owner").distinct())

    # Every path at once, rather than walking parents file by file: an
    # imported vault has hundreds of notes.
    paths = display_paths(user, own + shared)
    entries = [Entry(file=f, path=paths[f.pk], role=permissions.OWNER) for f in own]
    for f in shared:
        role = permissions.strongest(
            None, direct.get(f.id), folder_roles.get(f.folder_id), list_roles.get(f.item_list_id)
        )
        entries.append(Entry(file=f, path=paths[f.pk], role=role))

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
    """Folders this person can create files in, with the path they see:
    their own shared folders, then folders shared with them for editing."""
    own = [
        (f, display_path(user, f))
        for f in Folder.objects.filter(owner=user).select_related("parent", "owner")
        if in_share(f)
    ]
    edit_ids = [fid for fid, role in _folder_roles_for(user).items() if role == permissions.EDIT]
    shared = [
        (f, display_path(user, f))
        for f in Folder.objects.filter(pk__in=edit_ids).select_related("owner", "parent")
        if in_share(f)  # not a shared list's item-notes folder
    ]
    return sorted(own, key=lambda p: p[1].lower()) + sorted(shared, key=lambda p: p[1].lower())
