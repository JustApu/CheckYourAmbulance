"""Migrate every active, suspended and offboarding agency database in turn (SPEC 9.0.0 TEN-11; issue #363).

Shorthand for: manage.py for_agencies --all-agencies --include-suspended -- migrate --noinput
The routing database itself migrates with: manage.py migrate --database routing
"""

from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Migrate every active, suspended and offboarding agency database in turn."

    def handle(self, *args, **options):
        call_command(
            "for_agencies",
            "--all-agencies",
            "--include-suspended",
            "--",
            "migrate",
            "--noinput",
            stdout=self.stdout,
            stderr=self.stderr,
        )
