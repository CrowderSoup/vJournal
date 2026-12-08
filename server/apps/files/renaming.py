"""Drop a collection's name prefix from its notes (vTodo #609, phase 2).

People wrote structure into names before collections ("vFitness - spec-ops").
A collection's `hide_prefix` hides that inside the collection. This renames
the notes for real ("spec-ops"), everywhere, and keeps every link to them
working: a rename on its own doesn't rewrite links (apps.files.editing), and
[[vFitness - spec-ops]] would stop finding the note once it's called
spec-ops. So each [[link]] and ![[embed]] that finds a renamed note, in any
of the owner's notes, and each list item's note link, is rewritten to the new
name in the same transaction.

Then it checks: every link in the owner's notes and lists must find exactly
the file it found before. If one doesn't (a new name shadows a list of the
same name, say), nothing is changed and the reason is raised. Names stay
unique per person, so a new name someone else of the owner's files already
has is skipped, never numbered.

Only notes are renamed, and only their file names: a frontmatter `title:` or
a heading in the text stays as written.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError

from . import collections, listfmt, names, notefmt, notes, permissions, services
from .models import Collection, File, Folder, Link, validate_name
from .storage import get_store
from .syncjournal import sync_atomic

RELINK_OP = "drop_prefix"
SUFFIX = notes.NOTE_SUFFIX


@dataclass
class Rename:
    file: File
    old_name: str
    new_name: str
    # Why it's skipped, or "" when it will be (or was) renamed.
    problem: str = ""
    # How many notes and lists link to it, whose links get rewritten.
    linked_from: int = 0

    @property
    def ok(self) -> bool:
        return not self.problem

    def as_dict(self) -> dict:
        return {
            "id": str(self.file.pk),
            "from": self.old_name.removesuffix(SUFFIX),
            "to": self.new_name.removesuffix(SUFFIX),
            "linked_from": self.linked_from,
            **({"skipped": self.problem} if self.problem else {}),
        }


def _prefix(collection: Collection, prefix: str | None) -> str:
    value = collection.hide_prefix if prefix is None else prefix
    if not value or not value.strip():
        raise ValidationError("There's no prefix to drop. Set the collection's hidden prefix first.")
    return value


def plan(user, collection: Collection, prefix: str | None = None) -> list[Rename]:
    """What dropping `prefix` (the collection's hide_prefix by default) from
    its notes' names would do, changing nothing. One Rename per note of the
    collection whose name starts with the prefix, ignoring case."""
    if collection.owner_id != permissions._principal(user).pk:
        raise PermissionDenied("Only the collection's owner can rename its notes.")
    prefix = _prefix(collection, prefix)
    note_ids, _, _ = collections._file_ids_for_collection(collection)
    files = list(
        File.objects.filter(pk__in=note_ids, kind=File.Kind.NOTE, deleted_at__isnull=True).order_by("name")
    )
    folded = prefix.casefold()
    out: list[Rename] = []
    for f in files:
        if not f.name.casefold().startswith(folded):
            continue
        new = f.name[len(prefix) :].lstrip()
        out.append(Rename(file=f, old_name=f.name, new_name=new))
    wanted = Counter(names.key(r.new_name) for r in out)
    renaming = {r.file.pk for r in out}
    owner = collection.owner
    for r in out:
        stem = r.new_name.removesuffix(SUFFIX)
        if not stem.strip():
            r.problem = "nothing is left once the prefix is gone"
            continue
        try:
            validate_name(r.new_name)
        except ValidationError as exc:
            r.problem = "; ".join(exc.messages)
            continue
        if wanted[names.key(r.new_name)] > 1:
            r.problem = f"more than one note would be called {stem}"
        elif _taken_by_other(owner, r.new_name, renaming):
            r.problem = f"you already have a note called {stem}"
        elif names.is_taken(owner, stem + notes.LIST_SUFFIX):
            r.problem = f"a list is called {stem}, and [[{stem}]] links to it would change"
    counts = _linked_from([r.file.pk for r in out], owner)
    for r in out:
        r.linked_from = counts.get(r.file.pk, 0)
    return out


def _taken_by_other(owner, name: str, renaming: set) -> bool:
    """Taken by a live file that isn't itself being renamed away from it."""
    wanted = names.key(name)
    return any(
        names.key(found) == wanted
        for pk, found in File.objects.filter(owner=owner, deleted_at__isnull=True).values_list("pk", "name")
        if pk not in renaming
    )


def _linked_from(ids, owner) -> dict:
    """{note id: how many other notes and lists link to it}."""
    out: Counter = Counter()
    for target, source in (
        Link.objects.filter(target_id__in=ids, source__owner=owner)
        .exclude(source_id__in=ids)
        .order_by()
        .values_list("target_id", "source_id")
        .distinct()
    ):
        out[target] += 1
    lists = _list_links(owner, notes.LinkResolver.for_owner(owner))
    for links in lists.values():
        for target in {t for _, t in links if t in set(ids)}:
            out[target] += 1
    return dict(out)


def apply(user, collection: Collection, prefix: str | None = None) -> list[Rename]:
    """Rename what plan() says can be, rewrite the links to them, and check
    that every link still finds what it found. Raises ValidationError,
    changing nothing, when a link can't be kept. Clears the collection's
    hide_prefix once none of its notes start with it."""
    with sync_atomic():
        renames = plan(user, collection, prefix)
        todo = [r for r in renames if r.ok]
        if not todo:
            return renames
        owner = collection.owner
        folders = notes.folder_paths(Folder.objects.filter(owner=owner))
        resolver = notes.LinkResolver.for_owner(owner, folders)
        new_stem = {r.file.pk: r.new_name.removesuffix(SUFFIX) for r in todo}

        # What every link finds now, to check against afterwards.
        before_notes = _note_targets(owner)
        before_lists = _list_links(owner, resolver)

        # Rewrite the links in notes, from the text, as resolve_links reads them.
        sources = set(
            Link.objects.filter(target_id__in=new_stem, source__owner=owner).values_list("source_id", flat=True)
        )
        rewrites: dict = {}
        for source in File.objects.filter(pk__in=sources, deleted_at__isnull=True).select_for_update(of=("self",)):
            try:
                text = get_store().get(source.storage_key).decode("utf-8")
            except UnicodeDecodeError:
                raise ValidationError(
                    f"{source.name} links to a note being renamed but isn't text vJournal can rewrite. Nothing was renamed."
                ) from None
            new = relink(text, lambda target, s=source: _renamed(s, target, folders, resolver, new_stem))
            if new != text:
                rewrites[source.pk] = (source, new)

        # List items' note links.
        list_ops: dict = {}
        for list_id, links in before_lists.items():
            ops = [
                {"op": "set_note", "id": item_id, "note": _with_stem(note_path, new_stem[target])}
                for (item_id, note_path), target in zip(_list_items(list_id), [t for _, t in links])
                if target in new_stem
            ]
            if ops:
                list_ops[list_id] = ops

        for r in todo:
            f = File.objects.select_for_update(of=("self",)).get(pk=r.file.pk)
            f.name = r.new_name
            f.save(update_fields=["name", "updated_at"])
        for source, text in rewrites.values():
            notes.write_file(source.pk, text.encode(), author=user, ops=[{"op": RELINK_OP}])
        for list_id, ops in list_ops.items():
            services.edit_list(user, list_id, ops)
        notes.resolve_links(owner)

        after_resolver = notes.LinkResolver.for_owner(owner)
        problem = _changed(before_notes, _note_targets(owner)) or _changed_lists(
            before_lists, _list_links(owner, after_resolver)
        )
        if problem:
            raise ValidationError(f"Renaming would break a link in {problem}. Nothing was renamed.")

        left = [r for r in plan(user, collection, prefix) if r.file.pk not in new_stem]
        if not left and (prefix is None or prefix == collection.hide_prefix):
            collection.hide_prefix = ""
            collection.save(update_fields=["hide_prefix", "updated_at"])
    for r in renames:
        r.file.refresh_from_db()
    return renames


def _renamed(source: File, target: str, folders, resolver, new_stem: dict) -> str | None:
    found = notes._target(source, target, notes.file_path(source, folders), resolver)
    if found is None or found.pk not in new_stem or not target:
        return None
    return _with_stem(target, new_stem[found.pk])


def _with_stem(target: str, stem: str) -> str:
    """`target` naming `stem` instead: its folder part and a .md it had stay."""
    head, sep, tail = target.rpartition("/")
    suffix = tail[-len(SUFFIX) :] if tail.lower().endswith(SUFFIX) else ""
    return f"{head}{sep}{stem}{suffix}"


def relink(text: str, rename) -> str:
    """`text` with each [[link]] and ![[embed]] whose target `rename(target)`
    gives a new one rewritten to it, keeping its #heading and |alias. Links
    in code are left alone, as notefmt doesn't read them."""
    _, body_start = notefmt.split_frontmatter(text)
    masked = notefmt._mask_code(text, body_start)
    out = []
    last = 0
    for m in notefmt._WIKILINK.finditer(masked):
        link = notefmt._wikilink(m)
        if link is None or not link.target:
            continue
        new = rename(link.target)
        if not new or new == link.target:
            continue
        inner_start = m.start(2)
        inner = text[inner_start : m.end(2)]
        cut = inner.find("|")
        head = inner if cut == -1 else inner[:cut]
        path_part = head.partition("#")[0]
        lead = len(path_part) - len(path_part.lstrip())
        start = inner_start + lead
        end = start + len(path_part.strip())
        out.append(text[last:start])
        out.append(new)
        last = end
    out.append(text[last:])
    return "".join(out)


def _note_targets(owner) -> dict:
    """{source note id: Counter of the file ids its links find}."""
    out: dict = {}
    for source, target in Link.objects.filter(source__owner=owner, source__deleted_at__isnull=True).values_list(
        "source_id", "target_id"
    ):
        out.setdefault(source, Counter())[target] += 1
    return out


def _list_items(list_id) -> list[tuple[str, str]]:
    f = File.objects.get(pk=list_id)
    doc = listfmt.parse(get_store().get(f.storage_key).decode("utf-8", errors="replace"))
    return [(item.id, item.note) for item in doc.items if item.note]


def _list_links(owner, resolver) -> dict:
    """{list id: [(note path, file id it finds)]} for items with a note link."""
    folders = notes.folder_paths(Folder.objects.filter(owner=owner))
    out: dict = {}
    for f in File.objects.filter(owner=owner, kind=File.Kind.LIST, deleted_at__isnull=True):
        try:
            items = _list_items(f.pk)
        except listfmt.ListFormatError:
            continue
        if items:
            path = notes.file_path(f, folders)
            out[f.pk] = [
                (note, getattr(resolver.resolve(note, path), "pk", None)) for _, note in items
            ]
    return out


def _changed(before: dict, after: dict) -> str:
    for source in set(before) | set(after):
        if before.get(source, Counter()) != after.get(source, Counter()):
            return File.objects.filter(pk=source).values_list("name", flat=True).first() or "a note"
    return ""


def _changed_lists(before: dict, after: dict) -> str:
    for list_id in set(before) | set(after):
        if [t for _, t in before.get(list_id, [])] != [t for _, t in after.get(list_id, [])]:
            return File.objects.filter(pk=list_id).values_list("name", flat=True).first() or "a list"
    return ""
