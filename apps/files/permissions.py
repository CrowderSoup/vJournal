"""Who can read and edit what.

Everything that touches a file asks here: the web UI, the API, and the MCP
tools. A person's role on a file is the strongest of:

- owner, if it's theirs;
- a share on the file itself;
- a share on its folder or any folder above it;
- a share on a list, for that list's notes folder and everything in it
  (the folder vJournal made for the list's item notes; see
  Folder.notes_for). A note attached to a shared list's item opens for
  everyone the list is shared with, as they hold the list.

Roles are worked out on every request, so removing a share takes effect
immediately.

A deleted list is invisible. Nobody can read or edit it, including the
owner, until they restore it.
"""

from __future__ import annotations

OWNER = "owner"
EDIT = "edit"
READ = "read"
_RANK = {None: 0, READ: 1, EDIT: 2, OWNER: 3}


def strongest(*roles):
    return max(roles, key=lambda role: _RANK[role])


def folder_role(user, folder) -> str | None:
    if folder is None or not user.is_authenticated:
        return None
    if folder.owner_id == user.pk:
        return OWNER
    from .models import Share

    chain = ancestors(folder)
    roles = Share.objects.filter(user=user, folder__in=chain).values_list("role", flat=True)
    # The folder, or one above it, holds a list's notes, and that list is
    # shared with them directly. (A list shared through its folder already
    # covers its notes folder, which sits beside it.)
    via_list = Share.objects.filter(
        user=user, file__notes_folders__in=chain, file__deleted_at__isnull=True
    ).values_list("role", flat=True)
    return strongest(None, *roles, *via_list)


def file_role(user, file) -> str | None:
    if file.deleted_at is not None:
        return None
    return grant_role(user, file)


def grant_role(user, file) -> str | None:
    """The role this person holds, even when the list is deleted.

    file_role hides deleted lists. Restore uses this to refuse an editor
    and report not-found to everyone else.
    """
    if not user.is_authenticated:
        return None
    if file.owner_id == user.pk:
        return OWNER
    from .models import Share

    direct = Share.objects.filter(user=user, file=file).values_list("role", flat=True)
    inherited = folder_role(user, file.folder) if file.folder_id else None
    return strongest(None, inherited, *direct)


def can_read(user, file) -> bool:
    return file_role(user, file) is not None


def can_edit(user, file) -> bool:
    return file_role(user, file) in (EDIT, OWNER)


def can_add_to_folder(user, folder) -> bool:
    """Create files or folders inside it. The new file belongs to the folder's owner."""
    return folder_role(user, folder) in (EDIT, OWNER)


def ancestors(folder) -> list:
    """The folder and every folder above it."""
    chain = []
    while folder is not None:
        chain.append(folder)
        folder = folder.parent
    return chain
