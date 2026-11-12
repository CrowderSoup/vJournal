"""What every signed-in page's frame needs: the drawer's notes and lists.
Computed only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from apps.files import permissions, sharing
from apps.files.models import File, NoteMeta
from apps.files.notes import note_title
from apps.files.paths import SHARED_ROOT
from apps.web.titles import display_title

# Recent notes and lists in the drawer. Twelve rows, plus the labels and the
# footer, is as much as a phone shows without the drawer becoming a long list.
SIDEBAR_CAP = 12


@dataclass
class NavItem:
    name: str
    url: str
    count: int | str = ""
    meta: str = ""
    current: bool = False


class Shell:
    def __init__(self, request):
        self.request = request
        self.user = request.user

    @cached_property
    def _lists(self) -> list[sharing.Entry]:
        return sharing.visible_files(self.user)

    @cached_property
    def lists(self) -> list[NavItem]:
        """The lists touched most recently, yours and ones shared with you."""
        items = []
        for entry in _recent(self._lists)[:SIDEBAR_CAP]:
            url = f"/l/{entry.file.id}/"
            shared = entry.role != permissions.OWNER
            items.append(
                NavItem(
                    name=entry.file.name.removesuffix(".list"),
                    url=url,
                    meta=entry.file.owner.username if shared else "",
                    current=self.request.path == url,
                )
            )
        return items

    @cached_property
    def lists_more(self) -> bool:
        """Show more opens the Lists tab, which has only your own lists, so
        lists shared with you don't count toward it."""
        own = [entry for entry in self._lists if entry.role == permissions.OWNER]
        return len(own) > SIDEBAR_CAP

    @cached_property
    def _notes(self) -> list[sharing.Entry]:
        return sharing.visible_files(self.user, kinds=(File.Kind.NOTE,))

    @cached_property
    def _own_notes(self) -> list[sharing.Entry]:
        """Your notes. A note in a shared folder lives under Shared."""
        root = SHARED_ROOT + "/"
        return [entry for entry in self._notes if entry.role == permissions.OWNER and not entry.path.startswith(root)]

    @cached_property
    def notes(self) -> list[NavItem]:
        shown = _recent(self._own_notes)[:SIDEBAR_CAP]
        titles = {}
        if shown:
            titles = dict(
                NoteMeta.objects.filter(file_id__in=[entry.file.id for entry in shown]).values_list(
                    "file_id", "frontmatter"
                )
            )
        items = []
        for entry in shown:
            url = f"/n/{entry.file.id}/"
            frontmatter = titles.get(entry.file.id) or {}
            items.append(
                NavItem(
                    name=display_title(entry.path, note_title(entry.file, frontmatter)),
                    url=url,
                    current=self.request.path == url,
                )
            )
        return items

    @cached_property
    def notes_more(self) -> bool:
        return len(self._own_notes) > SIDEBAR_CAP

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
