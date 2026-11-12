"""What every signed-in page's frame needs: the drawer's tabs of recent
notes, lists and what's shared. Computed only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from apps.files import permissions, sharing
from apps.files.models import File, NoteMeta
from apps.files.notes import note_title
from apps.files.paths import SHARED_ROOT
from apps.web.titles import display_title, is_hidden

# Recent notes and lists in the drawer. Twelve rows, plus the tabs and the
# footer, is as much as a phone shows without the drawer becoming a long list.
SIDEBAR_CAP = 12


@dataclass
class NavItem:
    name: str
    url: str
    count: int | str = ""
    meta: str = ""
    current: bool = False
    kind: str = File.Kind.NOTE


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
    def _lists(self) -> list[sharing.Entry]:
        return [e for e in sharing.visible_files(self.user) if not is_hidden(e.path)]

    @cached_property
    def _notes(self) -> list[sharing.Entry]:
        return [e for e in sharing.visible_files(self.user, kinds=(File.Kind.NOTE,)) if not is_hidden(e.path)]

    @cached_property
    def _own_lists(self) -> list[sharing.Entry]:
        """Your lists. A list in a shared folder, or shared with you, is under Shared."""
        return [e for e in self._lists if e.role == permissions.OWNER and not _shared(e)]

    @cached_property
    def _own_notes(self) -> list[sharing.Entry]:
        """Your notes. A note in a shared folder is under Shared."""
        return [e for e in self._notes if e.role == permissions.OWNER and not _shared(e)]

    @cached_property
    def _shared_files(self) -> list[sharing.Entry]:
        return [e for e in self._lists + self._notes if _shared(e)]

    def _items(self, entries: list[sharing.Entry]) -> list[NavItem]:
        """The newest twelve, with notes by their title."""
        shown = _recent(entries)[:SIDEBAR_CAP]
        note_ids = [e.file.id for e in shown if e.file.kind == File.Kind.NOTE]
        titles = {}
        if note_ids:
            titles = dict(NoteMeta.objects.filter(file_id__in=note_ids).values_list("file_id", "frontmatter"))
        items = []
        for entry in shown:
            url = _url(entry)
            if entry.file.kind == File.Kind.LIST:
                name = entry.file.name.removesuffix(".list")
            else:
                name = display_title(entry.path, note_title(entry.file, titles.get(entry.file.id) or {}))
            theirs = entry.file.owner_id != self.user.pk
            items.append(
                NavItem(
                    name=name,
                    url=url,
                    meta=entry.file.owner.username if theirs else "",
                    current=self.request.path == url,
                    kind=entry.file.kind,
                )
            )
        return items

    @cached_property
    def notes(self) -> list[NavItem]:
        return self._items(self._own_notes)

    @cached_property
    def notes_more(self) -> bool:
        return len(self._own_notes) > SIDEBAR_CAP

    @cached_property
    def lists(self) -> list[NavItem]:
        return self._items(self._own_lists)

    @cached_property
    def lists_more(self) -> bool:
        return len(self._own_lists) > SIDEBAR_CAP

    @cached_property
    def shared(self) -> list[NavItem]:
        return self._items(self._shared_files)

    @cached_property
    def shared_more(self) -> bool:
        return len(self._shared_files) > SIDEBAR_CAP

    @property
    def tabs(self) -> list[tuple[str, str, str]]:
        """Notes, Lists and Shared, as in the app. Each is also a link to its
        page, for a browser without JavaScript."""
        return [("notes", "Notes", "/notes/"), ("lists", "Lists", "/lists/"), ("shared", "Shared", "/shared/")]

    @cached_property
    def tab(self) -> str:
        """The tab the drawer opens on: the one holding the page you're on."""
        path = self.request.path
        if path.startswith("/shared/") or any(_url(e) == path for e in self._shared_files):
            return "shared"
        if path.startswith(("/lists/", "/l/")):
            return "lists"
        if path.startswith(("/notes/", "/n/")) or self.has_notes:
            return "notes"
        return "lists"

    @cached_property
    def has_notes(self) -> bool:
        return bool(self._notes)


def _recent(entries: list[sharing.Entry]) -> list[sharing.Entry]:
    """Newest edit first. Opening a note doesn't count, only a saved change."""
    return sorted(entries, key=lambda entry: entry.file.updated_at, reverse=True)


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"shell": Shell(request)}
