import hashlib
import math
import re
import threading

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from apps.files import embedding, notefmt, notes, semantic, sharing
from apps.files.models import EMBEDDING_DIMENSIONS, File, Folder, NoteChunk
from apps.files.search import _fuse, search
from apps.users.models import User

postgres_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="semantic search needs Postgres")

# The fake model's idea of meaning: these words are the same word.
SYNONYMS = {"jog": "run", "jogging": "run", "ran": "run", "running": "run", "exhausted": "tired", "burned": "tired"}


class FakeModel:
    """Bag of words hashed into a vector. Texts sharing words (or synonyms)
    are close; texts sharing none are at distance 1."""

    def __init__(self):
        self.embedded: list[str] = []
        self.batch_sizes: list[int] = []

    def _vector(self, text):
        v = [0.0] * EMBEDDING_DIMENSIONS
        for word in re.findall(r"[a-z]+", text.lower()):
            word = SYNONYMS.get(word, word)
            v[int(hashlib.sha256(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS] += 1
        norm = math.sqrt(sum(x * x for x in v)) or 1
        return [x / norm for x in v]

    def passage_embed(self, texts, batch_size=256):
        self.batch_sizes.append(batch_size)
        self.embedded += texts
        return [self._vector(t) for t in texts]

    def query_embed(self, text):
        return [self._vector(text)]


@pytest.fixture(autouse=True)
def tiny_chunks(monkeypatch):
    # Most tests here use notes of a few words. The minimums that keep real
    # vaults' near-empty sections out have tests of their own below.
    monkeypatch.setattr(embedding, "MIN_CHUNK_CHARS", 0)
    monkeypatch.setattr(embedding, "MIN_CHUNK_WORDS", 1)


@pytest.fixture
def model(settings, monkeypatch):
    settings.EMBEDDING_MODEL = "fake"
    settings.EMBEDDING_MIN_MARGIN = 0.05
    fake = FakeModel()
    monkeypatch.setattr(embedding, "_load", lambda name: fake)
    monkeypatch.setattr(embedding, "_loaded", None)
    # Writes would embed in a background thread after the commit; these
    # tests embed when they choose to.
    monkeypatch.setattr(semantic, "embed_soon", lambda file_id: None)
    return fake


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def note(owner, path, text):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, text.encode(), author=owner, ops=[{"op": "create"}])


def paths(hits):
    return [h.entry.path for h in hits]


@pytest.fixture
def vault(aaron, model):
    note(aaron, "Fitness/Log.md", "# Log\n## Tuesday\nWent jogging by the river. Knees fine.\n")
    note(aaron, "Work/Reflections.md", "# Reflections\nExhausted every evening, dread the laptop.\n")
    note(aaron, "Recipes/Lasagna.md", "---\ntags: [food]\n---\n# Lasagna\nRicotta, basil, noodles.\n")
    semantic.embed_pending()
    return aaron


# --- chunks (pure) -------------------------------------------------------------------


def test_headings_skip_code_and_frontmatter():
    text = "---\ntitle: x\n---\n# One\n```\n# not a heading\n```\n## Two ##\n#tag\n"
    _, body_start = notefmt.split_frontmatter(text)
    found = notefmt.headings(text, body_start)
    assert [(h.level, h.text) for h in found] == [(1, "One"), (2, "Two")]
    assert text[found[0].start : found[0].end] == "# One"


def test_chunks_cut_at_headings_with_the_heading_path_as_context():
    text = "# Log\nIntro line.\n# Week\n## Monday\nGym.\n## Tuesday\nRan 5k.\n# Empty\n"
    found = embedding.chunks(text, 0, "Log")
    assert [c.text for c in found] == [
        "Log\n\n# Log\nIntro line.",  # a heading that repeats the title isn't repeated
        "Log › Week › Monday\n\n## Monday\nGym.",
        "Log › Week › Tuesday\n\n## Tuesday\nRan 5k.",
    ]  # "# Week" and "# Empty" have nothing under them of their own
    assert text[found[2].start : found[2].end] == "## Tuesday\nRan 5k."


def test_chunks_skip_frontmatter():
    text = "---\ntags: [a]\n---\nBody.\n"
    parsed = notefmt.parse(text)
    (chunk,) = embedding.chunks(text, parsed.body_start, "Note")
    assert text[chunk.start : chunk.end] == "Body."


def test_long_sections_are_cut_at_blank_lines_and_capped(monkeypatch):
    para = ("word " * 100).strip()  # 499 characters
    text = "\n\n".join([para] * 7)
    found = embedding.chunks(text, 0, "T")
    assert all(c.end - c.start <= embedding.MAX_CHUNK_CHARS for c in found)
    assert [text[c.start : c.end].count(para) for c in found] == [2, 2, 2, 1]
    assert "".join(text[c.start : c.end] for c in found).replace("\n", "") == text.replace("\n", "")

    monkeypatch.setattr(embedding, "MAX_CHUNKS", 2)
    assert len(embedding.chunks(text, 0, "T")) == 2


def test_short_sections_merge_with_their_neighbours(monkeypatch):
    monkeypatch.setattr(embedding, "MIN_CHUNK_CHARS", 300)
    monkeypatch.setattr(embedding, "MIN_CHUNK_WORDS", 5)
    about = "A self-hosted IndieWeb feed reader with a Star Trek theme, read over Microsub. " * 4
    run = "Easy three miles by the river, then strides and a long cooldown walk home. " * 4
    text = (
        "# PADD\nDate: 2026-10-01\n"  # too short alone: joins what follows
        f"## What it is\n{about}\n"
        "## Briefing\n### Schedule\nFlash mob at eight.\n"  # likewise
        f"### Run\n{run}\n"
        "### From last time\n7 files waiting to be filed.\n"  # short and last: joins what's before
    )
    found = embedding.chunks(text, 0, "PADD")
    # Merged sections keep the headings they share.
    assert [c.text.split("\n")[0] for c in found] == ["PADD", "PADD › Briefing"]
    assert text[found[0].start : found[0].end].startswith("# PADD\nDate: 2026-10-01\n## What it is")
    # "## Briefing" has nothing of its own, so it starts at Schedule; the context still has it.
    assert text[found[1].start : found[1].end].startswith("### Schedule\nFlash mob")
    assert text[found[1].start : found[1].end].endswith("7 files waiting to be filed.")
    assert all(c.end - c.start <= embedding.MAX_CHUNK_CHARS for c in found)


def test_chunks_with_almost_no_words_are_left_out(monkeypatch):
    monkeypatch.setattr(embedding, "MIN_CHUNK_CHARS", 300)
    monkeypatch.setattr(embedding, "MIN_CHUNK_WORDS", 5)
    assert embedding.chunks("# Thursday the 6th\n\n## Todo\n\n- [ ] Figure out whitebard\n- [ ] ", 0, "06") == []
    assert embedding.chunks("Date: 2026-10-01", 0, "PADD") == []
    # Short but real: five words, numbers and checkboxes aside.
    workout = "## Todo\n- [ ] Pushups: 10\n- [ ] Sit-ups: 10, 10\n- [ ] Plank: 30s\n- [ ] Sally ups: 1:30"
    assert len(embedding.chunks(workout, 0, "27")) == 1


def test_one_huge_paragraph_is_cut_at_spaces():
    text = "x" * 10 + " " + "y" * 2000
    found = embedding.chunks(text, 0, "T")
    assert [c.end - c.start for c in found] == [1500, 511]


def test_rank_fusion_rewards_being_in_both():
    assert _fuse(["a", "b", "c"], ["c", "d"]) == ["c", "a", "b", "d"]
    assert _fuse(["a", "b"], []) == ["a", "b"]


# --- index and embeddings (Postgres) -------------------------------------------------


@postgres_only
def test_writing_a_note_chunks_it_and_embedding_fills_them_in(aaron, model):
    log = note(aaron, "Log.md", "# Log\n## Mon\nGym.\n## Tue\nRan.\n")
    chunks = list(NoteChunk.objects.filter(file=log).order_by("ordinal"))
    assert [(c.ordinal, c.revision, c.embedding) for c in chunks] == [(0, 1, None), (1, 1, None)]

    assert semantic.embed_pending().chunks == 2
    assert NoteChunk.objects.filter(file=log, model="fake", embedding__isnull=False).count() == 2
    assert semantic.embed_pending().chunks == 0


@postgres_only
def test_unchanged_sections_keep_their_embeddings(aaron, model):
    log = note(aaron, "Log.md", "# Log\n## Mon\nGym.\n## Tue\nRan.\n")
    semantic.embed_pending()
    model.embedded.clear()

    notes.write_file(log.id, b"# Log\n## Mon\nGym.\n## Tue\nRan.\n## Wed\nSwam.\n", author=aaron, ops=[])
    assert NoteChunk.objects.filter(file=log, embedding__isnull=True).count() == 1
    assert semantic.embed_pending().chunks == 1
    assert model.embedded == ["Log › Wed\n\n## Wed\nSwam."]


@postgres_only
def test_a_write_embeds_its_note_after_commit(aaron, model, monkeypatch, django_capture_on_commit_callbacks):
    queued = []
    monkeypatch.setattr(semantic, "embed_soon", queued.append)
    with django_capture_on_commit_callbacks(execute=True):
        log = note(aaron, "Log.md", "Gym.\n")
    assert queued == [log.id]


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_the_background_thread_embeds_and_exits(settings, monkeypatch):
    settings.EMBEDDING_MODEL = "fake"
    monkeypatch.setattr(embedding, "_load", lambda name: FakeModel())
    monkeypatch.setattr(embedding, "_loaded", None)
    aaron = User.objects.create_user("aaron")
    log = note(aaron, "Log.md", "Gym.\n")  # commits, then embed_soon starts the thread

    worker = semantic._worker
    assert isinstance(worker, threading.Thread)
    worker.join(timeout=10)
    assert semantic._worker is None
    assert NoteChunk.objects.get(file=log).model == "fake"


@postgres_only
def test_embed_notes_command(vault, capsys):
    NoteChunk.objects.update(embedding=None, model="")
    call_command("embed_notes")
    assert "embedded 3 chunks of 3 with fake" in capsys.readouterr().out
    call_command("embed_notes")
    assert "embedded 0 chunks" in capsys.readouterr().out
    call_command("embed_notes", "--all")
    assert "embedded 3 chunks" in capsys.readouterr().out


@postgres_only
def test_embedding_uses_small_batches(aaron, model, settings):
    # fastembed's default batch of 256 long chunks took about 2 GB and got
    # the process killed in production.
    note(aaron, "Log.md", "Gym.\n")
    semantic.embed_pending()
    assert model.batch_sizes == [settings.EMBEDDING_BATCH_SIZE] == [8]


@postgres_only
def test_a_note_that_fails_is_skipped_and_the_rest_are_embedded(aaron, model, monkeypatch):
    good = note(aaron, "Good.md", "Gym.\n")
    bad = note(aaron, "Bad.md", "Swam.\n")
    passage_embed = model.passage_embed

    def flaky(texts, batch_size=256):
        if any("Swam" in t for t in texts):
            raise RuntimeError("out of cheese")
        return passage_embed(texts, batch_size)

    monkeypatch.setattr(model, "passage_embed", flaky)
    seen = []
    result = semantic.embed_pending(progress=lambda done, total: seen.append((done, total)))
    assert result.chunks == 1
    assert [(file_id, str(e)) for file_id, e in result.failed] == [(bad.id, "embedding failed: out of cheese")]
    assert seen == [(1, 2), (2, 2)]
    assert NoteChunk.objects.get(file=good).model == "fake"
    assert NoteChunk.objects.get(file=bad).embedding is None


@postgres_only
def test_embed_notes_reports_failures_and_exits_non_zero(aaron, model, monkeypatch, capsys):
    note(aaron, "Bad.md", "Swam.\n")
    monkeypatch.setattr(model, "passage_embed", lambda texts, batch_size=256: 1 / 0)
    with pytest.raises(CommandError, match="1 notes couldn't be embedded"):
        call_command("embed_notes")
    captured = capsys.readouterr()
    assert "1/1 notes" in captured.out
    assert "couldn't embed note" in captured.err


@postgres_only
def test_a_model_that_wont_load_stops_embed_notes(aaron, model, monkeypatch):
    note(aaron, "Log.md", "Gym.\n")

    def broken(name):
        raise embedding.Unavailable("no model here")

    monkeypatch.setattr(embedding, "_load", broken)
    with pytest.raises(CommandError, match="no model here"):
        call_command("embed_notes")


def test_embed_notes_does_nothing_when_off(db, capsys):
    call_command("embed_notes")
    assert "semantic search is off" in capsys.readouterr().out


@postgres_only
def test_reindex_builds_chunks_for_notes_from_before(vault):
    NoteChunk.objects.all().delete()
    call_command("reindex_notes", "--all")
    assert NoteChunk.objects.count() == 3


# --- search by meaning (Postgres) ---------------------------------------------------


@postgres_only
def test_meaning_finds_notes_without_the_words(vault):
    (hit,) = search(vault, "burned out")
    assert hit.entry.path == "Reflections.md"
    assert hit.snippet == "Exhausted every evening, dread the laptop."  # the passage, nothing to mark


@postgres_only
def test_words_and_meaning_merge(vault):
    note(vault, "Running shoes.md", "# Running shoes\nNeed new ones.\n")
    semantic.embed_pending()
    hits = search(vault, "running")
    # Both have "running" (stemmed); only the log means it by "jogging".
    assert set(paths(hits)) == {"Running shoes.md", "Log.md"}
    log = next(h for h in hits if h.entry.path == "Log.md")
    assert log.snippet == "Went jogging by the river. Knees fine."


@postgres_only
def test_a_word_match_keeps_its_marked_snippet(vault):
    (hit,) = search(vault, "river")
    assert "<mark>river</mark>" in hit.snippet


@postgres_only
def test_quotes_and_exclusions_mean_words_only(vault):
    assert search(vault, '"burned out"') == []
    assert search(vault, "burned -laptop") == []


@postgres_only
def test_a_match_must_stand_out_from_the_median(vault, settings):
    # "tired" shares a word with one of three notes; the others are at
    # distance 1, so the median is 1.
    settings.EMBEDDING_MIN_MARGIN = 0.5
    assert search(vault, "tired") == []  # one word in a longer passage isn't 0.5 closer
    settings.EMBEDDING_MIN_MARGIN = 0.05
    assert paths(search(vault, "tired")) == ["Reflections.md"]
    # Equally far from everything: nothing stands out, so nothing counts.
    assert search(vault, "kayak") == []


@postgres_only
def test_filters_apply_to_meaning_too(vault):
    assert search(vault, "burned out", path="Fitness") == []
    assert search(vault, "burned out", tags=["food"]) == []


@postgres_only
def test_meaning_sees_only_what_you_can_open(vault, avery):
    assert search(avery, "burned out") == []
    sharing.share(vault, Folder.objects.get(owner=vault, name="Work"), "avery", "read")
    assert paths(search(avery, "burned out")) == ["Shared/aaron/Work/Reflections.md"]

    notes.mark_deleted(File.objects.get(owner=vault, name="Reflections.md"))
    assert search(vault, "burned out") == []


@postgres_only
def test_an_unavailable_model_means_words_only(vault, monkeypatch):
    def broken(text):
        raise embedding.Unavailable("no model")

    monkeypatch.setattr(embedding, "embed_query", broken)
    assert search(vault, "burned out") == []
    assert paths(search(vault, "river")) == ["Log.md"]


@postgres_only
def test_off_means_words_only(vault, settings):
    settings.EMBEDDING_MODEL = ""
    assert search(vault, "burned out") == []


@postgres_only
def test_similar_notes_are_close_in_meaning(aaron, model):
    run = note(aaron, "Run.md", "# Run\nJogging by the river again, knees fine, river jogging.\n")
    note(aaron, "Log.md", "# Log\nWent jogging by the river. Knees fine.\n")
    note(aaron, "Lasagna.md", "# Lasagna\nRicotta, basil, noodles.\n")
    note(aaron, "Taxes.md", "# Taxes\nForms, receipts, deadlines.\n")
    note(aaron, "Garden.md", "# Garden\nTomatoes, beans and weeds.\n")
    semantic.embed_pending()
    ids = set(File.objects.filter(owner=aaron).values_list("id", flat=True))
    found = semantic.similar(run, ids)
    assert found and File.objects.get(pk=found[0]).name == "Log.md"
    assert run.id not in found
    assert semantic.similar(run, set()) == []
