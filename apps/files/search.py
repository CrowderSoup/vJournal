"""Searching notes: full text, tags, and path, over what the person can open.

Search sees exactly what apps.files.sharing.visible_files does: your own
notes, and notes others share with you (under Shared/<owner>/). Lists and
attachments aren't searched, and deleted notes never show up.

- query: words, matched with English stemming ("running" finds "run").
  Web-search syntax works: "exact phrase", -excluded, or. Title and
  aliases count most, then tags and headings, then folder names, then
  the body. Empty means every note, most recently changed first.
- tags: the note must have every one. A tag also matches its nested tags,
  as in Obsidian: "project" finds #project/vjournal. Case doesn't matter.
- path: only notes in this folder (or below it), as you see paths.

Full-text matching needs Postgres (notes.index_note builds the tsvector
there). On SQLite, used in development, the query matches file names only.

Snippets come from the note's text in the file store, not from Postgres,
which never holds file contents.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db import connection
from django.db.models import Exists, F, OuterRef, Q

from . import notefmt, sharing
from .models import File, NoteMeta, Tag
from .notes import SEARCH_CONFIG, note_title
from .storage import get_store

MAX_LIMIT = 50
# Markdown syntax that reads as noise in a one-line snippet.
_PLAIN = [
    (re.compile(r"!\[\[[^\]\n]*\]\]|!\[[^\]\n]*\]\([^)\n]*\)"), ""),  # embeds, images
    (re.compile(r"\[\[[^\]|\n]*\|([^\]\n]+)\]\]"), r"\1"),  # [[target|alias]]
    (re.compile(r"\[\[([^\]#|\n]*)(?:#[^\]\n]*)?\]\]"), r"\1"),  # [[target#heading]]
    (re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)"), r"\1"),  # [text](url)
    (re.compile(r"^[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?:\[.\][ \t]+)?|\d+[.)][ \t]+)", re.M), ""),
    (re.compile(r"\*\*|__|~~|`+|==|%%"), ""),
    (re.compile(r"(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)"), ""),  # *emphasis*
]

SNIPPET_CHARS = 240
# ts_headline: up to two fragments around the matches, each match in
# <mark></mark>. Not **bold**: notes are Markdown and already use it.
HEADLINE_OPTIONS = 'MaxFragments=2, MinWords=6, MaxWords=24, StartSel=<mark>, StopSel=</mark>, FragmentDelimiter=" … "'


@dataclass
class Hit:
    entry: sharing.Entry
    title: str
    tags: list[str]
    snippet: str

    def as_dict(self) -> dict:
        file = self.entry.file
        return {
            "id": str(file.id),
            "path": self.entry.path,
            "title": self.title,
            "tags": self.tags,
            "snippet": self.snippet,
            "owner": file.owner.username,
            "role": self.entry.role,
            "revision": file.revision,
            "updated_at": file.updated_at.isoformat(),
        }


def plain_text(markdown: str) -> str:
    """Markdown with its syntax taken out, for snippets."""
    for pattern, replacement in _PLAIN:
        markdown = pattern.sub(replacement, markdown)
    return markdown


def search(user, query: str = "", *, tags=(), path: str | None = None, limit: int = 10) -> list[Hit]:
    limit = max(1, min(int(limit), MAX_LIMIT))
    query = (query or "").strip()
    entries = {e.file.id: e for e in sharing.visible_files(user, kinds=(File.Kind.NOTE,))}
    if path and (folder := path.strip().strip("/").casefold()):
        entries = {
            k: e for k, e in entries.items() if e.path.casefold() == folder or e.path.casefold().startswith(folder + "/")
        }

    metas = NoteMeta.objects.filter(file_id__in=entries.keys())
    for tag in tags or ():
        key = notefmt.tag_key(tag.strip().lstrip("#"))
        if key:
            tagged = Tag.objects.filter(file=OuterRef("file")).filter(Q(key=key) | Q(key__startswith=key + "/"))
            metas = metas.filter(Exists(tagged))

    full_text = bool(query) and connection.vendor == "postgresql"
    if full_text:
        q = SearchQuery(query, search_type="websearch", config=SEARCH_CONFIG)
        metas = metas.filter(search=q).annotate(rank=SearchRank(F("search"), q)).order_by("-rank", "-file__updated_at")
    else:
        for word in query.split():
            metas = metas.filter(file__name__icontains=word)
        metas = metas.order_by("-file__updated_at")
    rows = list(metas.only("file_id", "frontmatter")[:limit])

    tag_names: dict = {}
    for file_id, name in Tag.objects.filter(file_id__in=[m.file_id for m in rows]).values_list("file_id", "name"):
        tag_names.setdefault(file_id, []).append(name)

    texts = get_store().get_many([entries[m.file_id].file.storage_key for m in rows]) if query else []
    hits = []
    for i, meta in enumerate(rows):
        entry = entries[meta.file_id]
        snippet = _snippet(texts[i], query, full_text) if query else ""
        hits.append(Hit(entry, note_title(entry.file, meta.frontmatter), tag_names.get(meta.file_id, []), snippet))
    return hits


def _snippet(data: bytes, query: str, full_text: bool) -> str:
    text = data.decode("utf-8", errors="replace").replace("\x00", "")
    body = plain_text(text[notefmt.split_frontmatter(text)[1] :])
    if full_text:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT ts_headline(%s::regconfig, %s, websearch_to_tsquery(%s::regconfig, %s), %s)",
                [SEARCH_CONFIG, body, SEARCH_CONFIG, query, HEADLINE_OPTIONS],
            )
            body = cursor.fetchone()[0]
    snippet = " ".join(body.split())
    if len(snippet) <= SNIPPET_CHARS:
        return snippet
    # Cut without leaving half a <mark> tag, or one left open.
    snippet = re.sub(r"<[^>]*$", "", snippet[:SNIPPET_CHARS]).rstrip()
    if snippet.count("<mark>") > snippet.count("</mark>"):
        snippet += "</mark>"
    return snippet + "…"
