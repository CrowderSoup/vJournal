"""Bring one person's files in line with the name rules (vTodo #360), and
fix the links that pointed at what moved.

- Daily notes made under the old Obsidian layout (Daily/2026/11/10.md) are
  named by their full date in the daily folder (Daily/2026-11-10.md).
- Names with a character names can't have (models.BANNED_IN_NAMES) lose
  it: ":" and "|" become " -", the rest are dropped ("Who dis?" is "Who
  dis").
- Names are unique per owner, ignoring case (apps.files.names). A daily
  note always keeps its date: another file named like one takes its
  folder's name as a prefix (Dreams/2026-10-01 becomes "Dreams 2026-10-01").
  Otherwise, where two or more files share a name, the oldest keeps it and
  the others get a number.
- `renames` ({old path: new name}) names particular files first, for when
  a number isn't the best name ("PADD (blog post)").

Every [[link]] or ![[embed]] that pointed at a renamed file is rewritten to
its new name, in a new revision of the linking note. Since names are
unique, the new link is the bare name ([[2026-11-10]]), which can't be
ambiguous.

Files are renamed with QuerySet.update, which the sync journal tracks, so
devices learn about it; updated_at is left alone, so a rename doesn't make
a file look recently edited.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import names, notes
from .models import BANNED_IN_NAMES, File, Folder, Link, validate_name
from .storage import get_store
from .syncjournal import sync_atomic

RELINK_OP = {"op": "relink"}
OLD_DAILY_FOLDER = "Daily"
_OLD_DAILY = re.compile(r"^(\d{4})/(\d{2})/(\d{2})\.md$")
_DATE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_BANNED = re.compile("[" + re.escape(BANNED_IN_NAMES) + "]")
_LINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")


@dataclass
class Rename:
    file: File
    old_path: str
    new_path: str
    folder: Folder | None
    name: str
    why: str


@dataclass
class FolderRename:
    folder: Folder
    old_path: str
    name: str


@dataclass
class Report:
    renames: list[Rename] = field(default_factory=list)
    folders: list[FolderRename] = field(default_factory=list)
    relinked: list[str] = field(default_factory=list)  # paths of notes whose links were rewritten

    def summary(self) -> str:
        return (
            f"{len(self.renames)} files renamed, {len(self.folders)} folders renamed, "
            f"links rewritten in {len(self.relinked)} notes"
        )


def plan(owner, renames: dict[str, str] | None = None) -> Report:
    """What normalize() would change, without changing anything."""
    renames = dict(renames or {})
    report = Report()
    folders = list(Folder.objects.filter(owner=owner))
    paths = notes.folder_paths(folders)
    by_path = {path: f for f, path in ((f, paths[f.pk]) for f in folders)}

    for folder in sorted(folders, key=lambda f: paths[f.pk]):
        if _BANNED.search(folder.name):
            siblings = {f.name.lower() for f in folders if f.parent_id == folder.parent_id and f.pk != folder.pk}
            name = _numbered(clean_name(folder.name), siblings)
            report.folders.append(FolderRename(folder=folder, old_path=paths[folder.pk], name=name))

    files = sorted(
        File.objects.filter(owner=owner, deleted_at__isnull=True).select_related("folder"),
        key=lambda f: (f.created_at, str(f.pk)),
    )
    daily_root = OLD_DAILY_FOLDER
    daily_folder = by_path.get(daily_root)

    def target(file, path):
        """(folder, name, why) before clashes are sorted out."""
        folder, name, why = file.folder, file.name, []
        if path in renames:
            name = renames.pop(path)
            validate_name(name)
            why.append("asked for")
        rest = path[len(daily_root) + 1 :] if daily_root and path.startswith(daily_root + "/") else None
        if file.kind == File.Kind.NOTE and rest is not None and (m := _OLD_DAILY.match(rest)):
            folder, name = daily_folder, f"{m[1]}-{m[2]}-{m[3]}.md"
            why.append("daily note named by its date")
        if _BANNED.search(name):
            name = clean_name(name)
            why.append("characters names can't have")
        return folder, name, why

    planned = []
    for file in files:
        path = notes.file_path(file, paths)
        folder, name, why = target(file, path)
        daily = file.kind == File.Kind.NOTE and folder is not None and folder == daily_folder and _DATE_NAME.match(name)
        planned.append((file, path, folder, name, why, bool(daily)))
    if renames:
        raise ValueError(f"not found: {', '.join(sorted(renames))}")

    # Daily notes claim their dates first, oldest first if two share one.
    used: set[str] = set()
    dates: set[str] = set()
    decided = []
    for file, path, folder, name, why, daily in sorted(planned, key=lambda p: not p[5]):
        if daily and names.key(name) not in used:
            dates.add(names.key(name))
        elif names.key(name) in dates and folder is not None and names.key(f"{folder.name} {name}") not in used:
            name = f"{folder.name} {name}"
            why = [*why, "its date belongs to the daily note"]
        elif names.key(name) in used:
            name = _numbered(name, used)
            why = [*why, "name already used"]
        used.add(names.key(name))
        decided.append((file, path, folder, name, why))
    for file, path, folder, name, why in sorted(decided, key=lambda d: d[1].lower()):
        if (folder, name) != (file.folder, file.name):
            new_path = f"{paths[folder.pk]}/{name}" if folder else name
            report.renames.append(
                Rename(file=file, old_path=path, new_path=new_path, folder=folder, name=name, why=", ".join(why))
            )
    report.relinked = sorted(
        {
            notes.file_path(link.source, paths)
            for link in Link.objects.filter(
                target__in=[r.file for r in report.renames], source__deleted_at__isnull=True
            ).select_related("source")
        }
    )
    return report


def normalize(owner, *, dry_run: bool = False, renames: dict[str, str] | None = None) -> Report:
    report = plan(owner, renames)
    if dry_run or not (report.renames or report.folders):
        return report
    with sync_atomic():
        for fr in report.folders:
            Folder.objects.filter(pk=fr.folder.pk).update(name=fr.name)
        # Clear every old name first, so renames that trade names can't
        # collide on the way.
        for r in report.renames:
            File.objects.filter(pk=r.file.pk).update(name=f".renaming-{r.file.pk}")
        for r in report.renames:
            File.objects.filter(pk=r.file.pk).update(folder=r.folder, name=r.name)
        _relink(owner, {r.file.pk: r for r in report.renames})
        notes.resolve_links(owner)
    return report


def _relink(owner, renamed: dict) -> None:
    links = (
        Link.objects.filter(target_id__in=renamed.keys(), source__deleted_at__isnull=True)
        .select_related("source")
        .order_by("source_id", "-position")
    )
    by_source: dict = {}
    for link in links:
        by_source.setdefault(link.source, []).append((link, renamed[link.target_id].name))
    for source, found in by_source.items():
        text = get_store().get(source.storage_key).decode("utf-8", errors="replace")
        updated_at = source.updated_at
        notes.write_file(source.id, retarget(text, found).encode(), author=None, ops=[RELINK_OP])
        File.objects.filter(pk=source.pk).update(updated_at=updated_at)


def retarget(text: str, found: list) -> str:
    """`text` with each link in `found` pointing at its new name.

    `found` is (link, new name) pairs, where a link has `position` (of its
    [[ or ![[), `target_path` or `target` as written, `subpath` and
    `alias`. The new link is the bare name, which unique names make
    unambiguous; a note's .md stays off unless the link had it."""
    for link, name in sorted(found, key=lambda pair: pair[0].position, reverse=True):
        match = _LINK.match(text, link.position)
        if match is None:
            continue
        written = getattr(link, "target_path", None) or getattr(link, "target", "")
        if name.lower().endswith(".md") and not written.lower().endswith(".md"):
            name = name[:-3]
        inner = name + (f"#{link.subpath}" if link.subpath else "") + (f"|{link.alias}" if link.alias else "")
        text = text[: match.start()] + f"{match.group(1)}[[{inner}]]" + text[match.end() :]
    return text


def clean_name(name: str) -> str:
    """A name vJournal can store: ": " and "|" become " - ", other characters
    it doesn't allow go, and an empty stem is "Untitled"."""
    stem, suffix = names.split(name)
    stem = re.sub(r"\s*[:|]\s*", " - ", stem)
    stem = re.sub(r"\s+", " ", _BANNED.sub("", stem)).strip(" -")
    return (stem or "Untitled") + suffix


def _numbered(name: str, used: set[str]) -> str:
    """`name`, or its first numbered version whose key isn't in `used`."""
    if names.key(name) not in used:
        return name
    stem, suffix = names.split(name)
    for n in range(2, 10_000):
        candidate = f"{stem} {n}{suffix}"
        if names.key(candidate) not in used:
            return candidate
    raise ValueError(f"no free name for {name!r}")
