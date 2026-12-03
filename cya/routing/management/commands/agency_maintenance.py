"""Turn an agency's TEN-11 fence on or off (issue #363).

    manage.py agency_maintenance --agency <id> (--on | --off)

Turn it on before restoring an agency's database, so every application process refuses that
agency. After the restore, run "for_agencies --agency <id> -- migrate", which brings the schema
current and turns the fence off only when it succeeds. Each change bumps the agency's
schema_generation, so no process keeps an earlier "schema current" result (cya.routing.schema).

Both directions use the agency's lock (cya.routing.schema.agency_lock), which every wrapped job
and every migration holds while it runs:
- --on raises the fence (which waits for in-flight requests' leases), then waits for the lock and
  raises it again while holding it, so when --on succeeds every job or migration that passed the
  fence before it went up has finished, and no --off ran in between. Only then may a restore
  start. If the lock is not free within LOCK_TIMEOUT seconds, the command fails: a job may still
  be writing, so do not start the restore.
- --off, like the end of a migrate, first reads the agency database's applied migrations and
  records them in its routing row (issue #392), so it needs the schema-owner role. If they cannot
  be read, the fence stays on. It holds the lock while it reads and lowers, so it never records a
  migration in progress or lowers the fence under one: it waits for the migration to end, and if
  the lock is not free within LOCK_TIMEOUT seconds it refuses and changes nothing.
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
                # Raised at once, so no new request or job starts while it waits; raised again
                # under the lock, so a concurrent --off (which holds the lock while it lowers)
                # cannot leave it down when this returns.
                set_maintenance(agency, True)
                try:
                    with agency_lock(agency, LOCK_TIMEOUT):
                        # Every job or migration that held the lock has ended.
                        set_maintenance(agency, True)
                except AgencyBusy as error:
                    raise CommandError(
                        "the fence was raised, but a job still holds the agency's lock; "
                        "do not start a restore until it ends (rerun --on to wait again)"
                    ) from error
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
        if on:
            self.stdout.write(f"agency {agency}: maintenance on; running jobs have ended")
        else:
            self.stdout.write(f"agency {agency}: maintenance off")
