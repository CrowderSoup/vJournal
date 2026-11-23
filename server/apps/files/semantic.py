"""Semantic search's index: notes cut into chunks (apps.files.embedding),
each with its embedding, and finding the chunks closest to a query.

A note's chunks are rebuilt with the rest of its index (notes.index_note),
in the same transaction, without embeddings. Embedding runs after the
commit in one background thread per process, so a write never waits for
the model, or holds its row lock while the model runs. manage.py
embed_notes fills in whatever that missed (a process that exited first, a
model that failed to load). A chunk whose text didn't change keeps its
embedding across revisions.

Postgres only, like full-text search.
"""

from __future__ import annotations

import logging
import threading
from typing import NamedTuple

from django.conf import settings
from django.db import close_old_connections, connection, connections, transaction
from django.db.models import Aggregate, FloatField, Q
from pgvector.django import CosineDistance

from . import embedding, notefmt, notes
from .models import File, NoteChunk
from .storage import get_store

log = logging.getLogger(__name__)


def index_chunks(file: File, text: str, parsed: notefmt.ParsedNote) -> None:
    """Replace the note's chunks with its current text's, reusing
    embeddings whose text is unchanged. Call inside index_note's transaction."""
    found = embedding.chunks(text, parsed.body_start, notes.note_title(file, parsed.frontmatter))
    model = embedding.model_name()
    kept = {}
    if model:
        kept = dict(
            NoteChunk.objects.filter(file=file, model=model, embedding__isnull=False).values_list("sha256", "embedding")
        )
    NoteChunk.objects.filter(file=file).delete()
    NoteChunk.objects.bulk_create(
        NoteChunk(
            file=file,
            revision=file.revision,
            ordinal=i,
            start=chunk.start,
            end=chunk.end,
            sha256=chunk.sha256,
            model=model if chunk.sha256 in kept else "",
            embedding=kept.get(chunk.sha256),
        )
        for i, chunk in enumerate(found)
    )
    if model and any(chunk.sha256 not in kept for chunk in found):
        file_id = file.id
        transaction.on_commit(lambda: embed_soon(file_id))


def _missing(model: str) -> Q:
    return Q(embedding__isnull=True) | ~Q(model=model)


class Embedded(NamedTuple):
    chunks: int  # chunks embedded
    failed: list  # (file_id, error) for notes that couldn't be


def _release_connection() -> None:
    """Return a pooled Postgres connection before slow CPU/network work
    (ONNX model load/inference, S3 fetches), unless inside a transaction."""
    if connection.vendor == "postgresql" and not connection.in_atomic_block:
        close_old_connections()


def embed_pending(file_ids=None, *, progress=None) -> Embedded:
    """Embed the chunks that have no embedding from the current model, of
    these notes or of every note. A note that fails is logged and skipped,
    so one bad note doesn't stop the rest. Raises embedding.Unavailable if
    the model itself can't load. `progress(notes_done, notes_total)` is
    called after each note."""
    model = embedding.model_name()
    if not model:
        return Embedded(0, [])
    pending = NoteChunk.objects.filter(_missing(model), file__deleted_at__isnull=True)
    if file_ids is not None:
        pending = pending.filter(file_id__in=file_ids)
    todo = sorted(set(pending.values_list("file_id", flat=True)), key=str)
    if not todo:
        return Embedded(0, [])
    _release_connection()
    embedding.load()
    done, failed = 0, []
    for i, file_id in enumerate(todo, 1):
        try:
            done += _embed_file(file_id, model)
        except Exception as e:
            log.exception("couldn't embed note %s", file_id)
            failed.append((file_id, e))
        if progress:
            progress(i, len(todo))
    return Embedded(done, failed)


def _embed_file(file_id, model: str) -> int:
    file = File.objects.filter(pk=file_id).first()
    if file is None:
        return 0
    rows = list(NoteChunk.objects.filter(_missing(model), file=file, revision=file.revision))
    if not rows:
        return 0
    storage_key = file.storage_key
    _release_connection()
    # The chunks' text is worked out again from the note: Postgres has only
    # offsets. A row whose text isn't found is from a revision that's being
    # replaced; the next index_note makes its own.
    text = get_store().get(storage_key).decode("utf-8", errors="replace")
    parsed = notefmt.parse(text)
    by_sha = {
        c.sha256: c for c in embedding.chunks(text, parsed.body_start, notes.note_title(file, parsed.frontmatter))
    }
    rows = [row for row in rows if row.sha256 in by_sha]
    for row, vector in zip(rows, embedding.embed_documents([by_sha[row.sha256].text for row in rows])):
        row.embedding = vector
        row.model = model
    # Rows deleted meanwhile (a newer revision came in) just don't update.
    NoteChunk.objects.bulk_update(rows, ["embedding", "model"])
    return len(rows)


