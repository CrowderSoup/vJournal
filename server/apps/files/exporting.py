"""One person's export: their notes, lists and attachments as a zip of
plain files that any Markdown editor, Obsidian included, opens as a folder.

- Every live file the person owns, at the top level under its name. Names
  are unique per owner (apps.files.names), so nothing clashes, and a
  [[wikilink]] in a note finds its target the way it does in vJournal.
- Notes and attachments are their current bytes, untouched.
- A list is already a Markdown checklist with `type: list` frontmatter
  (apps.files.listfmt), so it goes out as "<name>.md": Obsidian shows it as
  a checklist, and apps.files.importing turns it back into a list.
- Each entry's modified time is the file's updated_at.

Left out, because a folder of files can't hold them: sharing, folders
(which are only for sharing), revisions, deleted files, and what other
people share with you (it's theirs to export).

The admin command export_files is the other export: every person's files in
one tar.gz, for backups.
"""

from __future__ import annotations

import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC

from django.core import signing

from . import names
from .models import File
from .services import LIST_SUFFIX
from .storage import get_store

NOTE_SUFFIX = ".md"
# How long a download link from export_link works.
LINK_MAX_AGE = 60 * 60
_LINK_SALT = "vjournal.export"
# Spool to disk past this, so a big export doesn't sit in memory.
_SPOOL_BYTES = 16 * 1024 * 1024
# The earliest time a zip entry can hold.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


@dataclass
class Entry:
    name: str  # its name in the zip
    file: File


def entries(owner) -> list[Entry]:
    """What goes in the owner's export, in name order."""
    files = sorted(
        File.objects.filter(owner=owner, deleted_at__isnull=True),
        key=lambda f: names.key(f.name),
    )
    taken = {names.key(f.name) for f in files if f.kind != File.Kind.LIST}
    out = []
    for file in files:
        name = file.name
        if file.kind == File.Kind.LIST:
            name = _free(file.name[: -len(LIST_SUFFIX)] if file.name.endswith(LIST_SUFFIX) else file.name, taken)
            taken.add(names.key(name))
        out.append(Entry(name, file))
    return sorted(out, key=lambda e: names.key(e.name))


def write_zip(owner, stream) -> int:
    """Write the owner's export to a binary stream. Returns how many files
    it holds."""
    store = get_store()
    found = entries(owner)
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry in found:
            info = zipfile.ZipInfo(entry.name, date_time=_zip_time(entry.file.updated_at))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, store.get(entry.file.storage_key))
    return len(found)


def build(owner):
    """The owner's export as a file object at position 0, spooled to disk
    when it's big. The caller closes it."""
    out = tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES)
    write_zip(owner, out)
    out.seek(0)
    return out


def filename(owner, today) -> str:
    return f"vjournal-{owner.username}-{today.isoformat()}.zip"


def link_token(owner) -> str:
    """A token for a download link that works without signing in, for
    LINK_MAX_AGE seconds. It names the owner and nothing else."""
    return signing.dumps({"u": owner.pk}, salt=_LINK_SALT, compress=True)


def owner_for_token(token: str):
    """The person a link token names, or None if it's bad, expired, or
    names someone who can't sign in any more."""
    from django.contrib.auth import get_user_model

    try:
        data = signing.loads(token, salt=_LINK_SALT, max_age=LINK_MAX_AGE)
    except signing.BadSignature:
        return None
    return get_user_model().objects.filter(pk=data.get("u"), is_active=True).first()


def _free(stem: str, taken: set[str]) -> str:
    """"Groceries.md", or a numbered name when a note already has it."""
    name = stem + NOTE_SUFFIX
    n = 2
    while names.key(name) in taken:
        name = f"{stem} {n}{NOTE_SUFFIX}"
        n += 1
    return name


def _zip_time(when) -> tuple:
    t = when.astimezone(UTC).timetuple()[:6]
    return max(t, _ZIP_EPOCH)
