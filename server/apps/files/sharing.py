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

from contextvars import ContextVar
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Q

from . import permissions
from .models import Collection, File, Folder, Link, Share, Tag, validate_name
from .paths import SHARED_ROOT, UnknownUser, display_paths, find_user, in_share, shared_folder_paths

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


def _share_field(target: File | Folder | Collection) -> str:
    if isinstance(target, File):
        return "file"
    if isinstance(target, Folder):
        return "folder"
    if isinstance(target, Collection):
        return "collection"
    raise ValidationError("can only share a file, folder, or collection")


def share(user, target: File | Folder | Collection, username: str, role: str) -> Share:
    """Give someone access, or change the access they have."""
    if role not in Share.Role.values:
        raise ValidationError(f"role must be one of {Share.Role.values}")
    _require_owner(user, target)
    other = find_user(username)
    if other.pk == target.owner_id:
        raise ValidationError("that's the owner")
    field = _share_field(target)
    with sync_atomic():
        existing, _ = Share.objects.update_or_create(**{field: target, "user": other}, defaults={"role": role})
    return existing


def unshare(user, target: File | Folder | Collection, username: str) -> bool:
    """Take someone's access away. Returns False if they didn't have any."""
    _require_owner(user, target)
    other = find_user(username)
    field = _share_field(target)
    with sync_atomic():
        deleted, _ = Share.objects.filter(**{field: target, "user": other}).delete()
        if deleted and isinstance(target, Folder) and not in_share(target):
            from .flatten import flatten

            flatten(target, author=user)
    return bool(deleted)


def shares_of(user, target: File | Folder | Collection) -> list[Share]:
    _require_owner(user, target)
    field = _share_field(target)
    return list(Share.objects.filter(**{field: target}).select_related("user").order_by("user__username"))


def people_with(user, file: File) -> list[str]:
    """Usernames of everyone the owner shares this file with, on its own or
    through a folder it's in."""
    found = {s.user.username for s in shares_of(user, file)}
    folder = file.folder
    while folder is not None:
        found |= {s.user.username for s in shares_of(user, folder)}
        folder = folder.parent
    return sorted(found)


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


# visible_files' answers for the request being served (RequestMemoMiddleware):
# a note page, its related notes and search each ask more than once, and with
# an imported vault every answer is thousands of rows. None outside a request.
_memo: ContextVar[dict | None] = ContextVar("vjournal_visible_files", default=None)


def visible_files(user, kinds=(File.Kind.LIST,), *, shared_only: bool = False) -> list[Entry]:
    """_visible_files, read once per request."""
    memo = _memo.get()
    if memo is None or getattr(user, "pk", None) is None:
        return _visible_files(user, kinds, shared_only=shared_only)
    wanted = set(kinds)
    key = (user.pk, tuple(sorted(wanted)), shared_only)
    if key not in memo:
        # Notes alone, after notes and files were read: the same rows, fewer.
        wider = next(
            (k for k in memo if k[0] == user.pk and k[2] == shared_only and wanted <= set(k[1])),
            None,
        )
        if wider is not None:
            memo[key] = [e for e in memo[wider] if e.file.kind in wanted]
        else:
            memo[key] = _visible_files(user, kinds, shared_only=shared_only)
    return list(memo[key])


def forget_visible_files(*args, **kwargs) -> None:
    """A signal receiver: a file, folder or share changed, so read again."""
    memo = _memo.get()
    if memo is not None:
        memo.clear()


