"""Turn what a person or an agent typed into a file or folder, and back.

Folders are only for sharing. A person sees:

- `Groceries` (or `Groceries.list`, `Plan.md`): one of their own files.
  Names are unique per person, so a name is enough.
- `Shared/aaron/Household/Groceries`: something in a folder aaron shares,
  starting at the outermost shared folder. The owner sees their own shared
  folders there too, under Shared/<their name>/.
- `Shared/aaron/Groceries`: a file aaron shares on its own.

`Notes/Plan` and `Lists/Groceries`, the native app's names, work too.
The `.list` and `.md` suffixes are optional. A deleted list is not found,
including for its owner; restoring one uses resolve_deleted_file. Anything
the person can't read is reported as not found, so a path never reveals
that someone else's file exists.
"""

from __future__ import annotations

import re
import unicodedata
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError

from . import permissions
from .models import File, Folder, Share

SHARED_ROOT = "Shared"
NOTES_ROOT = "Notes"
LISTS_ROOT = "Lists"


class PathNotFound(LookupError):
    def __init__(self, ref: str):
        super().__init__(f"nothing at {ref!r} that you can open")
        self.ref = ref


class UnknownUser(LookupError):
    def __init__(self, username: str):
        super().__init__(f"no vJournal user named {username!r} (they need to sign in once first)")
        self.username = username


def find_user(username: str):
    User = get_user_model()
    try:
        # Agents act through their parent's access; nothing is shared with one.
        return User.objects.get(username__iexact=(username or "").strip(), kind=User.KIND_HUMAN)
    except User.DoesNotExist:
        raise UnknownUser(username) from None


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
    """None or "" means the top level of your own files."""
    if not (ref or "").strip(" /"):
        return None
    target = resolve(user, ref)
    if not isinstance(target, Folder):
        raise PathNotFound(ref)
    return target


def display_path(user, target: File | Folder) -> str:
    """The path as this person sees it."""
    if isinstance(target, Folder):
        chain = permissions.ancestors(target)
        shared = shared_part(chain, _shared_ids(chain))
        # A folder nobody shares only exists while it's being emptied
        # (apps.files.flatten): name it from the top.
        return "/".join([SHARED_ROOT, target.owner.username, *(shared or target.path.split("/"))])
    chain = permissions.ancestors(target.folder)
    return view_path(
        target, target.owner.username, own=target.owner_id == user.pk, shared=shared_part(chain, _shared_ids(chain))
    )


def display_paths(user, files) -> dict:
    """{file id: path as this person sees it}, for many files at once."""
    files = list(files)
    owners = {f.owner_id for f in files}
    folders = {f.pk: f for f in Folder.objects.filter(owner_id__in=owners)} if owners else {}
    shared_ids = set(Share.objects.filter(folder_id__in=folders.keys()).values_list("folder_id", flat=True))
    parts: dict = {}

    def part(folder_id):
        if folder_id not in parts:
            chain, current = [], folder_id
            while current is not None:
                chain.append(folders[current])
                current = folders[current].parent_id
            parts[folder_id] = shared_part(chain, shared_ids)
        return parts[folder_id]

    return {
        f.pk: view_path(
            f, f.owner.username, own=f.owner_id == user.pk, shared=part(f.folder_id) if f.folder_id else None
        )
        for f in files
    }


def shared_folder_paths(user, folders) -> dict:
    """{folder id: path as this person sees it} for the folders that are in
    a share, theirs or another's; the rest are left out. Like display_path
    and in_share for each folder, in two queries rather than a few per
    folder."""
    folders = list(folders)
    owners = {f.owner_id for f in folders}
    if not owners:
        return {}
    every = {f.pk: f for f in Folder.objects.filter(owner_id__in=owners).select_related("owner")}
    shared_ids = set(Share.objects.filter(folder_id__in=every.keys()).values_list("folder_id", flat=True))
    found = {}
    for folder in folders:
        chain, current = [], folder.pk
        while current is not None:
            chain.append(every[current])
            current = every[current].parent_id
        shared = shared_part(chain, shared_ids)
        if shared is not None:
            found[folder.pk] = "/".join([SHARED_ROOT, every[folder.pk].owner.username, *shared])
    return found


