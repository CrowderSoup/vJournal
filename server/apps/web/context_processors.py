"""What every signed-in page's frame needs (vSuite Frame Design): the
sidebar's places, and its Pinned, Recent and Shared sections. The sidebar
is pinned beside the page on a wide screen and is the Browse sheet on a
phone. Computed only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from apps.files import collections, permissions, pins, sharing
from apps.files.models import File, NoteMeta
from apps.files.notes import note_title
from apps.files.paths import SHARED_ROOT
from apps.files.syncjournal import list_titles
from apps.web.titles import display_title, is_hidden

# Recent notes and lists, and what's shared, in the sidebar. Twelve rows a
# section is as much as a phone's Browse sheet shows without becoming a long
# list.
SIDEBAR_CAP = 12


# In the session after a delete, until the next page shows its Undo.
JUST_DELETED = "just_deleted"


@dataclass
class NavItem:
    name: str
    url: str
    count: int | str = ""
    meta: str = ""
    current: bool = False
    kind: str = File.Kind.NOTE
    icon: str = ""
    colour: str = ""


def _shared(entry: sharing.Entry) -> bool:
    """On the Shared tab: anything under Shared/, yours too, as the app has it."""
    return entry.path == SHARED_ROOT or entry.path.startswith(SHARED_ROOT + "/")


def _url(entry: sharing.Entry) -> str:
    return f"/l/{entry.file.id}/" if entry.file.kind == File.Kind.LIST else f"/n/{entry.file.id}/"


class Shell:
    def __init__(self, request):
        self.request = request
        self.user = request.user

    @cached_property
    def just_deleted(self) -> dict | None:
        """The note or list just deleted, once, for its Undo."""
        return self.request.session.pop(JUST_DELETED, None)

    @cached_property
    def _shared_visible(self) -> list[sharing.Entry]:
        """What's under Shared/ (others' files, and yours in shared
        folders). Not the rest of your vault: an imported one is thousands
        of notes, and this runs on every page."""
        return sharing.visible_files(self.user, kinds=(File.Kind.LIST, File.Kind.NOTE), shared_only=True)

    @cached_property
    def _own_recent(self) -> list[sharing.Entry]:
        """Your newest notes and lists, one more than the sidebar shows (so
        it knows whether there's more). A list in a shared folder, or shared
        with you, is under Shared."""
        return sharing.newest_own(
            self.user,
            (File.Kind.NOTE, File.Kind.LIST),
            SIDEBAR_CAP + 1,
            keep=lambda e: not is_hidden(e.path) and not _shared(e),
        )

    @cached_property
    def _shared_files(self) -> list[sharing.Entry]:
        return [e for e in self._shared_visible if not is_hidden(e.path) and _shared(e)]

    def _items(self, entries: list[sharing.Entry]) -> list[NavItem]:
        """The newest twelve, with notes by their title."""
        shown = _recent(entries)[:SIDEBAR_CAP]
        note_ids = [e.file.id for e in shown if e.file.kind == File.Kind.NOTE]
        titles = {}
        if note_ids:
            titles = dict(NoteMeta.objects.filter(file_id__in=note_ids).values_list("file_id", "frontmatter"))
        lists = list_titles(e.file for e in shown if e.file.kind == File.Kind.LIST)
        items = []
        for entry in shown:
            url = _url(entry)
            if entry.file.kind == File.Kind.LIST:
                name = lists[entry.file.id]
            else:
                name = display_title(entry.path, note_title(entry.file, titles.get(entry.file.id) or {}))
            theirs = entry.file.owner_id != self.user.pk
            items.append(
                NavItem(
                    name=name,
                    url=url,
                    meta=entry.file.owner.username if theirs else "",
                    current=self.request.path in (url, url + "markdown"),
                    kind=entry.file.kind,
                )
            )
        return items

    @property
    def places(self) -> list[NavItem]:
        """Where you go, at the top of the sidebar. Someone who keeps only
        lists gets Home and Lists, as the rest of the notes are left off."""
        path = self.request.path
        places = [NavItem("Home", "/", icon="home", current=path == "/")]
        if self.has_notes:
            places.append(NavItem("Today", "/today", icon="calendar", current=path == "/today"))
            places.append(NavItem("Notes", "/notes/", icon="note", current=path == "/notes/"))
        places.append(NavItem("Lists", "/lists/", icon="list", current=path == "/lists/"))
        if self.has_notes:
            places.append(NavItem("Tags", "/tags/", icon="hash", current=path == "/tags/"))
        return places

    @cached_property
    def collections(self) -> list[NavItem]:
        """Active collections (owned and shared with you), with item counts."""
        entries = self._collection_entries
        if not entries:
            return []
        counts = collections.collection_counts(self.user, entries)
        items = []
        for entry in entries:
            coll = entry.collection
            url = f"/c/{coll.id}/"
            theirs = coll.owner_id != self.user.pk
            cnt = counts.get(coll.pk, 0)
            items.append(
                NavItem(
                    name=coll.name,
                    url=url,
                    count=cnt if cnt else "",
                    meta=coll.owner.username if theirs else "",
                    current=self.request.path == url,
                    colour=coll.colour,
                )
            )
        return items

    @cached_property
    def inbox(self) -> NavItem | None:
        """The Inbox, first in Collections, once you have a collection of
        your own: what isn't filed in one yet (vTodo #609)."""
        principal = permissions._principal(self.user)
        if not any(e.collection.owner_id == principal.pk for e in self._collection_entries):
            return None
        count = collections.unfiled_count(self.user)
        return NavItem(
            name="Inbox",
            url="/inbox/",
            count=count if count else "",
            current=self.request.path == "/inbox/",
            icon="inbox",
        )

    @cached_property
    def _collection_entries(self):
        return collections.visible_collections(self.user, include_archived=False)

    @cached_property
    def pinned(self) -> list[NavItem]:
        """Home's pins, in their order. Today's note is a place already."""
        items = []
        for pin in pins.resolve(self.user):
            if pin.kind == pins.TODAY:
                continue
            url = f"/l/{pin.file.id}/" if pin.kind == File.Kind.LIST else f"/n/{pin.file.id}/"
            name = pin.title if pin.kind == File.Kind.LIST else display_title(pin.file.name, pin.title)
            items.append(NavItem(name=name, url=url, kind=pin.kind, current=self.request.path in (url, url + "markdown")))
        return items

    @cached_property
    def recent(self) -> list[NavItem]:
        """Your notes and lists together, newest change first."""
        return self._items(self._own_recent)

    @cached_property
    def recent_more(self) -> bool:
        return len(self._own_recent) > SIDEBAR_CAP

    @cached_property
    def shared(self) -> list[NavItem]:
        return self._items(self._shared_files)

    @cached_property
    def shared_more(self) -> bool:
        return len(self._shared_files) > SIDEBAR_CAP

    @property
    def apps(self) -> list[dict]:
        """The app switcher by the logo: vJournal, and vTodo when it has an
        address (VTODO_URL). vHub joins when there is one."""
        from django.conf import settings

        apps = [{"name": "vJournal", "url": "/", "current": True}]
        if settings.VTODO_URL.strip("/"):
            apps.append({"name": "vTodo", "url": settings.VTODO_URL, "current": False})
        return apps

    @cached_property
    def has_notes(self) -> bool:
        """Any note to open, yours or shared ("_" ones are left out). A
        question for the database, not a read of every note."""
        own = File.objects.filter(owner=self.user, kind=File.Kind.NOTE, deleted_at__isnull=True)
        if own.exclude(name__startswith="_").exists():
            return True
        return any(e.file.kind == File.Kind.NOTE and not is_hidden(e.path) for e in self._shared_visible)


def _recent(entries: list[sharing.Entry]) -> list[sharing.Entry]:
    """Newest edit first. Opening a note doesn't count, only a saved change."""
    return sorted(entries, key=lambda entry: entry.file.updated_at, reverse=True)


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"shell": Shell(request)}
