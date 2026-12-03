"""Who can read and edit what.

Everything that touches a file asks here: the web UI, the API, and the MCP
tools. A person's role on a file is the strongest of:

- owner, if it's theirs;
- a share on the file itself;
- a share on its folder or any folder above it;
- a share on a collection of its owner's whose tag matches one of the file's
  tags (or, for an attachment, a tag on one of its owner's live notes that
  embeds it);
- for a note on a list item (File.item_list: its frontmatter names one of
  its owner's lists), the role on that list, however it's held. A note
  attached to a shared list's item opens for everyone the list is shared
  with, as they hold the list.

Roles are worked out on every request, so removing a share takes effect
immediately.

An agent (a sub-account, apps/users/agents.py) holds its parent's roles,
except that it's never an owner: where its parent owns a file or folder, the
agent can edit it. Owner-only actions (sharing, moving, deleting, restoring)
compare the owner with the user itself, so they refuse an agent.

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


def _principal(user):
    """Who an agent acts for; anyone else is themselves."""
    return user.parent if getattr(user, "is_agent", False) else user


def _cap(user, role):
    """An agent's role is its parent's, short of owner."""
    if role == OWNER and getattr(user, "is_agent", False):
        return EDIT
    return role


def folder_role(user, folder) -> str | None:
    if folder is None or not user.is_authenticated:
        return None
    return _cap(user, _folder_role(_principal(user), folder))


def _folder_role(user, folder) -> str | None:
    if folder.owner_id == user.pk:
        return OWNER
    from .models import Share

    chain = ancestors(folder)
    roles = Share.objects.filter(user=user, folder__in=chain).values_list("role", flat=True)
    return strongest(None, *roles)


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
    return _cap(user, _grant_role(_principal(user), file))


def collection_role(user, collection) -> str | None:
    if collection is None or not user.is_authenticated:
        return None
    return _cap(user, _collection_role(_principal(user), collection))


def _collection_role(user, collection) -> str | None:
    if collection.owner_id == user.pk:
        return OWNER
    from .models import Share

    return Share.objects.filter(user=user, collection=collection).values_list("role", flat=True).first()


def _file_collection_role(user, file) -> str | None:
    """Role granted through any of the file owner's shared collections whose
    tag matches the file's tags (or, for an attachment, the tags of an owner's
    live note that embeds it)."""
    from .models import File, Link, Share, Tag

    shares = list(
        Share.objects.filter(user=user, collection__owner_id=file.owner_id).values_list(
            "collection__tag_key", "role"
        )
    )
    if not shares:
        return None
    keys = set(Tag.objects.filter(file=file).values_list("key", flat=True))
    if file.kind == File.Kind.ATTACHMENT:
        embedder_ids = Link.objects.filter(
            target=file,
            embed=True,
            source__owner_id=file.owner_id,
            source__kind=File.Kind.NOTE,
            source__deleted_at__isnull=True,
        ).values_list("source_id", flat=True)
        keys.update(Tag.objects.filter(file_id__in=embedder_ids).values_list("key", flat=True))
    if not keys:
        return None
    best = None
    for tag_key, role in shares:
        prefix = tag_key + "/"
        if any(k == tag_key or k.startswith(prefix) for k in keys):
            best = strongest(best, role)
    return best


def _grant_role(user, file) -> str | None:
    if file.owner_id == user.pk:
        return OWNER
    from .models import Share

    direct = Share.objects.filter(user=user, file=file).values_list("role", flat=True)
    inherited = _folder_role(user, file.folder) if file.folder_id else None
    from_collection = _file_collection_role(user, file)
    return strongest(None, inherited, from_collection, item_list_role(user, file), *direct)


def item_list_role(user, file) -> str | None:
    """For a note on a list item: the role on the list. Only a list of the
    note's own owner counts, so naming someone else's list shares nothing."""
    if file.item_list_id is None:
        return None
    from .models import File

    lst = File.objects.filter(pk=file.item_list_id, owner_id=file.owner_id, kind=File.Kind.LIST).first()
    return file_role(user, lst) if lst is not None else None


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
