"""What every signed-in page's frame needs: the drawer's lists. Computed
only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from apps.files import permissions, sharing
from apps.files.models import File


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
        """Your lists, then lists shared with you (with whose they are)."""
        items = []
        for entry in self._lists:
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
    def _notes(self) -> list[sharing.Entry]:
        return sharing.visible_files(self.user, kinds=(File.Kind.NOTE,))

    @cached_property
    def has_notes(self) -> bool:
        return bool(self._notes)


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"shell": Shell(request)}
