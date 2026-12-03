"""Turn an agency's TEN-11 fence on or off (issue #363).

    manage.py agency_maintenance --agency <id> (--on | --off)

Turn it on before restoring an agency's database, so every application process refuses that
agency. After the restore, run "for_agencies --agency <id> -- migrate", which brings the schema
current and turns the fence off only when it succeeds. Each change bumps the agency's
schema_generation, so no process keeps an earlier "schema current" result (cya.routing.schema).

--off, like the end of a migrate, first reads the agency database's applied migrations and
records them in its routing row (issue #392), so it needs the schema-owner role. If they cannot
be read, the fence stays on.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.schema import MigrationRecordUnreadable, set_maintenance


class Command(BaseCommand):
    help = "Turn an agency's maintenance fence on or off."

    def add_arguments(self, parser):
        parser.add_argument("--agency", required=True)
        state = parser.add_mutually_exclusive_group(required=True)
        state.add_argument("--on", action="store_true")
        state.add_argument("--off", action="store_true")

    def handle(self, *args, agency, on, off, **options):
        try:
            set_maintenance(agency, bool(on))
        except LookupError as error:
            raise CommandError("no such agency") from error
        except MigrationRecordUnreadable as error:
            raise CommandError(
                "cannot read the agency's applied migrations (run as the schema owner); "
                "the fence is still on"
            ) from error
        self.stdout.write(f"agency {agency}: maintenance {'on' if on else 'off'}")
