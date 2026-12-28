"""Run a management command once per agency, inside that agency's database (issue #363, TEN-11).

    manage.py for_agencies (--agency <id> | --all-agencies) [--include-suspended] -- <command> [args]

Each run is inside cya.routing.context.use_agency; "{agency}" in the arguments becomes the agency
id. --all-agencies takes the active agencies from the routing database, plus suspended and
offboarding ones with --include-suspended; closed agencies, and an offboarding agency whose
drop has begun, are never included. The recurring jobs
run without it, so none of them writes to an offboarding agency (SPEC 14.0.0 TEN-14; issue #335);
the maintenance commands (migrate_agencies, verify_audit_schema) run with it, so an offboarding
agency's database stays at the code's schema while its Administrators can still read it. Agencies run one after another, each with
its own connection, closed afterwards. A command other than migrate is skipped for an agency whose
database is fenced (in maintenance) or behind the code's migrations (cya.routing.schema); migrate
turns the agency's fence on first and off only after it succeeds, recording the agency's applied
migrations in its routing row as it does (issue #392). It lowers only a fence it holds itself,
including one a failed earlier migration left up; under an operator's fence it records the
migrations and leaves the fence for agency_maintenance --off; under a restore's fence it refuses
and runs nothing. If the fence changed while it waited for the agency's lock (for example another
migration of the agency lowered it), it raises the fence and drains again before any operation
(cya.routing.schema). A failure in one agency is reported
and the others still run; the command then exits non-zero, naming each failed agency and the error
type, never its details.
"""

import argparse
import time

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from cya.routing import names
from cya.routing.context import use_agency
from cya.routing.migration_reset import RecordRefused
from cya.routing.models import Agency, AgencyDrop
from cya.routing.modules import CORE, bind_agency_modules, has_module, job_module
from cya.routing.schema import (
    agency_lock,
    begin_migration,
    drain_seconds,
    drop_begun,
    fence_of,
    finish_migration,
    require_current_schema,
)

# A job waits briefly for the agency's lock; a migration waits for running jobs to finish.
JOB_LOCK_TIMEOUT = 60
MIGRATE_LOCK_TIMEOUT = 900


def selected_agencies(agency_id, all_agencies, include_suspended):
    states = (
        [Agency.ACTIVE, Agency.SUSPENDED, Agency.OFFBOARDING]
        if include_suspended
        else [Agency.ACTIVE]
    )
    # An agency whose drop has begun (TEN-14, part C) is never selected: its database is being
    # dropped, or is gone, while its state is still OFFBOARDING until the drop is recorded done.
    dropping = AgencyDrop.objects.values("offboarding__agency_id")
    rows = Agency.objects.filter(state__in=states).exclude(pk__in=dropping).order_by("pk")
    if not all_agencies:
        rows = rows.filter(pk=agency_id)
    agencies = list(rows)
    if not all_agencies and not agencies:
        raise CommandError("no such agency in a selectable state")
    for agency in agencies:
        names.matching(agency.pk, agency.database_name)
    return agencies


