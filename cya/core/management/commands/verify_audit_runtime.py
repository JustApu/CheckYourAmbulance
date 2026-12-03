from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from cya.core.runtime_grants import check_runtime_privileges


class Command(BaseCommand):
    help = "Read-only verification using the application's distinct runtime credentials."

    def handle(self, *args, **options):
        if settings.CYA_DATABASE_ROLE != "runtime":
            raise CommandError("Use runtime mode and distinct runtime credentials")
        # With no agency selected the connection is the routing database and its rules apply;
        # for an agency, run through for_agencies (issue #371).
        try:
            with connection.cursor() as cursor:
                check_runtime_privileges(connection, cursor)
        except Exception as exc:
            raise CommandError("Runtime privilege verification failed") from exc
        self.stdout.write(
            "Runtime privileges verified; schema guards require separate owner inspection."
        )
