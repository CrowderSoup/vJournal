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
a heading in the text stays as written. Only the collection's owner can do
it, not an agent working for them: renaming is owner-only (permissions).
"""

from __future__ import annotations

import unicodedata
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
            "from": _stem(self.old_name),
            "to": _stem(self.new_name),
            "linked_from": self.linked_from,
            **({"skipped": self.problem} if self.problem else {}),
        }


def _stem(name: str) -> str:
    """A note's name without its .md, in any case."""
    return name[: -len(SUFFIX)] if name.lower().endswith(SUFFIX) else name


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _after_prefix(name: str, prefix: str) -> str | None:
    """`name` past `prefix`, matched ignoring case and Unicode form, or None.
    Walks the name itself, so a prefix whose case-folded form is a different
    length ("STRASSE" for "Straße") cuts at the right place."""
    wanted = _fold(prefix)
    for i in range(1, len(name) + 1):
        if i < len(name) and unicodedata.combining(name[i]):
            continue  # don't cut a letter from its accent
        if _fold(name[:i]) == wanted:
            return name[i:]
    return None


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
    out = _plan(collection, prefix)
    counts = _linked_from([r.file.pk for r in out], collection.owner)
    for r in out:
        r.linked_from = counts.get(r.file.pk, 0)
    return out


def _plan(collection: Collection, prefix: str | None) -> list[Rename]:
    prefix = _prefix(collection, prefix)
    note_ids, _, _ = collections._file_ids_for_collection(collection)
    files = list(
        File.objects.filter(pk__in=note_ids, kind=File.Kind.NOTE, deleted_at__isnull=True).order_by("name")
    )
    out: list[Rename] = []
    for f in files:
        rest = _after_prefix(f.name, prefix)
        if rest is not None:
            out.append(Rename(file=f, old_name=f.name, new_name=rest.lstrip()))
    if not out:
        return out
    owner = collection.owner
    everyone = list(File.objects.filter(owner=owner, deleted_at__isnull=True).only("id", "name", "folder", "kind"))
    holders: dict = {}
    for f in everyone:
        holders.setdefault(names.key(f.name), set()).add(f.pk)

    def taken(name: str, moving=()) -> bool:
        return bool(holders.get(names.key(name), set()) - set(moving))

    wanted = Counter(names.key(r.new_name) for r in out)
    for r in out:
        stem = _stem(r.new_name)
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
        elif taken(stem + notes.LIST_SUFFIX):
            r.problem = f"a list is called {stem}, and [[{stem}]] links to it would change"
        elif taken(stem):
            r.problem = f"a file is called {stem}, and [[{stem}]] links to it would change"

    # A name is free only if what holds it now moves too, and a note that's
    # skipped keeps its name: so skip until nothing more is, then check
    # that no link which doesn't name a renamed note would start finding one.
    folders = notes.folder_paths(Folder.objects.filter(owner=owner))
    links = [
        (notes.file_path(source, folders), target_path, target_id)
        for source, target_path, target_id in (
            (File(name=n, folder_id=folder), t, target)
            for n, folder, t, target in Link.objects.filter(
                source__owner=owner, source__deleted_at__isnull=True
            ).values_list("source__name", "source__folder_id", "target_path", "target_id")
        )
        if target_path
    ]
    while True:
        moving = {r.file.pk: r for r in out if r.ok}
        if not moving:
            break
        skipped = False
        for r in moving.values():
            if taken(r.new_name, moving):
                r.problem = f"you already have a note called {_stem(r.new_name)}"
                skipped = True
        if skipped:
            continue
        after = notes.LinkResolver(
            [
                (f, notes.file_path(File(name=moving[f.pk].new_name if f.pk in moving else f.name, folder_id=f.folder_id), folders))
                for f in everyone
            ]
        )
        for source_path, target_path, target_id in links:
            if target_id in moving:
                continue  # rewritten to the new name
            found = after.resolve(target_path, source_path)
            if found is None or found.pk not in moving or not moving[found.pk].ok:
                continue
            moving[found.pk].problem = (
                f"[[{target_path}]] in {source_path} finds nothing now, and would find this note"
                if target_id is None
                else f"[[{target_path}]] in {source_path} would find this note instead"
            )
            skipped = True
        if not skipped:
            break
    return out


