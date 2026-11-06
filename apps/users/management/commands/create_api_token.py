"""Issue an API token for a headless client, and print it once.

    python manage.py create_api_token CrowderSoup --name home-server

The token acts as that person (e.g. for the vault push, POST /api/vault/).
Only its hash is kept; revoke it by deleting it in the admin.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.files.sharing import UnknownUser, find_user
from apps.users.models import ApiToken


class Command(BaseCommand):
    help = "Issue an API token for a person and print it once."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", required=True, help="What it's for, e.g. home-server.")

    def handle(self, *args, username, name, **options):
        try:
            user = find_user(username)
        except UnknownUser as exc:
            raise CommandError(str(exc)) from None
        _, token = ApiToken.issue(user, name)
        self.stdout.write(token)