class RequestMemoMiddleware:
    """Lets a GET or HEAD request read visible_files once. Writes (POST and
    the rest) always read afresh, since a bulk update doesn't send the save
    signals that clear the memo."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in ("GET", "HEAD"):
            return self.get_response(request)
        token = _memo.set({})
        try:
            return self.get_response(request)
        finally:
            _memo.reset(token)


def _visible_files(user, kinds=(File.Kind.LIST,), *, shared_only: bool = False) -> list[Entry]:
    """Everything of these kinds this person can open: their own files, then
    what others share with them under Shared/<owner>/. Deleted files are left
    out.

    Lists only by default: the home page and the MCP list_files tool open
    lists, and an imported vault would bury them under thousands of notes.

    shared_only: just what's under Shared/, which is what others share and
    your own files in shared folders. The sidebar's Shared section wants
    that, without reading the rest of an imported vault on every page.
    """
    own_files = File.objects.filter(owner=user, deleted_at__isnull=True, kind__in=kinds).select_related("owner")
    if shared_only:
        in_shares = shared_folder_paths(user, Folder.objects.filter(owner=user))
        own_files = own_files.filter(folder_id__in=in_shares.keys())
    own = list(own_files)

    direct: dict = {}
    folder_frontier: dict = {}
    coll_shares: list[tuple] = []
    for file_id, file_owner, folder_id, folder_owner, coll_owner, coll_tag, role in (
        Share.objects.filter(user=user).values_list(
            "file_id",
            "file__owner_id",
            "folder_id",
            "folder__owner_id",
            "collection__owner_id",
            "collection__tag_key",
            "role",
        )
    ):
        if file_id is not None and file_owner != user.pk:
            direct[file_id] = role
        elif folder_id is not None and folder_owner != user.pk:
            folder_frontier[folder_id] = role
        elif coll_owner is not None and coll_owner != user.pk:
            coll_shares.append((coll_owner, coll_tag, role))

    folder_roles = _folder_roles_from(folder_frontier)
    collection_roles = _collection_file_roles(coll_shares, kinds)
    live = File.objects.filter(deleted_at__isnull=True, kind__in=kinds)
    shared = (
        live.filter(pk__in=direct.keys())
        | live.filter(folder_id__in=folder_roles.keys())
        | live.filter(pk__in=collection_roles.keys())
    )
    list_roles = {}
    if File.Kind.NOTE in kinds:
        # Notes on the items of lists they hold, wherever those notes are.
        list_coll_roles = (
            collection_roles
            if File.Kind.LIST in kinds
            else _collection_file_roles(coll_shares, (File.Kind.LIST,))
        )
        lists = File.objects.filter(kind=File.Kind.LIST, deleted_at__isnull=True).exclude(owner=user)
        reachable = (
            lists.filter(pk__in=direct.keys())
            | lists.filter(folder_id__in=folder_roles.keys())
            | lists.filter(pk__in=list_coll_roles.keys())
        )
        list_roles = {
            lst.pk: permissions.strongest(
                None, direct.get(lst.pk), folder_roles.get(lst.folder_id), list_coll_roles.get(lst.pk)
            )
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
            None,
            direct.get(f.id),
            folder_roles.get(f.folder_id),
            collection_roles.get(f.id),
            list_roles.get(f.item_list_id),
        )
        entries.append(Entry(file=f, path=paths[f.pk], role=role))

    entries.sort(key=lambda e: (e.path.startswith(SHARED_ROOT + "/"), e.path.lower()))
    return entries


def newest_own(user, kinds, limit: int, *, keep=lambda entry: True) -> list[Entry]:
    """Your own files of these kinds, newest change first, that `keep`
    allows: at most `limit` of them. Read newest first, a page at a time, so
    an imported vault isn't read whole to show the first few."""
    found: list[Entry] = []
    files = File.objects.filter(owner=user, deleted_at__isnull=True, kind__in=kinds).select_related("owner")
    page, start = max(limit * 2, 25), 0
    while len(found) < limit:
        batch = list(files.order_by("-updated_at", "pk")[start : start + page])
        if not batch:
            break
        paths = display_paths(user, batch)
        for f in batch:
            entry = Entry(file=f, path=paths[f.pk], role=permissions.OWNER)
            if keep(entry):
                found.append(entry)
                if len(found) == limit:
                    break
        start += page
    return found


def _collection_file_roles(coll_shares: list[tuple], kinds) -> dict:
    """Every live file of another owner this person reaches through a shared
    collection, mapped to the strongest role any matching collection gives."""
    if not coll_shares:
        return {}
    roles: dict = {}
    want_attachments = File.Kind.ATTACHMENT in kinds
    tag_kinds = set(kinds) | ({File.Kind.NOTE} if want_attachments else set())
    q = Q()
    for owner_id, tag_key, _ in coll_shares:
        q |= Q(file__owner_id=owner_id) & (Q(key=tag_key) | Q(key__startswith=tag_key + "/"))
    by_owner: dict = {}
    for owner_id, tag_key, role in coll_shares:
        by_owner.setdefault(owner_id, []).append((tag_key, tag_key + "/", role))

    note_roles: dict = {}
    for file_id, owner_id, kind, key in (
        Tag.objects.filter(q, file__deleted_at__isnull=True, file__kind__in=tag_kinds)
        .values_list("file_id", "file__owner_id", "file__kind", "key")
    ):
        for tag_key, prefix, role in by_owner.get(owner_id, ()):
            if key == tag_key or key.startswith(prefix):
                if kind in kinds:
                    roles[file_id] = permissions.strongest(roles.get(file_id), role)
                if kind == File.Kind.NOTE:
                    note_roles[file_id] = permissions.strongest(note_roles.get(file_id), role)

    if want_attachments and note_roles:
        for target_id, source_id in (
            Link.objects.filter(
                source_id__in=note_roles.keys(),
                embed=True,
                target__kind=File.Kind.ATTACHMENT,
                target__deleted_at__isnull=True,
                target__owner_id=F("source__owner_id"),
            ).values_list("target_id", "source_id")
        ):
            roles[target_id] = permissions.strongest(roles.get(target_id), note_roles[source_id])
    return roles


def _folder_roles_for(user) -> dict:
    """Every folder this person gets through a folder share, including
    subfolders, mapped to the strongest role that reaches it."""
    frontier = {
        s.folder_id: s.role
        for s in Share.objects.filter(user=user, folder__isnull=False).exclude(folder__owner=user)
    }
    return _folder_roles_from(frontier)


def _folder_roles_from(frontier: dict) -> dict:
    roles: dict = {}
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
    edit_ids = [fid for fid, role in _folder_roles_for(user).items() if role == permissions.EDIT]
    own_folders = list(Folder.objects.filter(owner=user))
    their_folders = list(Folder.objects.filter(pk__in=edit_ids))
    paths = shared_folder_paths(user, own_folders + their_folders)
    own = [(f, paths[f.pk]) for f in own_folders if f.pk in paths]
    shared = [(f, paths[f.pk]) for f in their_folders if f.pk in paths]
    return sorted(own, key=lambda p: p[1].lower()) + sorted(shared, key=lambda p: p[1].lower())
