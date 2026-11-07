"""Import an Obsidian vault as one person's notes and attachments.

    python manage.py import_notes ~/Notes --owner aaron --dry-run
    python manage.py import_notes ~/Notes --owner aaron

Safe to run again and again (from cron, say): unchanged files write
nothing, changed files get a new revision, and files gone from the folder
are soft-deleted (restorable, nothing purged). See apps.files.vault for the
rules. --dry-run reports what would happen and writes nothing.

It only reads the folder. Files changed in vJournal are skipped (and
listed); scripts/push_vault.py writes them to the vault.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.files.sharing import UnknownUser, find_user
from apps.files.vault import VaultError, import_vault


class Command(BaseCommand):
    help = "Import (or re-sync) a folder of Markdown notes and attachments for one owner."

    def add_arguments(self, parser):
        parser.add_argument("source", help="The vault folder, e.g. ~/Notes.")
        parser.add_argument("--owner", required=True, help="vJournal username the files belong to.")
        parser.add_argument("--dry-run", action="store_true", help="Report what would change; write nothing.")
        parser.add_argument(
            "--allow-empty",
            action="store_true",
            help="Run even if the folder has no files (which marks every imported file deleted).",
        )

    def handle(self, *args, source, owner, dry_run, allow_empty, verbosity, **options):
        try:
            user = find_user(owner)
        except UnknownUser as exc:
            raise CommandError(str(exc)) from None
        try:
            report = import_vault(source, user, dry_run=dry_run, allow_empty=allow_empty)
        except VaultError as exc:
            raise CommandError(str(exc)) from None

        prefix = "would be " if dry_run else ""
        if verbosity >= 2:
            for label, paths in (("created", report.created), ("updated", report.updated)):
                for path in paths:
                    self.stdout.write(f"{prefix}{label}: {path}")
        # Always listed: these are the ones worth a look.
        for path in report.restored:
            self.stdout.write(f"{prefix}restored: {path}")
        for path in report.deleted:
            self.stdout.write(f"{prefix}deleted: {path}")
        for path, why in report.skipped:
            self.stderr.write(f"skipped: {path} ({why})")
        self.stdout.write(("Dry run, nothing written. " if dry_run else "") + report.summary())
