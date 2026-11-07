import io

from django.core.management import call_command


def test_migrations_match_the_models(db):
    # Exits non-zero (SystemExit) if a model change has no migration.
    call_command("makemigrations", "--check", "--dry-run", stdout=io.StringIO(), stderr=io.StringIO())


def test_vault_baseline_backfill(db):
    """0006 gives every live imported note and attachment its own path and
    current hash as the baseline, hashing old revisions that have none."""
    import importlib

    from django.apps import apps

    from apps.files import notes, services
    from apps.files.models import File, Folder, Revision
    from apps.users.models import User

    backfill = importlib.import_module("apps.files.migrations.0006_vault_baseline").backfill
    aaron = User.objects.create_user("aaron")
    folder = Folder.objects.create(owner=aaron, parent=Folder.objects.create(owner=aaron, name="Work"), name="Plans")
    plan = notes.create_file(aaron, folder, "Plan.md", b"v1", ops=[])
    notes.write_file(plan.id, b"v2", ops=[])
    old = notes.create_file(aaron, None, "Old.md", b"old", ops=[])
    Revision.objects.filter(file=old).update(sha256="")
    gone = notes.create_file(aaron, None, "Gone.md", b"x", ops=[])
    notes.mark_deleted(gone)
    groceries = services.create_list(aaron, "Groceries").file

    backfill(apps, None)

    rows = {f.name: (f.vault_path, f.vault_sha256) for f in File.objects.all()}
    assert rows["Plan.md"] == ("Work/Plans/Plan.md", services.sha256(b"v2"))
    assert rows["Old.md"] == ("Old.md", services.sha256(b"old"))
    assert rows["Gone.md"] == (None, "")
    assert rows[groceries.name] == (None, "")