class Command(BaseCommand):
    help = "Run a management command once per agency, inside that agency's database."

    def add_arguments(self, parser):
        which = parser.add_mutually_exclusive_group(required=True)
        which.add_argument("--agency", help="The one agency to run for (its id).")
        which.add_argument("--all-agencies", action="store_true", help="Every active agency.")
        parser.add_argument(
            "--include-suspended",
            action="store_true",
            help="Include suspended and offboarding agencies (maintenance commands).",
        )
        parser.add_argument("command_args", nargs=argparse.REMAINDER)

    def handle(self, *args, agency, all_agencies, include_suspended, command_args, **options):
        if command_args and command_args[0] == "--":
            command_args = command_args[1:]
        if not command_args:
            raise CommandError("name the command to run after --")
        name, rest = command_args[0], command_args[1:]
        if name in {"for_agencies", "migrate_agencies"}:
            raise CommandError("for_agencies cannot run itself")
        # SPEC 16.0.0 TEN-7 (issue #541): a recurring job of a module skips each agency without
        # it. The required test checks that every recurring job is marked.
        module = job_module(name)
        failures = []
        for row in selected_agencies(agency, all_agencies, include_suspended):
            agency_id = str(row.pk)
            argv = [arg.replace("{agency}", agency_id) for arg in rest]
            self.stdout.write(f"== agency {agency_id}: {name}")
            try:
                if name == "migrate":
                    # TEN-11: every worker refuses this agency until its migration succeeds; a
                    # failure leaves the fence on. Requests, sockets and jobs that passed the
                    # fence check before it went up finish first: the drain covers the proxy
                    # timeout and one socket reauthorization, and the agency lock waits for any
                    # job still running there. Lowering the fence records the migrations now
                    # applied (issue #392); it runs before the agency lock is released, so no
                    # other migration of this agency can start between that read and the update.
                    # The fence has a holder (Codex, PR #395). A restore's fence refuses the
                    # migration, which then runs nothing. A migration lowers only its own fence
                    # (including a failed earlier migration's, so a retry finishes); under an
                    # operator's fence it records and leaves the fence for agency_maintenance --off.
                    # While this waits for the agency lock, the fence may change: another migration
                    # of this agency may finish and lower it, --off may lower it, or a restore may
                    # claim it. Every change bumps the generation, so under the lock no operation
                    # runs until the fence is up at the generation this migration last drained;
                    # otherwise it raises (or keeps, or refuses) the fence again and drains again.
                    generation = begin_migration(agency_id)
                    time.sleep(drain_seconds())
                    with agency_lock(agency_id, MIGRATE_LOCK_TIMEOUT):
                        if drop_begun(agency_id):
                            self.stdout.write(f"agency {agency_id}: skipped, its drop has begun")
                            continue
                        while fence_of(agency_id) != (True, generation):
                            generation = begin_migration(agency_id)
                            time.sleep(drain_seconds())
                        with use_agency(agency_id, row.database_name):
                            call_command(name, *argv, stdout=self.stdout, stderr=self.stderr)
                        lowered = finish_migration(agency_id)
                    if not lowered:
                        self.stdout.write(
                            f"agency {agency_id}: migrated and recorded; the fence is not this "
                            "migration's (an operator, a restore or a zone change holds it), so it "
                            "stays on. Lower it with agency_maintenance (--restore-done first if a "
                            "restore holds it, then --off); apply_zone_changes lowers a zone "
                            "change's (issue #481)."
                        )
                else:
                    with agency_lock(agency_id, JOB_LOCK_TIMEOUT):
                        # Selected before the drop began, it is skipped here (TEN-14): the drop
                        # record is committed before the drop takes this lock.
                        if drop_begun(agency_id):
                            self.stdout.write(f"agency {agency_id}: skipped, its drop has begun")
                            continue
                        # Re-read under the lock: a migration may have raised the fence meanwhile.
                        maintenance, generation = fence_of(agency_id)
                        with bind_agency_modules(agency_id) as modules:
                            if module != CORE and not has_module(modules, module):
                                self.stdout.write(
                                    f"agency {agency_id}: skipped, it does not have {module}"
                                )
                                continue
                            with use_agency(agency_id, row.database_name):
                                require_current_schema(agency_id, maintenance, generation)
                                call_command(name, *argv, stdout=self.stdout, stderr=self.stderr)
            except Exception as error:  # reported below; the other agencies still run
                failures.append((agency_id, type(error).__name__))
                self.stderr.write(f"agency {agency_id}: {name} failed ({type(error).__name__})")
                if isinstance(error, RecordRefused):
                    # It says which release to install first (issue #720).
                    self.stderr.write(f"agency {agency_id}: {error}")
        if failures:
            listed = ", ".join(f"{agency_id} ({kind})" for agency_id, kind in failures)
            raise CommandError(f"{name} failed for {len(failures)} agency(ies): {listed}")
