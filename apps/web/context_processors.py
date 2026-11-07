"""What every signed-in page's frame needs: the drawer on a phone, the
sidebar on a wide screen. Computed only when a template reads it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from urllib.parse import urlencode

from apps.files import permissions, sharing
from apps.files.models import File

from .titles import DATED, display_title


@dataclass
class NavItem:
    name: str
    url: str
    count: int | str = ""
    meta: str = ""
    current: bool = False
    kind: str = ""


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
    def note_tree(self) -> list[NavItem]:
        """The note folders, as a tree. Top-level folders only, except on a
        note or folder page, where the folders down to it are open and the
        folder it's in lists its notes. Counts are notes all the way down."""
        notes = self._notes
        counts: dict[str, int] = {}
        children: dict[str, set[str]] = {}
        here: dict[str, list[sharing.Entry]] = {}
        loose = 0
        for entry in notes:
            folder, _, _ = entry.path.rpartition("/")
            if not folder:
                loose += 1
            here.setdefault(folder, []).append(entry)
            parts = folder.split("/") if folder else []
            for i in range(len(parts)):
                path = "/".join(parts[: i + 1])
                counts[path] = counts.get(path, 0) + 1
                children.setdefault("/".join(parts[:i]), set()).add(parts[i])

        current_id, open_folder = self._current_note()
        if current_id is not None:
            current = next((e for e in notes if e.file.id == current_id), None)
            open_folder = current.path.rpartition("/")[0] if current else ""
        chain = set()
        parts = open_folder.split("/") if open_folder else []
        for i in range(len(parts)):
            chain.add("/".join(parts[: i + 1]))

        rows: list[NavItem] = []
        if loose:
            rows.append(NavItem(name="Top level", url="/notes/", count=loose, meta="0", current=open_folder == "" and self.request.path == "/notes/"))

        def walk(prefix: str, depth: int):
            def order(name):
                return (prefix == "" and name == sharing.SHARED_ROOT, name.lower())

            for name in sorted(children.get(prefix, ()), key=order):
                path = f"{prefix}/{name}" if prefix else name
                is_open = path in chain
                rows.append(
                    NavItem(
                        name=name,
                        url=f"/notes/?{urlencode({'path': path})}",
                        count=counts.get(path, 0),
                        meta=str(min(depth, 3)),
                        current=path == open_folder and current_id is None,
                        kind="folder-open" if is_open else "folder",
                    )
                )
                if is_open:
                    walk(path, depth + 1)
            if prefix and prefix == open_folder:
                inside = here.get(prefix, ())
                # Daily notes newest first, like the folder page; the rest by name.
                dated = sorted((e for e in inside if DATED.search(e.path)), key=lambda e: e.path, reverse=True)
                rest = sorted((e for e in inside if not DATED.search(e.path)), key=lambda e: e.path.lower())
                for entry in dated + rest:
                    rows.append(
                        NavItem(
                            name=display_title(entry.path, entry.file.name.removesuffix(".md")),
                            url=f"/n/{entry.file.id}/",
                            meta=str(min(depth, 3)),
                            current=entry.file.id == current_id,
                            kind="note",
                        )
                    )

        walk("", 0)
        return rows

    def _current_note(self):
        """(note id, "") on a note page, (None, folder) on a folder page."""
        match = getattr(self.request, "resolver_match", None)
        if match and match.url_name == "note":
            return match.kwargs.get("file_id"), ""
        if self.request.path == "/notes/":
            return None, self.request.GET.get("path", "").strip().strip("/")
        return None, ""


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"shell": Shell(request)}
