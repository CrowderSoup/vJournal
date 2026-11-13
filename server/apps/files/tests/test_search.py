import datetime

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from apps.files import notefmt, notes, services, sharing
from apps.files.models import File, Folder, Link, NoteMeta
from apps.files.search import search
from apps.users.models import User

postgres_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="full-text search needs Postgres")


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


def note(owner, path, text, folder_owner=None):
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=folder_owner or owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, text.encode(), author=owner, ops=[{"op": "create"}])


def paths(hits):
    return [h.entry.path for h in hits]


@pytest.fixture
def vault(aaron):
    note(aaron, "Home.md", "# Home\nWhere everything starts. See [[Running log]].\n")
    note(
        aaron,
        "Personal/Fitness/Running log.md",
        "---\ntags: [fitness, health/cardio]\n---\n# Running log\nRan 5k along the river today. Knees fine.\n",
    )
    note(aaron, "Projects/vJournal spec.md", "# vJournal spec\nShared lists and notes. #project/vjournal\n## Search\nRun on Postgres.\n")
    note(aaron, "Projects/Gerald.md", "---\ntitle: Gerald platform\naliases: [The Brain]\n---\nInstallable assistant. #project\n")
    note(aaron, "Projects/diagram.png", "\x89PNG not a note")
    return aaron


# --- everywhere (SQLite too) -------------------------------------------------------


def test_no_query_lists_notes_newest_first(vault):
    hits = search(vault, files=False)
    assert paths(hits)[0] == "Gerald.md"
    assert set(paths(hits)) == {
        "Home.md",
        "Running log.md",
        "vJournal spec.md",
        "Gerald.md",
    }  # not the attachment


def test_tags_must_all_match_and_include_nested_tags(vault):
    assert sorted(paths(search(vault, tags=["project"]))) == ["Gerald.md", "vJournal spec.md"]
    assert paths(search(vault, tags=["#Project/VJournal"])) == ["vJournal spec.md"]
    assert paths(search(vault, tags=["health"])) == ["Running log.md"]
    assert search(vault, tags=["fitness", "project"]) == []
    # "proj" is not a tag, and a prefix of a tag isn't one either.
    assert search(vault, tags=["proj"]) == []


def test_path_keeps_a_shared_folder_and_below(vault, avery):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Personal"), "avery", "read")
    assert paths(search(vault, path="shared/aaron/personal/")) == ["Shared/aaron/Personal/Fitness/Running log.md"]
    assert paths(search(vault, path="Shared/aaron/Personal/Fitness")) == ["Shared/aaron/Personal/Fitness/Running log.md"]
    assert search(vault, path="Shared/aaron/Pers") == []
    # A folder nobody shares isn't a path any more: its notes go by name.
    assert search(vault, path="Projects") == []


def test_titles_come_from_frontmatter_or_the_file_name(vault):
    titles = {h.entry.path: h.title for h in search(vault)}
    assert titles["Gerald.md"] == "Gerald platform"
    assert titles["Home.md"] == "Home"


def test_deleted_and_other_peoples_notes_never_show_up(vault, avery):
    note(avery, "Diary.md", "# Diary\nRan today.\n")
    home = next(f for f in File.objects.filter(owner=vault) if f.path == "Home.md")
    notes.mark_deleted(home)
    assert "Home.md" not in paths(search(vault))
    assert paths(search(avery)) == ["Diary.md"]


def test_notes_shared_with_you_show_up_under_shared(vault, avery):
    projects = Folder.objects.get(owner=vault, name="Projects")
    sharing.share(vault, projects, "avery", "read")
    hits = search(avery)
    assert sorted(paths(hits)) == [
        "Shared/aaron/Projects/Gerald.md",
        "Shared/aaron/Projects/diagram.png",
        "Shared/aaron/Projects/vJournal spec.md",
    ]
    assert {h.entry.role for h in hits} == {"read"}
    assert paths(search(avery, path="Shared/aaron/Projects", tags=["project/vjournal"])) == [
        "Shared/aaron/Projects/vJournal spec.md"
    ]


def test_limit_is_clamped(vault):
    assert len(search(vault, limit=2)) == 2
    assert len(search(vault, limit=0)) == 1
    assert len(search(vault, limit=10_000)) == 5  # four notes and a picture


def test_visible_files_works_out_deep_paths_in_a_few_queries(vault, avery, django_assert_max_num_queries):
    for i in range(20):
        note(vault, f"A/B/C/D/Note {i}.md", "x")
    sharing.share(vault, Folder.objects.get(owner=vault, name="A"), "avery", "read")
    with django_assert_max_num_queries(6):
        entries = sharing.visible_files(vault, kinds=(File.Kind.NOTE,))
    assert "Shared/aaron/A/B/C/D/Note 7.md" in [e.path for e in entries]


def test_lists_are_not_searched(vault):
    services.create_list(vault, "Running shoes")
    assert "Running shoes.list" not in paths(search(vault))


# --- full text (Postgres) ----------------------------------------------------------


@postgres_only
def test_words_match_with_stemming(vault):
    hits = paths(search(vault, "running"))
    assert hits[0] == "Running log.md"  # in the title
    assert set(hits) == {"Running log.md", "vJournal spec.md", "Home.md"}
    assert paths(search(vault, "river")) == ["Running log.md"]


@postgres_only
def test_title_outranks_body(vault):
    note(vault, "Rivers.md", "# Rivers\nA list of them.\n")
    assert paths(search(vault, "river"))[:2] == ["Rivers.md", "Running log.md"]


