"""Embed notes' chunks for semantic search.

    python manage.py embed_notes          # chunks with no embedding from the current model
    python manage.py embed_notes --all    # every chunk again

Each write embeds its note in the background (apps.files.semantic); this
fills in what that missed, and after a change of EMBEDDING_MODEL embeds
everything with the new one. Chunks themselves come from reindex_notes,
which runs first. Writes no revisions and touches no files.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.files import embedding, semantic
from apps.files.models import NoteChunk


class Command(BaseCommand):
    help = "Embed notes' chunks for semantic search."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Embed every chunk again, not only missing ones.")

    def handle(self, *args, all, **options):
        if not embedding.enabled():
            self.stdout.write("semantic search is off (no EMBEDDING_MODEL); nothing to do")
            return
        if all:
            NoteChunk.objects.update(embedding=None, model="")
        try:
            done = semantic.embed_pending()
        except embedding.Unavailable as e:
            raise CommandError(str(e)) from e
        self.stdout.write(f"embedded {done} chunks of {NoteChunk.objects.count()} with {embedding.model_name()}")
