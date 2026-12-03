"""Turn an agency's TEN-11 fence on or off (issue #363).

    manage.py agency_maintenance --agency <id> (--on | --off)

Turn it on before restoring an agency's database, so every application process refuses that
agency. After the restore, run "for_agencies --agency <id> -- migrate", which brings the schema
current and turns the fence off only when it succeeds. Each change bumps the agency's
schema_generation, so no process keeps an earlier "schema current" result (cya.routing.schema).

--off, like the end of a migrate, first reads the agency database's applied migrations and
records them in its routing row (issue #392), so it needs the schema-owner role. If they cannot
be read, the fence stays on. It holds the agency's lock (cya.routing.schema.agency_lock) while it
reads and lowers, the lock a migration holds while it runs, so it never records a migration in
progress or lowers the fence under one: it waits for the migration to end, and if the lock is
not free within LOCK_TIMEOUT seconds it refuses and the fence stays on.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.schema import (
    AgencyBusy,
    MigrationRecordUnreadable,
    agency_lock,
    set_maintenance,
)

# As long as for_agencies waits for running jobs before a migration (MIGRATE_LOCK_TIMEOUT).
LOCK_TIMEOUT = 900


class Command(BaseCommand):
    help = "Turn an agency's maintenance fence on or off."

    def add_arguments(self, parser):
        parser.add_argument("--agency", required=True)
        state = parser.add_mutually_exclusive_group(required=True)
        state.add_argument("--on", action="store_true")
        state.add_argument("--off", action="store_true")

    def handle(self, *args, agency, on, off, **options):
        try:
            if on:
                set_maintenance(agency, True)
            else:
                with agency_lock(agency, LOCK_TIMEOUT):
                    set_maintenance(agency, False)
        except LookupError as error:
            raise CommandError("no such agency") from error
        except AgencyBusy as error:
            raise CommandError(
                "a migration or job holds the agency's lock; the fence was not changed"
            ) from error
        except MigrationRecordUnreadable as error:
            raise CommandError(
                "cannot read the agency's applied migrations (run as the schema owner); "
                "the fence is still on"
            ) from error
        self.stdout.write(f"agency {agency}: maintenance {'on' if on else 'off'}")