@postgres_only
def test_aliases_tags_and_folders_are_searchable(vault):
    assert paths(search(vault, "brain")) == ["Gerald.md"]
    assert paths(search(vault, "cardio")) == ["Running log.md"]
    assert paths(search(vault, "fitness"))[0] == "Running log.md"


@postgres_only
def test_web_search_syntax(vault):
    assert paths(search(vault, '"shared lists"')) == ["vJournal spec.md"]
    assert "Running log.md" not in paths(search(vault, "run -river"))
    assert sorted(paths(search(vault, "river or installable"))) == [
        "Gerald.md",
        "Running log.md",
    ]


@postgres_only
def test_snippets_mark_matches_and_skip_frontmatter(vault):
    (hit,) = search(vault, "river")
    assert "<mark>river</mark>" in hit.snippet
    assert "tags:" not in hit.snippet
    assert hit.tags == ["fitness", "health/cardio"]


@postgres_only
def test_combined_with_filters(vault, avery):
    sharing.share(vault, Folder.objects.get(owner=vault, name="Projects"), "avery", "read")
    assert paths(search(vault, "run", path="Shared/aaron/Projects")) == ["Shared/aaron/Projects/vJournal spec.md"]
    assert paths(search(vault, "run", tags=["fitness"])) == ["Running log.md"]


@postgres_only
def test_query_with_only_stop_words_or_punctuation_finds_nothing_without_erroring(vault):
    assert search(vault, "the") == []
    assert search(vault, "!!! & |") == []


@postgres_only
def test_a_new_revision_updates_the_index(vault):
    gerald = next(f for f in File.objects.filter(owner=vault) if f.path == "Projects/Gerald.md")
    notes.write_file(gerald.id, b"# Gerald\nNow about kayaks.\n", author=vault, ops=[{"op": "import"}])
    assert paths(search(vault, "kayak")) == ["Gerald.md"]
    assert search(vault, "installable") == []


# --- reindex_notes --------------------------------------------------------------------


@postgres_only
def test_reindex_notes_builds_missing_search_vectors(vault, capsys):
    NoteMeta.objects.update(search=None, parser_version=1)
    Link.objects.update(target=None)
    assert search(vault, "river") == []

    call_command("reindex_notes")
    assert "re-indexed 4 of 4 notes" in capsys.readouterr().out
    assert paths(search(vault, "river")) == ["Running log.md"]
    assert NoteMeta.objects.filter(parser_version=notefmt.PARSER_VERSION).count() == 4
    assert Link.objects.get(target_path="Running log").target.name == "Running log.md"

    call_command("reindex_notes")
    assert "re-indexed 0 of 4 notes" in capsys.readouterr().out


def test_reindex_notes_all_writes_no_revisions(vault, capsys):
    before = {f.id: f.revision for f in File.objects.all()}
    call_command("reindex_notes", "--all")
    assert "re-indexed 4 of 4 notes" in capsys.readouterr().out
    assert {f.id: f.revision for f in File.objects.all()} == before


def _age(file, days):
    File.objects.filter(pk=file.pk).update(updated_at=timezone.now() - datetime.timedelta(days=days))


def test_since_leaves_out_notes_changed_before_it(aaron):
    _age(note(aaron, "Old.md", "x"), 10)
    note(aaron, "New.md", "x")
    assert paths(search(aaron, since=timezone.now() - datetime.timedelta(days=7))) == ["New.md"]


@postgres_only
def test_order_recent_sorts_matches_by_when_they_changed(aaron):
    _age(note(aaron, "Kayak.md", "# Kayak\nkayak kayak kayak trip\n"), 5)
    note(aaron, "Trip.md", "# Trip\nwent by kayak once\n")
    assert paths(search(aaron, "kayak"))[0] == "Kayak.md"
    assert paths(search(aaron, "kayak", order="recent")) == ["Trip.md", "Kayak.md"]


# --- files beside notes ------------------------------------------------------------


def test_files_are_found_by_name_and_by_tags_stored_or_from_notes(vault, avery):
    from apps.files import tags as file_tags

    diagram = File.objects.get(name="diagram.png")
    photo = note(vault, "beach.jpg", "\xff\xd8 jpeg")
    note(vault, "Trip.md", "# Trip\n#travel/summer\n![[beach.jpg]]\n")
    notes.resolve_links(vault)
    file_tags.add(diagram, ["architecture"])

    def found(**kw):
        return {h.entry.path: h for h in search(vault, **kw)}

    assert "diagram.png" in found(query="diagram")
    assert "diagram.png" in found(query="architecture")
    assert found(tags=["architecture"]).keys() == {"diagram.png"}
    # The photo is a #travel photo because the Trip note embeds it.
    hits = found(tags=["travel"])
    assert hits.keys() == {"Trip.md", "beach.jpg"}
    assert hits["beach.jpg"].tags == ["travel/summer"] and hits["beach.jpg"].title == "beach.jpg"
    assert hits["beach.jpg"].as_dict()["kind"] == "attachment"
    assert "beach.jpg" in found(query="travel")
    assert "beach.jpg" not in found(files=False)
    # Shared alone, the photo doesn't take tags from a note avery can't open.
    sharing.share(vault, photo, "avery", "read")
    shared = {h.entry.path: h for h in search(avery)}
    assert shared["Shared/aaron/beach.jpg"].tags == []
    assert not search(avery, tags=["travel"])


@postgres_only
def test_files_rank_beside_notes_found_by_words(vault):
    from apps.files import tags as file_tags

    file_tags.add(File.objects.get(name="diagram.png"), ["vjournal"])
    found = paths(search(vault, "vjournal"))
    assert "vJournal spec.md" in found and "diagram.png" in found
    assert paths(search(vault, "vjournal", order="recent"))[0] == "diagram.png"
