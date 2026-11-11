"""Empty every folder nobody shares (vTodo #362), moving its files to the
top level with the folder's path as a tag. See apps.files.flatten.

    python manage.py flatten_folders                  # preview: the tags, the folders
    python manage.py flatten_folders --files          # preview, every file too
    python manage.py flatten_folders --owner aaron --apply

Writes nothing without --apply. Safe to run again: once nothing is left in
an unshared folder, it changes nothing.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.files import flatten
from apps.files.sharing import UnknownUser, find_user
from apps.users.models import User


class Command(BaseCommand):
    help = "Move files out of folders nobody shares, tagging them with the folder's path."

    def add_arguments(self, parser):
        parser.add_argument("--owner", help="Only this vJournal username.")
        parser.add_argument("--apply", action="store_true", help="Do it. Without this, only report.")
        parser.add_argument("--files", action="store_true", help="List every file that would move.")

    def handle(self, *args, owner, apply, files, **options):
        if owner:
            try:
                users = [find_user(owner)]
            except UnknownUser as exc:
                raise CommandError(str(exc)) from None
        else:
            users = list(User.objects.order_by("username"))
        for user in users:
            report = flatten.plan(user)
            if not report.moves and not report.emptied:
                continue
            self.stdout.write(f"{user.username}:")
            for path in report.kept:
                self.stdout.write(f"  keep shared folder {path}")
            for tag, count in sorted(report.tag_counts().items()):
                self.stdout.write(f"  #{tag}: {count} {'file' if count == 1 else 'files'}")
            listed = [m for m in report.moves if m.item_list is not None]
            if listed:
                self.stdout.write(f"  {len(listed)} item notes get a list: line")
            untagged = [m for m in report.moves if not m.tags and m.item_list is None]
            if untagged:
                self.stdout.write(f"  {len(untagged)} files move untagged (lists, Daily, deleted files)")
            if files:
                verb = "moved" if apply else "would move"
                for move in report.moves:
                    self.stdout.write(f"  {verb} {move.describe()}")
            if apply:
                flatten.apply(report, author=user)
            self.stdout.write("  " + ("" if apply else "Preview, nothing written. ") + report.summary())
