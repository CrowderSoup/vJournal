"""Re-index notes from the file store: frontmatter, links, tags, and search.

    python manage.py reindex_notes          # notes whose index is stale
    python manage.py reindex_notes --all    # every note

A note's index is stale when it was built from an older revision or by an
older notefmt.PARSER_VERSION. Writes no revisions and touches no files; it
reads each note's current revision and rebuilds what Postgres knows about
it. Then every affected owner's links are resolved again.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.files import notefmt, notes
from apps.files.models import File
from apps.files.storage import get_store


class Command(BaseCommand):
    help = "Rebuild the index (links, tags, frontmatter, search) of stale notes from the file store."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Re-index every note, not only stale ones.")

    def handle(self, *args, all, **options):
        files = File.objects.filter(kind=File.Kind.NOTE, deleted_at__isnull=True).select_related("note_meta", "folder")
        stale = [f for f in files if all or not _current(f)]
        owners = set()
        for file in stale:
            with transaction.atomic():
                notes.index_note(file, get_store().get(file.storage_key))
            owners.add(file.owner_id)
        links = sum(notes.resolve_links(owner) for owner in get_user_model().objects.filter(pk__in=owners))
        self.stdout.write(f"re-indexed {len(stale)} of {len(files)} notes, links re-resolved {links}")


def _current(file: File) -> bool:
    meta = getattr(file, "note_meta", None)
    return meta is not None and meta.revision == file.revision and meta.parser_version == notefmt.PARSER_VERSION