def _linked_from(ids, owner) -> dict:
    """{note id: how many other live notes and lists link to it}."""
    out: Counter = Counter()
    for target, source in (
        Link.objects.filter(target_id__in=ids, source__owner=owner, source__deleted_at__isnull=True)
        .order_by()
        .values_list("target_id", "source_id")
        .distinct()
    ):
        if source != target:
            out[target] += 1
    wanted = set(ids)
    folders = notes.folder_paths(Folder.objects.filter(owner=owner))
    lists = _list_links(_read_lists(owner), folders, notes.LinkResolver.for_owner(owner, folders))
    for links in lists.values():
        for target in {t for _, _, t in links if t in wanted}:
            out[target] += 1
    return dict(out)


def apply(user, collection: Collection, prefix: str | None = None) -> list[Rename]:
    """Rename what plan() says can be, rewrite the links to them, and check
    that every link still finds what it found. Raises ValidationError,
    changing nothing, when a link can't be kept. Clears the collection's
    hide_prefix once none of its notes start with it. Owner only: an agent
    can preview (plan) but not rename."""
    if collection.owner_id != user.pk:
        raise PermissionDenied("Only the collection's owner can rename its notes.")
    with sync_atomic():
        renames = _plan(collection, prefix)
        todo = [r for r in renames if r.ok]
        if not todo:
            return renames
        owner = collection.owner
        folders = notes.folder_paths(Folder.objects.filter(owner=owner))
        resolver = notes.LinkResolver.for_owner(owner, folders)
        new_stem = {r.file.pk: _stem(r.new_name) for r in todo}

        # What every link finds now, to check against afterwards. Each list
        # is read once.
        before_notes = _note_targets(owner)
        lists = _read_lists(owner)
        before_lists = _list_links(lists, folders, resolver)

        # Rewrite the links in notes, from the text, as resolve_links reads them.
        sources = list(
            File.objects.filter(
                pk__in=Link.objects.filter(target_id__in=new_stem, source__owner=owner).values("source_id"),
                deleted_at__isnull=True,
            ).select_for_update(of=("self",))
        )
        rewrites: dict = {}
        for source, data in zip(sources, get_store().get_many([s.storage_key for s in sources])):
            try:
                text = data.decode("utf-8")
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
                for item_id, note_path, target in links
                if target in new_stem
            ]
            if ops:
                list_ops[list_id] = ops

        # Every old name goes first, so a rename onto a name another note
        # is leaving can't collide on the way (as apps.files.normalize).
        for r in todo:
            File.objects.filter(pk=r.file.pk).update(name=f".renaming-{r.file.pk}")
        for r in todo:
            f = File.objects.select_for_update(of=("self",)).get(pk=r.file.pk)
            f.name = r.new_name
            f.save(update_fields=["name", "updated_at"])
        for source, text in rewrites.values():
            notes.write_file(source.pk, text.encode(), author=user, ops=[{"op": RELINK_OP}])
        for list_id, ops in list_ops.items():
            _edit_list(user, lists[list_id][0], ops)
        notes.resolve_links(owner)

        after_resolver = notes.LinkResolver.for_owner(owner, folders)
        after_lists = {**lists, **_read_lists(owner, list(list_ops))}
        problem = _changed(before_notes, _note_targets(owner)) or _changed_lists(
            before_lists, _list_links(after_lists, folders, after_resolver)
        )
        if problem:
            raise ValidationError(f"Renaming would break a link in {problem}. Nothing was renamed.")

        if prefix is None or prefix == collection.hide_prefix:
            value = _prefix(collection, prefix)
            note_ids, _, _ = collections._file_ids_for_collection(collection)
            left = File.objects.filter(pk__in=note_ids, kind=File.Kind.NOTE, deleted_at__isnull=True)
            if not any(_after_prefix(name, value) is not None for name in left.values_list("name", flat=True)):
                collection.hide_prefix = ""
                collection.save(update_fields=["hide_prefix", "updated_at"])
    for r in renames:
        r.file.refresh_from_db()
    return renames


