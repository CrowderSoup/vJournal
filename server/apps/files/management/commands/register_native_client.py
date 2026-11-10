"""An explicit administrator opt-in; does not change existing PKCE applications."""

from django.core.management.base import BaseCommand, CommandError
from oauth2_provider.models import get_application_model


class Command(BaseCommand):
    help = "Register the public vj-cli DOT device-code application (no client secret)."

    def add_arguments(self, parser):
        parser.add_argument("--client-id", default="vj-cli")

    def handle(self, *args, client_id, **options):
        App = get_application_model()
        app, created = App.objects.get_or_create(
            client_id=client_id,
            defaults={
                "name": "vJournal native CLI",
                "client_type": App.CLIENT_PUBLIC,
                "authorization_grant_type": App.GRANT_DEVICE_CODE,
                "client_secret": "",
            },
        )
        if (
            app.client_type != App.CLIENT_PUBLIC
            or app.authorization_grant_type != App.GRANT_DEVICE_CODE
        ):
            raise CommandError(
                "Client ID exists with different grant/type; not modified."
            )
        self.stdout.write(
            "Public native device client registered."
            if created
            else "Native device client already registered."
        )
