"""Searching notes: full text, tags, and path, over what the person can open.

Search sees exactly what apps.files.sharing.visible_files does: your own
notes and files, and those others share with you (under Shared/<owner>/).
Lists aren't searched, and deleted files never show up.

Files (images, PDFs) are found by their name and their tags: the ones
stored on them, and the ones of the notes that embed them (apps.files.tags),
so a photo in a #trip note turns up under #trip. Their contents aren't
searched yet.

- query: words, matched with English stemming ("running" finds "run").
  Web-search syntax works: "exact phrase", -excluded, or. Title and
  aliases count most, then tags and headings, then folder names, then
  the body. Empty means every note, most recently changed first.
- tags: the note must have every one. A tag also matches its nested tags,
  as in Obsidian: "project" finds #project/vjournal. Case doesn't matter.
- path: only notes in this folder (or below it), as you see paths.
- since: only notes changed at or after this time.
- order: "relevance" (the default) or "recent", most recently changed
  first. Without a query, it's always recent.

Words and meaning both count. Full-text search finds notes with the
words; semantic search (apps.files.semantic) finds passages that mean
something close, in other words or none of the same ones ("burned out"
finds a note about being exhausted at work). The two rankings are merged
with reciprocal rank fusion, so a note high in either ranks high, and one
in both ranks higher. A query with "quotes" or -excluded words asks for
exact words, so it's words only: meaning would bring back what -excluded
left out.

Full-text matching needs Postgres (notes.index_note builds the tsvector
there), and so does meaning (pgvector), which is on only when
settings.EMBEDDING_MODEL names a model. On SQLite, used in development,
the query matches file names only.

Snippets come from the note's text in the file store, not from Postgres,
which never holds file contents. A note found only by meaning has no words
to mark; its snippet is the passage that matched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db import connection
from django.db.models import Exists, F, OuterRef, Q

from . import notefmt, semantic, sharing
from . import tags as file_tags
from .models import File, NoteMeta, Tag
from .notes import SEARCH_CONFIG, note_title
from .storage import get_store

MAX_LIMIT = 50
# How many notes each ranking contributes before they're merged.
CANDIDATES = 50
# Reciprocal rank fusion's constant: a note's score is the sum, over the
# rankings it's in, of 1 / (RRF_K + its rank there). 60 is the usual value;
# it keeps the top few of either ranking from swamping the other.
RRF_K = 60
# "quoted phrase" or -excluded, which want exact words (see above).
_EXACT = re.compile(r'"|(?:^|\s)-\S')
_HEADING_LINE = re.compile(r"^[ \t]*#{1,6}[ \t].*$", re.MULTILINE)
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
            "kind": file.kind,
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


def search(
    user,
    query: str = "",
    *,
    tags=(),
    path: str | None = None,
    since=None,
    order: str = "relevance",
    limit: int = 10,
    files: bool = True,
) -> list[Hit]:
    """Notes, and files unless `files` is False."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    query = (query or "").strip()
    kinds = (File.Kind.NOTE, File.Kind.ATTACHMENT) if files else (File.Kind.NOTE,)
    entries = {e.file.id: e for e in sharing.visible_files(user, kinds=kinds)}
    if path and (folder := path.strip().strip("/").casefold()):
        entries = {
            k: e for k, e in entries.items() if e.path.casefold() == folder or e.path.casefold().startswith(folder + "/")
        }
    readable_notes = {k for k, e in entries.items() if e.file.kind == File.Kind.NOTE}
    found_files = _files(entries, readable_notes, query, tags, since)
    entries_tags = {file_id: names for file_id, names, _ in found_files}
    file_ids = [file_id for file_id, _, _ in found_files]

    metas = NoteMeta.objects.filter(file_id__in=readable_notes)
    for tag in tags or ():
        key = notefmt.tag_key(tag.strip().lstrip("#"))
        if key:
            tagged = Tag.objects.filter(file=OuterRef("file")).filter(Q(key=key) | Q(key__startswith=key + "/"))
            metas = metas.filter(Exists(tagged))
    if since is not None:
        metas = metas.filter(file__updated_at__gte=since)

    full_text = bool(query) and connection.vendor == "postgresql"
    worded: set = set()
    closest: dict = {}
    if full_text:
        q = SearchQuery(query, search_type="websearch", config=SEARCH_CONFIG)
        ranked = metas.filter(search=q).annotate(rank=SearchRank(F("search"), q)).order_by("-rank", "-file__updated_at")
        keyword = list(ranked.values_list("file_id", flat=True)[:CANDIDATES])
        worded = set(keyword)
        if not _EXACT.search(query):
            closest = semantic.closest(metas.values("file_id"), query, CANDIDATES)
        ranked_ids = _fuse(keyword, list(closest), file_ids)
        frontmatters = dict(metas.filter(file_id__in=ranked_ids).values_list("file_id", "frontmatter"))
        ids = ranked_ids
    else:
        for word in query.split():
            metas = metas.filter(file__name__icontains=word)
        frontmatters = dict(metas.order_by("-file__updated_at").values_list("file_id", "frontmatter")[:limit])
        ids = list(frontmatters) + file_ids
        order = "recent"
    if order == "recent":
        ids = sorted(ids, key=lambda i: entries[i].file.updated_at, reverse=True)
    ids = ids[:limit]

    tag_names: dict = {}
    notes_shown = [i for i in ids if i in frontmatters]
    for file_id, name in Tag.objects.filter(file_id__in=notes_shown).values_list("file_id", "name"):
        tag_names.setdefault(file_id, []).append(name)
    tag_names.update(entries_tags)

    texts = dict(zip(notes_shown, get_store().get_many([entries[i].file.storage_key for i in notes_shown]))) if query else {}
    hits = []
    for file_id in ids:
        entry = entries[file_id]
        if file_id not in frontmatters:  # a file: its name is its title
            hits.append(Hit(entry, entry.file.name, tag_names.get(file_id, []), ""))
            continue
        if not query:
            snippet = ""
        elif file_id in closest and file_id not in worded:
            snippet = _passage(texts[file_id], closest[file_id], entry.file.revision) or _snippet(texts[file_id], query, False)
        else:
            snippet = _snippet(texts[file_id], query, full_text)
        hits.append(Hit(entry, note_title(entry.file, frontmatters[file_id]), tag_names.get(file_id, []), snippet))
    return hits


