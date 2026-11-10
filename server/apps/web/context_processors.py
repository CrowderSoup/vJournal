"""What every signed-in page's frame needs: the drawer's lists and
folders. Computed only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from urllib.parse import urlencode

from apps.files import permissions, sharing
from apps.files.models import File, Folder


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

    @cached_property
    def folders(self) -> list[NavItem]:
        """Top-level folders, with how much is in each (all the way down).
        Folders are opened one level at a time from here; what's shared
        with you sits under Shared."""
        counts: dict[str, int] = {}
        for entry in [*self._lists, *self._notes]:
            top, sep, _ = entry.path.partition("/")
            if sep:
                counts[top] = counts.get(top, 0) + 1
        for name in Folder.objects.filter(owner=self.user, parent__isnull=True).values_list("name", flat=True):
            counts.setdefault(name, 0)  # an empty folder you just made
        here = self.request.GET.get("path", "").split("/")[0] if self.request.path == "/notes/" else None
        return [
            NavItem(name=name, url=f"/notes/?{urlencode({'path': name})}", count=count or "", current=name == here)
            for name, count in sorted(counts.items(), key=lambda kv: (kv[0] == sharing.SHARED_ROOT, kv[0].lower()))
        ]


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"shell": Shell(request)}