def in_share(folder: Folder | None) -> bool:
    """Whether the folder, or one above it, is shared with anyone."""
    if folder is None:
        return False
    return Share.objects.filter(folder__in=permissions.ancestors(folder)).exists()


# --- the native app's layout ------------------------------------------------------
#
# What the sync API calls a file, which is also where the native app keeps
# it on disk:
#
#   Notes/<name>                  your notes and files (images, PDFs)
#   Lists/<name>.list             your lists
#   Shared/<owner>/<folders>/<name>  anything in a shared folder, yours too
#   Shared/<owner>/<name>         a file shared with you on its own
#
# The web and MCP paths are the same without Notes/ and Lists/: your own
# files go by their names.
#
# Folders only exist for sharing. A folder is "shared" when it has a Share
# row; the path starts at the outermost shared folder above the file.


def shared_part(chain: list[Folder], shared_ids) -> list[str] | None:
    """The folder names from the outermost shared folder in `chain` (the
    file's folder first, then its parents) down to the file's own folder,
    or None if none of them is shared."""
    for i in range(len(chain) - 1, -1, -1):
        if chain[i].pk in shared_ids:
            return [folder.name for folder in reversed(chain[: i + 1])]
    return None


def layout_path(file: File, owner_name: str, *, own: bool, shared: list[str] | None) -> str:
    if own and not shared:
        return f"{LISTS_ROOT if file.kind == File.Kind.LIST else NOTES_ROOT}/{file.name}"
    return view_path(file, owner_name, own=own, shared=shared)


def view_path(file: File, owner_name: str, *, own: bool, shared: list[str] | None) -> str:
    if shared:
        return "/".join([SHARED_ROOT, owner_name, *shared, file.name])
    if own:
        return file.name
    return f"{SHARED_ROOT}/{owner_name}/{file.name}"


def sync_path(user, file: File) -> str:
    """Where `user` sees `file` in the native app's layout."""
    chain = permissions.ancestors(file.folder)
    return layout_path(
        file, file.owner.username, own=file.owner_id == user.pk, shared=shared_part(chain, _shared_ids(chain))
    )


def shared_root(owner, name: str) -> Folder | None:
    """The owner's shared folder that `Shared/<owner>/<name>` names: one
    with a share and no shared folder above it."""
    wanted = names_key(name)
    for folder in Folder.objects.filter(owner=owner, shares__isnull=False).distinct():
        if names_key(folder.name) != wanted:
            continue
        parent, covered = folder.parent, False
        while parent is not None and not covered:
            covered = parent.shares.exists()
            parent = parent.parent
        if not covered:
            return folder
    return None


def shared_folder(user, owner, names: list[str]) -> Folder:
    """The folder `Shared/<owner>/<names>` names, for adding a file to.
    Missing subfolders inside the shared folder are made. Raises
    ValidationError when the owner is `user` and they have no such shared
    folder, and PermissionDenied when `user` can't add files there,
    whether or not the folder exists."""
    own = owner.pk == user.pk
    folder = shared_root(owner, names[0])
    if folder is None:
        if own:
            raise ValidationError(f"You have no shared folder named {names[0]!r}.")
        raise PermissionDenied
    for name in names[1:]:
        existing = next(
            (f for f in Folder.objects.filter(owner=owner, parent=folder) if names_key(f.name) == names_key(name)),
            None,
        )
        if existing is None:
            if not own and not permissions.can_add_to_folder(user, folder):
                raise PermissionDenied
            existing = Folder.objects.create(owner=owner, parent=folder, name=name)
        folder = existing
    if not own and not permissions.can_add_to_folder(user, folder):
        raise PermissionDenied
    return folder


