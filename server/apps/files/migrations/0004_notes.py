import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("files", "0003_file_deleted_at"),
    ]

    operations = [
        migrations.AlterField(
            model_name="file",
            name="kind",
            field=models.CharField(
                choices=[("list", "List"), ("note", "Note"), ("attachment", "Attachment")], max_length=16
            ),
        ),
        migrations.AddField(
            model_name="revision",
            name="sha256",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.CreateModel(
            name="NoteMeta",
            fields=[
                (
                    "file",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="note_meta",
                        serialize=False,
                        to="files.file",
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("parser_version", models.PositiveIntegerField()),
                ("frontmatter", models.JSONField(default=dict)),
                ("frontmatter_valid", models.BooleanField(default=True)),
            ],
        ),
        migrations.CreateModel(
            name="Link",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("target_path", models.TextField()),
                ("subpath", models.TextField(blank=True, default="")),
                ("alias", models.TextField(blank=True, default="")),
                ("embed", models.BooleanField(default=False)),
                ("position", models.PositiveIntegerField()),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="links_out", to="files.file"
                    ),
                ),
                (
                    "target",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="links_in",
                        to="files.file",
                    ),
                ),
            ],
            options={
                "ordering": ["source", "position"],
            },
        ),
        migrations.CreateModel(
            name="Tag",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.TextField()),
                ("key", models.TextField(db_index=True)),
                ("in_frontmatter", models.BooleanField(default=False)),
                ("in_body", models.BooleanField(default=False)),
                (
                    "file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="tags", to="files.file"
                    ),
                ),
            ],
            options={
                "ordering": ["file", "key"],
                "constraints": [models.UniqueConstraint(fields=("file", "key"), name="tag_unique_key")],
            },
        ),
    ]
