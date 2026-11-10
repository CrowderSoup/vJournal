"""Reading notes: a note's text, and the notes that link to it.

Everything here works over what the person can open (sharing.visible_files):
their own notes, and notes shared with them under Shared/<owner>/. A note
they can't open is reported as not found, the same as one that doesn't
exist, and links never reveal a file the reader can't open.

A note is named by its id, its path as the reader sees it (the .md is
optional), or the way a [[wikilink]] names it: "Plan" finds Projects/Plan.md
the way Obsidian would, preferring the shortest path. [[brackets]], an
|alias, and a #heading are ignored, so a link copied out of a note works.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from . import sharing
from .models import File, Link, NoteMeta, Tag
from .notes import LinkResolver, note_title
from .paths import PathNotFound
from .storage import get_store

MAX_BACKLINKS = 50
CONTEXT_CHARS = 200


@dataclass
class Vault:
    """What one person can open, by file id: notes and attachments."""

    entries: dict

    @classmethod
    def for_user(cls, user) -> Vault:
        kinds = (File.Kind.NOTE, File.Kind.ATTACHMENT)
        return cls({e.file.id: e for e in sharing.visible_files(user, kinds=kinds)})

    def path(self, file_id) -> str | None:
        entry = self.entries.get(file_id)
        return entry.path if entry else None

    def find_note(self, ref: str) -> sharing.Entry:
        wanted = _strip_link(ref)
        notes = [e for e in self.entries.values() if e.file.kind == File.Kind.NOTE]
        try:
            file_id = uuid.UUID(wanted)
        except ValueError:
            pass
        else:
            if (entry := self.entries.get(file_id)) and entry.file.kind == File.Kind.NOTE:
                return entry
            raise PathNotFound(ref)
        if wanted:
            found = LinkResolver([(e.file, e.path) for e in notes]).resolve(wanted, "")
            if found is not None:
                return self.entries[found.id]
        raise PathNotFound(ref)


def read_note(user, ref: str) -> dict:
    vault = Vault.for_user(user)
    entry = vault.find_note(ref)
    file = entry.file
    meta = NoteMeta.objects.filter(file=file).first()
    frontmatter = meta.frontmatter if meta else {}
    links = [
        {
            "target": link.target_path,
            # Only a file the reader can open; otherwise null, as if unresolved.
            "path": vault.path(link.target_id) if link.target_id else None,
            "subpath": link.subpath,
            "alias": link.alias,
            "embed": link.embed,
        }
        for link in Link.objects.filter(source=file)
    ]
    return {
        **entry.as_dict(),
        "title": note_title(file, frontmatter),
        "updated_at": file.updated_at.isoformat(),
        "frontmatter": frontmatter,
        "tags": list(Tag.objects.filter(file=file).values_list("name", flat=True)),
        "links": links,
        "text": _text(get_store().get(file.storage_key)),
    }


def backlinks(user, ref: str) -> dict:
    """The notes that link to this one, each with the lines that link."""
    vault = Vault.for_user(user)
    return backlinks_in(vault, vault.find_note(ref))


def backlinks_in(vault: Vault, entry: sharing.Entry) -> dict:
    links = [
        link
        for link in Link.objects.filter(target=entry.file).exclude(source=entry.file).order_by("source", "position")
        if link.source_id in vault.entries
    ]
    sources = sorted({link.source_id for link in links}, key=lambda i: vault.entries[i].path.lower())
    more = len(sources) > MAX_BACKLINKS
    sources = sources[:MAX_BACKLINKS]

    titles = {
        m.file_id: note_title(vault.entries[m.file_id].file, m.frontmatter)
        for m in NoteMeta.objects.filter(file_id__in=sources)
    }
    texts = get_store().get_many([vault.entries[i].file.storage_key for i in sources])
    by_source = {i: _text(data) for i, data in zip(sources, texts)}

    results = []
    for source_id in sources:
        source = vault.entries[source_id]
        mentions = [
            {
                "context": _context(by_source[source_id], link.position),
                "subpath": link.subpath,
                "alias": link.alias,
                "embed": link.embed,
            }
            for link in links
            if link.source_id == source_id
        ]
        results.append(
            {
                "id": str(source_id),
                "path": source.path,
                "title": titles.get(source_id, source.file.name),
                "links": mentions,
            }
        )
    return {"note": entry.path, "backlinks": results, "more": more}


def _strip_link(ref: str) -> str:
    """'[[Plan#Goals|the goals]]' -> 'Plan'. Paths and ids pass through."""
    text = (ref or "").strip()
    if text.startswith("![["):
        text = text[1:]
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2]
        text = text.replace("\\|", "|").split("|", 1)[0].split("#", 1)[0]
    return text.strip().strip("/")


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _context(text: str, position: int) -> str:
    """The line holding the link, trimmed around it if it's long."""
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    line = text[start : len(text) if end == -1 else end]
    if len(line.strip()) <= CONTEXT_CHARS:
        return line.strip()
    lo = max(0, position - start - CONTEXT_CHARS // 2)
    hi = lo + CONTEXT_CHARS
    return ("…" if lo else "") + line[lo:hi].strip() + ("…" if hi < len(line) else "")
