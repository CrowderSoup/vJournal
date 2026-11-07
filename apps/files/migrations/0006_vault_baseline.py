from django.db import migrations, models


def backfill(apps, schema_editor):
    """Every live note and attachment so far came from the vault, unchanged
    since (nothing wrote notes in vJournal before this), so the vault holds
    what vJournal holds: its path, and its current revision's hash.
    Revisions from before hashes were recorded are hashed from the store,
    so no baseline is left blank."""
    import hashlib

    from apps.files.storage import get_store, revision_key

    Folder = apps.get_model("files", "Folder")
    File = apps.get_model("files", "File")
    Revision = apps.get_model("files", "Revision")

    folders = {f.pk: f for f in Folder.objects.all()}

    def folder_path(folder_id):
        parts = []
        while folder_id is not None:
            folder = folders[folder_id]
            parts.append(folder.name)
            folder_id = folder.parent_id
        return "/".join(reversed(parts))

    digests = {
        (file_id, number): digest
        for file_id, number, digest in Revision.objects.filter(file__kind__in=("note", "attachment")).values_list(
            "file_id", "number", "sha256"
        )
    }
    changed = []
    for file in File.objects.filter(kind__in=("note", "attachment"), deleted_at__isnull=True):
        file.vault_path = f"{folder_path(file.folder_id)}/{file.name}" if file.folder_id else file.name
        digest = digests.get((file.pk, file.revision)) or ""
        if not digest:
            digest = hashlib.sha256(get_store().get(revision_key(file.pk, file.revision))).hexdigest()
        file.vault_sha256 = digest
        changed.append(file)
    File.objects.bulk_update(changed, ["vault_path", "vault_sha256"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0005_note_search"),
    ]

    operations = [
        migrations.AddField(
            model_name="file",
            name="vault_path",
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="file",
            name="vault_sha256",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
