import datetime
import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.files import editing, normalize, notes, services
from apps.files.models import ChangeLog, File, Folder, SyncClock
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture(autouse=True)
def journal(settings, db):
    settings.NATIVE_SYNC_ENABLED = True
    SyncClock.objects.get_or_create(pk=1)


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


def legacy(owner, path, text=""):
    """A note the way they were before names were unique: no numbering, and
    no name rules beyond the old ones."""
    folder = None
    *parents, name = path.split("/")
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    file = File.objects.create(owner=owner, folder=folder, name=name, kind=notes.kind_for(name), revision=1)
    notes._put_revision(file, 1, text.encode(), owner, [{"op": "import"}])
    if file.kind == File.Kind.NOTE:
        notes.index_note(file, text.encode())
    return file


def text(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


def test_old_daily_notes_are_named_by_date_and_links_follow(aaron):
    day = legacy(aaron, "Daily/2026/11/10.md", "# Tuesday\n")
    dream = legacy(
        aaron, "Dreams/2026-11-10.md", "Date: [[Daily/2026/11/10|2026-11-10]]\nSee ![[Daily/2026/11/10#Run]].\n"
    )
    notes.resolve_links(aaron)
    edited = timezone.now() - datetime.timedelta(days=3)
    File.objects.filter(pk__in=[day.pk, dream.pk]).update(updated_at=edited)

    report = normalize.normalize(aaron)

    day.refresh_from_db()
    assert day.path == "Daily/2026-11-10.md" and report.renames[0].why == "daily note named by its date"
    assert text(dream) == "Date: [[2026-11-10|2026-11-10]]\nSee ![[2026-11-10#Run]].\n"
    assert dream.links_out.first().target_id == day.id
    # A rename isn't an edit: neither looks recently changed.
    assert set(File.objects.filter(pk__in=[day.pk, dream.pk]).values_list("updated_at", flat=True)) == {edited}
    # Devices hear about the rename.
    assert ChangeLog.objects.filter(user=aaron, metadata__path="Daily/2026-11-10.md").exists()


def test_duplicates_keep_the_oldest_name_and_links_follow_the_rest(aaron):
    first = legacy(aaron, "Archive/Plan.md")
    second = legacy(aaron, "Projects/plan.md")
    groceries = services.create_list(aaron, "Plan")  # Plan.list is a different name
    home = legacy(aaron, "Home.md", "[[Projects/plan]] and [[Archive/Plan|old]] and [[plan.md]]\n")
    notes.resolve_links(aaron)

    normalize.normalize(aaron)

    first.refresh_from_db(), second.refresh_from_db()
    assert (first.name, second.name) == ("Plan.md", "plan 2.md")
    assert File.objects.get(pk=groceries.file.id).name == "Plan.list"
    # Each link still means the note it meant: [[plan.md]] matched
    # Projects/plan.md exactly, so it follows it to "plan 2".
    assert text(home) == "[[plan 2]] and [[Archive/Plan|old]] and [[plan 2.md]]\n"


def test_characters_names_cant_have_are_dropped_or_become_dashes(aaron):
    soup = legacy(aaron, "Recipes/Soup: the recipe.md")
    who = legacy(aaron, "Blog/New job, who dis?.md")
    Folder.objects.create(owner=aaron, name="What? Why")

    report = normalize.normalize(aaron)

    soup.refresh_from_db(), who.refresh_from_db()
    assert (soup.name, who.name) == ("Soup - the recipe.md", "New job, who dis.md")
    assert [f.name for f in report.folders] == ["What Why"]


def test_a_daily_note_keeps_its_date_and_a_namesake_takes_its_folder(aaron):
    dream = legacy(aaron, "Dreams/2026-10-01.md", "Date: [[Daily/2026/10/01|2026-10-01]]\n")  # older
    day = legacy(aaron, "Daily/2026/10/01.md", "Ideas: [[Dreams/2026-10-01#1. Plan|details]]\n")
    notes.resolve_links(aaron)

    normalize.normalize(aaron)

    dream.refresh_from_db(), day.refresh_from_db()
    assert (day.path, dream.path) == ("Daily/2026-10-01.md", "Dreams/Dreams 2026-10-01.md")
    assert text(day) == "Ideas: [[Dreams 2026-10-01#1. Plan|details]]\n"
    assert text(dream) == "Date: [[2026-10-01|2026-10-01]]\n"


def test_renames_name_particular_files_first(aaron):
    project = legacy(aaron, "Projects/PADD.md")
    post = legacy(aaron, "Blog Posts/Posts/PADD.md")
    original = legacy(aaron, "Images/_originals/Shot.png")
    legacy(aaron, "Images/Shot.png")
    home = legacy(aaron, "Home.md", "![[_originals/Shot.png]] [[Blog Posts/Posts/PADD]]\n")
    notes.resolve_links(aaron)

    normalize.normalize(
        aaron,
        renames={"Blog Posts/Posts/PADD.md": "PADD (blog post).md", "Images/_originals/Shot.png": "Shot-original.png"},
    )

    project.refresh_from_db(), post.refresh_from_db(), original.refresh_from_db()
    assert (project.name, post.name, original.name) == ("PADD.md", "PADD (blog post).md", "Shot-original.png")
    assert text(home) == "![[Shot-original.png]] [[PADD (blog post)]]\n"
    with pytest.raises(ValueError, match="not found: Nope.md"):
        normalize.plan(aaron, {"Nope.md": "x.md"})


def test_dry_run_and_running_twice_change_nothing(aaron):
    legacy(aaron, "Daily/2026/11/10.md")
    report = normalize.normalize(aaron, dry_run=True)
    assert [r.new_path for r in report.renames] == ["Daily/2026-11-10.md"]
    assert File.objects.get(owner=aaron).name == "10.md"
    normalize.normalize(aaron)
    assert normalize.normalize(aaron).renames == []


def test_the_command(aaron):
    legacy(aaron, "Daily/2026/11/10.md")
    out = io.StringIO()
    call_command("normalize_names", dry_run=True, stdout=out)
    assert "would rename Daily/2026/11/10.md -> Daily/2026-11-10.md" in out.getvalue()
    out = io.StringIO()
    call_command("normalize_names", owner="aaron", stdout=out)
    assert "renamed Daily/2026/11/10.md -> Daily/2026-11-10.md" in out.getvalue()
    out = io.StringIO()
    call_command("normalize_names", stdout=out)
    assert out.getvalue() == ""
    with pytest.raises(CommandError, match="needs --owner"):
        call_command("normalize_names", rename=["a.md=b.md"])


def test_new_notes_follow_the_rules_without_it(aaron):
    editing.create_note(aaron, "Plan", "")
    assert editing.create_note(aaron, "Projects/plan", "").path == "Projects/plan 2.md"
    assert normalize.normalize(aaron, dry_run=True).renames == []
