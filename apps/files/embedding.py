"""Embeddings for semantic search: cutting a note into sections, and the
local model that turns text into vectors.

The model runs in this process (fastembed: ONNX on the CPU), so a note's
text never leaves the server. settings.EMBEDDING_MODEL names it; empty
turns semantic search off, and search is keyword only. The model loads the
first time it's needed, once per process.

chunks() is pure: no database, no model. apps.files.semantic stores what
it finds.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass

from django.conf import settings

from . import notefmt
from .models import EMBEDDING_DIMENSIONS

# About 375 tokens of English, inside the model's 512. A longer section is
# cut at a blank line, else at a line break or space.
MAX_CHUNK_CHARS = 1500
# A section shorter than this joins its neighbours (up to MAX_CHUNK_CHARS),
# and a chunk with fewer words than MIN_CHUNK_WORDS, even then, is left out:
# it's searched by its words only. A near-empty chunk ("Date: 2026-10-01",
# one to-do) lands close to every query, nonsense included, and measured
# closer to "asdfgh qwerty" (0.37) than real matches were to theirs.
MIN_CHUNK_CHARS = 300
MIN_CHUNK_WORDS = 5
# Guards against a pasted log or dump, as notes.MAX_INDEXED_CHARS does.
MAX_CHUNKS = 300
_WORD = re.compile(r"[^\W\d_]{2,}")
_HEADING_LINE = re.compile(r"^[ \t]*#{1,6}[ \t].*$", re.MULTILINE)


class Unavailable(Exception):
    """The model couldn't be loaded or run."""


@dataclass(frozen=True)
class Chunk:
    start: int  # offsets into the note's text
    end: int
    # What gets embedded: the note's title and the section's headings, then
    # the section, so "## Tuesday" still says which note it's in.
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def chunks(text: str, body_start: int, title: str) -> list[Chunk]:
    """The note's body cut at its headings, each chunk at most
    MAX_CHUNK_CHARS. Short sections are merged with the ones after them
    (or, at the end, before them); a section with nothing under its
    heading is skipped."""
    sections = []  # (start, end, heading path)
    path: list[tuple[int, str]] = []
    pos = body_start
    for heading in notefmt.headings(text, body_start):
        sections.append((pos, heading.start, [t for _, t in path]))
        path = [p for p in path if p[0] < heading.level] + [(heading.level, heading.text)]
        pos = heading.start
    sections.append((pos, len(text), [t for _, t in path]))

    pieces = []  # [start, end, heading path]
    for a, b, headings in sections:
        for start, end in _pieces(text, a, b):
            if not _HEADING_LINE.sub("", text[start:end]).strip():
                continue
            last = pieces[-1] if pieces else None
            if last and last[1] - last[0] < MIN_CHUNK_CHARS and end - last[0] <= MAX_CHUNK_CHARS:
                last[1], last[2] = end, _common(last[2], headings)
            else:
                pieces.append([start, end, headings])
    if len(pieces) > 1:
        before, last = pieces[-2], pieces[-1]
        if last[1] - last[0] < MIN_CHUNK_CHARS and last[1] - before[0] <= MAX_CHUNK_CHARS:
            pieces[-2:] = [[before[0], last[1], _common(before[2], last[2])]]

    found = []
    for start, end, headings in pieces:
        if len(_WORD.findall(_HEADING_LINE.sub("", text[start:end]))) < MIN_CHUNK_WORDS:
            continue
        # A note's # heading is often its title again.
        context = " › ".join([title, *(h for h in headings if h.casefold() != title.casefold())])
        found.append(Chunk(start, end, f"{context}\n\n{text[start:end]}"))
        if len(found) == MAX_CHUNKS:
            break
    return found


def _common(a: list[str], b: list[str]) -> list[str]:
    """The heading path two merged sections share."""
    shared = []
    for x, y in zip(a, b):
        if x != y:
            break
        shared.append(x)
    return shared


def _pieces(text: str, a: int, b: int):
    """text[a:b] in spans of at most MAX_CHUNK_CHARS, trimmed of whitespace."""
    while a < b:
        end = b
        if b - a > MAX_CHUNK_CHARS:
            window = text[a : a + MAX_CHUNK_CHARS]
            cut = window.rfind("\n\n")
            if cut < MAX_CHUNK_CHARS // 3:
                cut = max(window.rfind("\n"), window.rfind(" "))
            if cut < MAX_CHUNK_CHARS // 3:
                cut = MAX_CHUNK_CHARS
            end = a + cut
        start, stop = a, end
        while start < stop and text[start].isspace():
            start += 1
        while stop > start and text[stop - 1].isspace():
            stop -= 1
        if start < stop:
            yield start, stop
        a = end


def enabled() -> bool:
    return bool(settings.EMBEDDING_MODEL)


def model_name() -> str:
    return settings.EMBEDDING_MODEL


def embed_documents(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    try:
        return [list(v) for v in _model().passage_embed(texts, batch_size=settings.EMBEDDING_BATCH_SIZE)]
    except Unavailable:
        raise
    except Exception as e:
        raise Unavailable(f"embedding failed: {e}") from e


def embed_query(text: str) -> list[float]:
    try:
        return list(next(iter(_model().query_embed(text))))
    except Unavailable:
        raise
    except Exception as e:
        raise Unavailable(f"embedding failed: {e}") from e


def load() -> None:
    """Load the model now, raising Unavailable if it can't be."""
    _model()


_loaded: tuple[str, object] | None = None
_lock = threading.Lock()


def _model():
    global _loaded
    name = model_name()
    if not name:
        raise Unavailable("no EMBEDDING_MODEL set")
    with _lock:
        if _loaded is None or _loaded[0] != name:
            _loaded = (name, _load(name))
        return _loaded[1]


def _load(name: str):
    try:
        from fastembed import TextEmbedding

        model = TextEmbedding(name, cache_dir=settings.EMBEDDING_CACHE_DIR or None, threads=settings.EMBEDDING_THREADS)
    except Exception as e:
        raise Unavailable(f"couldn't load {name}: {e}") from e
    if model.embedding_size != EMBEDDING_DIMENSIONS:
        raise Unavailable(f"{name} makes {model.embedding_size}-dimension vectors, not {EMBEDDING_DIMENSIONS}")
    return model
