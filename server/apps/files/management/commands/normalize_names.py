"""Bring everyone's files in line with the name rules (vTodo #360): daily
notes named by date, no characters names can't have, one file per name.
Links to renamed files are rewritten. See apps.files.normalize.

    python manage.py normalize_names --dry-run
    python manage.py normalize_names
    python manage.py normalize_names --owner aaron
    python manage.py normalize_names --owner aaron --rename "Blog Posts/Posts/PADD.md=PADD (blog post).md"

Safe to run again: once the names are in line, it changes nothing.
"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.files.normalize import normalize
from apps.files.sharing import UnknownUser, find_user
from apps.users.models import User


class Command(BaseCommand):
    help = "Rename files to follow the name rules and fix links to them."

    def add_arguments(self, parser):
        parser.add_argument("--owner", help="Only this vJournal username.")
        parser.add_argument("--dry-run", action="store_true", help="Report what would change; write nothing.")
        parser.add_argument(
            "--rename",
            action="append",
            default=[],
            metavar="PATH=NAME",
            help="Give this file (its path as the owner sees it) this name first. Needs --owner. Repeatable.",
        )

    def handle(self, *args, owner, dry_run, rename, **options):
        renames = {}
        for pair in rename:
            path, sep, name = pair.partition("=")
            if not sep or not path.strip() or not name.strip():
                raise CommandError(f"--rename takes PATH=NAME, not {pair!r}")
            renames[path.strip()] = name.strip()
        if renames and not owner:
            raise CommandError("--rename needs --owner")
        if owner:
            try:
                users = [find_user(owner)]
            except UnknownUser as exc:
                raise CommandError(str(exc)) from None
        else:
            users = list(User.objects.order_by("username"))
        prefix = "would rename" if dry_run else "renamed"
        for user in users:
            try:
                report = normalize(user, dry_run=dry_run, renames=renames)
            except (ValueError, ValidationError) as exc:
                raise CommandError(str(exc)) from None
            if not (report.renames or report.folders):
                continue
            self.stdout.write(f"{user.username}:")
            for fr in report.folders:
                self.stdout.write(f"  {prefix} folder {fr.old_path} -> {fr.name}")
            for r in report.renames:
                self.stdout.write(f"  {prefix} {r.old_path} -> {r.new_path} ({r.why})")
            for path in report.relinked:
                self.stdout.write(f"  {'would fix' if dry_run else 'fixed'} links in {path}")
            self.stdout.write("  " + ("Dry run, nothing written. " if dry_run else "") + report.summary())