_pending: set = set()
_worker: threading.Thread | None = None
_lock = threading.Lock()


def embed_soon(file_id) -> None:
    """Embed the note's missing chunks in this process's background thread."""
    global _worker
    with _lock:
        _pending.add(file_id)
        if _worker is None:
            _worker = threading.Thread(target=_work, name="embed-notes", daemon=True)
            _worker.start()


def _work() -> None:
    global _worker
    while True:
        with _lock:
            if not _pending:
                _worker = None
                return
            file_ids = list(_pending)
            _pending.clear()
        try:
            embed_pending(file_ids)
        except Exception:
            log.exception("embedding notes failed; manage.py embed_notes fills them in")
        finally:
            connections.close_all()  # this thread's connections only


class _Median(Aggregate):
    template = "percentile_cont(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()


def closest(file_ids, query: str, limit: int) -> dict:
    """file_id -> its chunk closest to the query, among these notes (a
    queryset of ids), closest first. Empty if the model is off or
    unavailable.

    Vector search always finds *something*, and how close counts as a match
    depends on the query: nonsense ("asdfgh qwerty") is about as close to
    everything as a real query is to its best matches. What a real match
    has is distance from the crowd. So a chunk counts only if it's at least
    settings.EMBEDDING_MIN_MARGIN closer to the query than the median chunk
    is. On a 1,300-chunk vault that kept every nonsense query to nothing,
    where a fixed cutoff let one through to 127 notes.
    """
    if not embedding.enabled():
        return {}
    _release_connection()
    try:
        vector = embedding.embed_query(query)
    except embedding.Unavailable:
        log.warning("semantic search unavailable; keyword only", exc_info=True)
        return {}
    embedded = NoteChunk.objects.filter(model=embedding.model_name(), embedding__isnull=False)
    # Over every embedded chunk, not only these notes: a folder or tag
    # filter can leave too few for a steady median. It's one number, and
    # says nothing about any note.
    median = embedded.aggregate(median=_Median(CosineDistance("embedding", vector)))["median"]
    if median is None:
        return {}
    rows = (
        embedded.filter(file_id__in=file_ids)
        .annotate(distance=CosineDistance("embedding", vector))
        .filter(distance__lte=median - settings.EMBEDDING_MIN_MARGIN)
        .defer("embedding")
        .order_by("distance")[: limit * 4]
    )
    best: dict = {}
    for row in rows:
        best.setdefault(row.file_id, row)
    return dict(list(best.items())[:limit])


def similar(file: File, file_ids, limit: int = 5) -> list:
    """Notes (among file_ids, a queryset or set of ids) closest in meaning
    to this one, closest first, for the note's side panel. The note stands
    for itself by the mean of its chunks' embeddings, and a match must be
    as far from the crowd as a search match (settings.EMBEDDING_MIN_MARGIN
    closer than the median chunk), so a note about nothing in particular
    lists nothing. Empty if the model is off, or the note isn't embedded yet."""
    if not embedding.enabled():
        return []
    model = embedding.model_name()
    own = list(
        NoteChunk.objects.filter(file=file, revision=file.revision, model=model, embedding__isnull=False).values_list(
            "embedding", flat=True
        )
    )
    if not own:
        return []
    size = len(own[0])
    vector = [sum(float(v[i]) for v in own) / len(own) for i in range(size)]
    embedded = NoteChunk.objects.filter(model=model, embedding__isnull=False).exclude(file=file)
    median = embedded.aggregate(median=_Median(CosineDistance("embedding", vector)))["median"]
    if median is None:
        return []
    rows = (
        embedded.filter(file_id__in=file_ids)
        .annotate(distance=CosineDistance("embedding", vector))
        .filter(distance__lte=median - settings.EMBEDDING_MIN_MARGIN)
        .values_list("file_id", flat=True)
        .order_by("distance")[: limit * 4]
    )
    found: list = []
    for file_id in rows:
        if file_id not in found:
            found.append(file_id)
    return found[:limit]


def similar_for(user, file: File, limit: int = 5) -> list:
    """similar(), among the notes `user` can open: [(sharing.Entry, title)]."""
    from . import sharing
    from .models import NoteMeta

    entries = {e.file.id: e for e in sharing.visible_files(user, kinds=(File.Kind.NOTE,))}
    found = [entries[i] for i in similar(file, set(entries) - {file.id}, limit) if i in entries]
    frontmatters = dict(NoteMeta.objects.filter(file_id__in=[e.file.id for e in found]).values_list("file_id", "frontmatter"))
    return [(e, notes.note_title(e.file, frontmatters.get(e.file.id) or {})) for e in found]
