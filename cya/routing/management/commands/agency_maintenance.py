"""Hold, release or lower an agency's TEN-11 fence (issues #363, #392).

    manage.py agency_maintenance --agency <id> (--on [--restore] | --restore-done | --off)

The fence has a holder (cya.routing.schema): a migration (MIGRATE), an operator (MANUAL) or a
restore (RESTORE). For a restore:
1. --on --restore, before the restore: every application process refuses the agency, and no
   migration runs for it (for_agencies -- migrate and migrate_agencies refuse it, running nothing).
2. The restore (cya-restore), which holds no application lock.
3. --restore-done once it has exited: the fence stays up, now the operator's, so a migration may run.
4. for_agencies --agency <id> -- migrate: brings the schema current and records it, but leaves an
   operator's fence up.
5. --off: records the database again and lowers the fence.
--on without --restore holds the fence for the operator (a migration may run under it, as in step
4); on a fence a restore holds it changes nothing but the generation, and --off refuses that fence
(Codex, PR #395), so only --restore-done ends a restore's hold. Each change bumps the agency's schema_generation, so no process keeps an earlier "schema
current" result.

Every option uses the agency's lock (cya.routing.schema.agency_lock), which every wrapped job and
every migration holds while it runs:
- --on raises the fence (which waits for in-flight requests' leases), then waits for the lock and
  raises it again while holding it, so when --on succeeds every job or migration that passed the
  fence before it went up has finished, and no --off ran in between. Only then may a restore
  start. If the lock is not free within LOCK_TIMEOUT seconds, the command fails: a job may still
  be writing, so do not start the restore.
- --restore-done releases a restore's hold under the lock; it refuses if a restore does not hold
  the fence.
- --off first reads the agency database's applied migrations and records them in its routing row,
  so it needs the schema-owner role. If they cannot be read, the fence stays on. It holds the lock
  while it reads and lowers, so it never records a migration in progress or lowers the fence under
  one: it waits for the migration to end, and if the lock is not free within LOCK_TIMEOUT seconds
  it refuses and changes nothing. It refuses a fence a restore holds; run --restore-done first,
  once the restore has exited.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.schema import (
    FENCE_MANUAL,
    FENCE_RESTORE,
    AgencyBusy,
    MigrationRecordUnreadable,
    NotHeldForRestore,
    RestoreInProgress,
    agency_lock,
    fence_holder,
    set_maintenance,
)
from cya.routing.schema import restore_done as release_restore

# As long as for_agencies waits for running jobs before a migration (MIGRATE_LOCK_TIMEOUT).
LOCK_TIMEOUT = 900


class Command(BaseCommand):
    help = "Hold, release or lower an agency's maintenance fence."

    def add_arguments(self, parser):
        parser.add_argument("--agency", required=True)
        state = parser.add_mutually_exclusive_group(required=True)
        state.add_argument("--on", action="store_true", help="Raise the fence.")
        state.add_argument(
            "--restore-done",
            action="store_true",
            help="The restore has exited: keep the fence up, but let a migration run.",
        )
        state.add_argument("--off", action="store_true", help="Record the schema; lower the fence.")
        parser.add_argument(
            "--restore",
            action="store_true",
            help="With --on: hold the fence for a restore, so no migration runs until "
            "--restore-done.",
        )

    def handle(self, *args, agency, on, restore_done, off, restore, **options):
        if restore and not on:
            raise CommandError("--restore goes with --on")
        holder = FENCE_RESTORE if restore else FENCE_MANUAL
        try:
            if on:
                # Raised at once, so no new request, job or migration starts while it waits;
                # raised again under the lock, so a concurrent --off (which holds the lock while it
                # lowers) cannot leave it down when this returns.
                set_maintenance(agency, True, holder)
                try:
                    with agency_lock(agency, LOCK_TIMEOUT):
                        # Every job or migration that held the lock has ended.
                        set_maintenance(agency, True, holder)
                except AgencyBusy as error:
                    raise CommandError(
                        "the fence was raised, but a job still holds the agency's lock; "
                        "do not start a restore until it ends (rerun --on to wait again)"
                    ) from error
            elif restore_done:
                with agency_lock(agency, LOCK_TIMEOUT):
                    release_restore(agency)
            else:
                with agency_lock(agency, LOCK_TIMEOUT):
                    set_maintenance(agency, False)
        except LookupError as error:
            raise CommandError("no such agency") from error
        except NotHeldForRestore as error:
            raise CommandError("the agency's fence is not held for a restore") from error
        except RestoreInProgress as error:
            raise CommandError(
                "the agency's fence is held for a restore, so it stays on; once the restore has "
                "exited, run --restore-done, then for_agencies -- migrate, then --off"
            ) from error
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
            restoring = fence_holder(agency)[1] == FENCE_RESTORE
            held = "for a restore" if restoring else "by the operator"
            self.stdout.write(f"agency {agency}: maintenance on, held {held}; running jobs ended")
        elif restore_done:
            self.stdout.write(
                f"agency {agency}: restore released; maintenance stays on (migrate, then --off)"
            )
        else:
            self.stdout.write(f"agency {agency}: maintenance off")
