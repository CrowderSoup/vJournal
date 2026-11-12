"""Import a folder of Markdown notes and attachments (an old Obsidian vault,
say) as one person's files.

    python manage.py import_notes ~/Notes --owner aaron --dry-run
    python manage.py import_notes ~/Notes --owner aaron
    python manage.py import_notes vault.zip --owner aaron

Only adds: it never changes or deletes anything already in vJournal, so it's
safe to run again. See apps.files.importing for the rules. --dry-run reports
what would happen and writes nothing.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.files.importing import CantImport, import_folder, import_zip
from apps.files.sharing import UnknownUser, find_user


class Command(BaseCommand):
    help = "Import a folder of Markdown notes and attachments for one owner."

    def add_arguments(self, parser):
        parser.add_argument("source", help="The folder, e.g. ~/Notes, or a zip of one.")
        parser.add_argument("--owner", required=True, help="vJournal username the files belong to.")
        parser.add_argument("--dry-run", action="store_true", help="Report what would change; write nothing.")

    def handle(self, *args, source, owner, dry_run, verbosity, **options):
        try:
            user = find_user(owner)
        except UnknownUser as exc:
            raise CommandError(str(exc)) from None
        try:
            run = import_zip if source.lower().endswith(".zip") else import_folder
            report = run(source, user, dry_run=dry_run)
        except CantImport as exc:
            raise CommandError(str(exc)) from None

        if verbosity >= 2:
            prefix = "would be " if dry_run else ""
            for path in report.created:
                self.stdout.write(f"{prefix}created: {path}")
        for change in report.renamed:
            self.stdout.write(f"renamed: {change}")
        for path, why in report.skipped:
            self.stderr.write(f"skipped: {path} ({why})")
        self.stdout.write(("Dry run, nothing written. " if dry_run else "") + report.summary())
