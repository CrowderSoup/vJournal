"""Catch the native sync journal up with every file.

Writes reconcile only what they touch. Run this after anything that bypasses
the tracked models: turning native sync on after writes made while it was off,
a username change, raw SQL. Deploys run it. It's idempotent, and holds the sync
clock for one short chunk at a time so ordinary writes keep going.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.files.syncjournal import reconcile_all


class Command(BaseCommand):
    help = "Bring native sync state up to date for every file."

    def handle(self, *args, **options):
        if not settings.NATIVE_SYNC_ENABLED:
            self.stdout.write("Native sync is off; nothing to reconcile.")
            return

        def progress(done, total):
            if options["verbosity"] > 1 or done == total:
                self.stdout.write(f"Reconciled {done}/{total} files.")

        reconcile_all(progress=progress)