def _edit_list(user, f: File, ops: list) -> None:
    """set_note ops on a list, in batches edit_list takes, each from the
    revision the last one made."""
    revision = f.revision
    for at in range(0, len(ops), services.MAX_OPS_PER_EDIT):
        try:
            done = services.edit_list(user, f.pk, ops[at : at + services.MAX_OPS_PER_EDIT], base_revision=revision)
        except listfmt.ListFormatError as exc:
            raise ValidationError(f"Couldn't update the links in {f.name}: {exc}. Nothing was renamed.") from None
        except services.Conflict:
            raise ValidationError(f"{f.name} changed while renaming. Nothing was renamed; try again.") from None
        revision = done.file.revision


def _renamed(source: File, target: str, folders, resolver, new_stem: dict) -> str | None:
    found = notes._target(source, target, notes.file_path(source, folders), resolver)
    if found is None or found.pk not in new_stem or not target:
        return None
    return _with_stem(target, new_stem[found.pk])


def _with_stem(target: str, stem: str) -> str:
    """`target` naming `stem` instead: its folder part and a .md it had stay."""
    head, sep, tail = target.rstrip("/").rpartition("/")
    suffix = tail[-len(SUFFIX) :] if tail.lower().endswith(SUFFIX) else ""
    return f"{head}{sep}{stem}{suffix}"


def relink(text: str, rename) -> str:
    """`text` with each [[link]] and ![[embed]] whose target `rename(target)`
    gives a new one rewritten to it, keeping its #heading and |alias (and
    the \\ before an alias's | in a table). Links in code are left alone, as
    notefmt doesn't read them."""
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
        if cut != -1 and head.endswith("\\"):  # [[Note\|alias]] in a table
            head = head[:-1]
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


def _read_lists(owner, ids: list | None = None) -> dict:
    """{list id: (File, [(item id, note link)])} for the owner's live lists
    (or those of `ids`) with an item note link, each read once. A list that
    doesn't parse is left out, before and after alike."""
    files = File.objects.filter(owner=owner, kind=File.Kind.LIST, deleted_at__isnull=True)
    if ids is not None:
        files = files.filter(pk__in=ids)
    files = list(files)
    out: dict = {}
    for f, data in zip(files, get_store().get_many([f.storage_key for f in files])):
        try:
            doc = listfmt.parse(data.decode("utf-8", errors="replace"))
        except listfmt.ListFormatError:
            continue
        items = [(item.id, item.note) for item in doc.items if item.note]
        if items:
            out[f.pk] = (f, items)
    return out


def _list_links(lists: dict, folders: dict, resolver) -> dict:
    """{list id: [(item id, note path, file id it finds)]}."""
    out: dict = {}
    for list_id, (f, items) in lists.items():
        path = notes.file_path(f, folders)
        out[list_id] = [(item_id, note, getattr(resolver.resolve(note, path), "pk", None)) for item_id, note in items]
    return out


def _changed(before: dict, after: dict) -> str:
    for source in set(before) | set(after):
        if before.get(source, Counter()) != after.get(source, Counter()):
            return File.objects.filter(pk=source).values_list("name", flat=True).first() or "a note"
    return ""


def _changed_lists(before: dict, after: dict) -> str:
    for list_id in set(before) | set(after):
        if [t for _, _, t in before.get(list_id, [])] != [t for _, _, t in after.get(list_id, [])]:
            return File.objects.filter(pk=list_id).values_list("name", flat=True).first() or "a list"
    return ""