def _files(entries, readable_notes, query: str, tags, since) -> list[tuple]:
    """The files (not notes) that match: [(id, tag names, updated_at)], most
    recently changed first. Every word must be in the name or a tag; every
    tag filter must match one of its tags, nested ones included."""
    candidates = [e for e in entries.values() if e.file.kind == File.Kind.ATTACHMENT]
    if since is not None:
        candidates = [e for e in candidates if e.file.updated_at >= since]
    if not candidates:
        return []
    names = file_tags.file_tags([e.file.id for e in candidates], readable_notes)
    wanted = [k for k in (notefmt.tag_key(t.strip().lstrip("#")) for t in tags or ()) if k]
    words = [w.casefold() for w in query.split() if not w.startswith("-") and w.strip('"')]
    out = []
    for entry in candidates:
        own = names.get(entry.file.id, [])
        keys = [notefmt.tag_key(n) for n in own]
        if any(not any(k == key or k.startswith(key + "/") for k in keys) for key in wanted):
            continue
        haystack = [entry.file.name.casefold(), *keys]
        if any(not any(w.strip('"') in h for h in haystack) for w in words):
            continue
        out.append((entry.file.id, own, entry.file.updated_at))
    out.sort(key=lambda row: row[2], reverse=True)
    return out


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
    return _shorten(body)


def _passage(data: bytes, chunk, revision: int) -> str:
    """The passage a semantic match found, if it's from this revision,
    without its heading."""
    if chunk.revision != revision:
        return ""
    text = data.decode("utf-8", errors="replace").replace("\x00", "")
    return _shorten(plain_text(_HEADING_LINE.sub("", text[chunk.start : chunk.end])))


def _fuse(*rankings) -> list:
    """Reciprocal rank fusion: the ids of every ranking, best first."""
    scores: dict = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            scores[key] = scores.get(key, 0) + 1 / (RRF_K + rank + 1)
    return sorted(scores, key=lambda key: -scores[key])


def _shorten(text: str) -> str:
    snippet = " ".join(text.split())
    if len(snippet) <= SNIPPET_CHARS:
        return snippet
    # Cut without leaving half a <mark> tag, or one left open.
    snippet = re.sub(r"<[^>]*$", "", snippet[:SNIPPET_CHARS]).rstrip()
    if snippet.count("<mark>") > snippet.count("</mark>"):
        snippet += "</mark>"
    return snippet + "…"
