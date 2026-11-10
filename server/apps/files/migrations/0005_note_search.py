import django.contrib.postgres.search
from django.db import migrations

# The GIN index is Postgres only, so it isn't in the model's Meta (SQLite,
# used for development and most tests, can't build it).
INDEX = "files_notemeta_search_gin"


def create_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"CREATE INDEX IF NOT EXISTS {INDEX} ON files_notemeta USING gin (search)")


def drop_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP INDEX IF EXISTS {INDEX}")


class Migration(migrations.Migration):

    dependencies = [
        ("files", "0004_notes"),
    ]

    operations = [
        migrations.AddField(
            model_name="notemeta",
            name="search",
            field=django.contrib.postgres.search.SearchVectorField(editable=False, null=True),
        ),
        migrations.RunPython(create_index, drop_index),
    ]