def place(user, path: str) -> tuple:
    """(owner, folder, name) for a new or moved file at `path`, as a person
    or an agent wrote it: a name for one of your own, or a path inside a
    shared folder. A path into a folder that isn't shared is refused, with
    the tag to use instead."""
    path = (path or "").replace("\\", "/")
    parts = [p.strip() for p in path.split("/") if p.strip()]
    if not parts or path.rstrip().endswith("/"):
        raise ValidationError("Give it a name.")
    if parts[0] == SHARED_ROOT:
        if len(parts) < 4:
            raise ValidationError(
                f"Under {SHARED_ROOT}/, new files go inside a shared folder: {SHARED_ROOT}/<owner>/<folder>/<name>."
            )
        try:
            owner = find_user(parts[1])
        except UnknownUser:
            raise PermissionDenied from None
        return owner, shared_folder(user, owner, parts[2:-1]), parts[-1]
    if parts[0] in (NOTES_ROOT, LISTS_ROOT) and len(parts) == 2:
        parts = parts[1:]
    if len(parts) > 1:
        tag = folder_tag(parts[:-1])
        hint = f" and tag it #{tag}" if tag else ""
        raise ValidationError(
            f"Folders are only for sharing. Name it {parts[-1]!r}{hint} instead, "
            f"or put it in a shared folder under {SHARED_ROOT}/."
        )
    return user, None, parts[0]


def folder_tag(names: list[str]) -> str | None:
    """The nested tag a folder path becomes when its files leave it:
    "Blog Posts/Posts" is blog-posts/posts. A folder name that's only
    digits (Daily/2026) is left out, since a tag can't be all digits."""
    segments = []
    for name in names:
        slug = re.sub(r"[^\w-]", "", unicodedata.normalize("NFC", name).lower().replace(" ", "-"))
        slug = re.sub(r"-{2,}", "-", slug).strip("-")
        if slug and not slug.isdigit():
            segments.append(slug)
    return "/".join(segments) or None


def names_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).lower()


def _shared_ids(chain: list[Folder]) -> set:
    return set(Share.objects.filter(folder__in=chain).values_list("folder_id", flat=True)) if chain else set()


def _by_name(owner, name: str, *, deleted_only: bool = False) -> File | None:
    """The owner's file with this name (.list or .md optional), wherever it is."""
    files = File.objects.select_related("folder", "owner").filter(owner=owner)
    if deleted_only:
        # Several deleted lists can share a name. The newest is the one to restore.
        files = files.filter(deleted_at__isnull=False).order_by("-deleted_at")
    else:
        files = files.filter(deleted_at__isnull=True)
    for candidate in (name, f"{name}.list", f"{name}.md"):
        wanted = names_key(candidate)
        found = next((f for f in files.filter(name__iexact=candidate) if names_key(f.name) == wanted), None)
        if found is not None:
            return found
    return None


def _child(owner, parent: Folder | None, name: str) -> Folder | None:
    wanted = names_key(name)
    return next(
        (f for f in Folder.objects.filter(owner=owner, parent=parent) if names_key(f.name) == wanted), None
    )


def _resolve_path(user, ref: str, *, deleted_only: bool = False) -> File | Folder | None:
    parts = [p for p in ref.strip("/").split("/") if p]
    if not parts:
        return None
    if parts[0] == SHARED_ROOT and len(parts) >= 3:
        try:
            owner = find_user(parts[1])
        except UnknownUser:
            return None
        parts = parts[2:]
        if len(parts) == 1:
            # A file shared on its own, or a shared folder.
            found = _by_name(owner, parts[0], deleted_only=deleted_only)
            if found is not None or deleted_only:
                return found
            return shared_root(owner, parts[0])
        folder = shared_root(owner, parts[0])
        for name in parts[1:-1]:
            if folder is None:
                return None
            folder = _child(owner, folder, name)
        if folder is None:
            return None
        found = _by_name(owner, parts[-1], deleted_only=deleted_only)
        if found is not None and found.folder_id == folder.pk:
            return found
        return None if deleted_only else _child(owner, folder, parts[-1])

    if len(parts) == 2 and parts[0] in (NOTES_ROOT, LISTS_ROOT):
        parts = parts[1:]
    if len(parts) != 1:
        return None
    return _by_name(user, parts[0], deleted_only=deleted_only)


def _can_see(user, target) -> bool:
    if isinstance(target, File):
        return permissions.can_read(user, target)
    return permissions.folder_role(user, target) is not None
