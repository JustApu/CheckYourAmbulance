"""Run a management command once per agency, inside that agency's database (issue #363, TEN-11).

    manage.py for_agencies (--agency <id> | --all-agencies) [--include-suspended] -- <command> [args]

Each run is inside cya.routing.context.use_agency; "{agency}" in the arguments becomes the agency
id. --all-agencies takes the active agencies from the routing database, plus suspended ones with
--include-suspended; closed agencies are never included. Agencies run one after another, each with
its own connection, closed afterwards. A command other than migrate is skipped for an agency whose
database is fenced (in maintenance) or behind the code's migrations (cya.routing.schema); migrate
turns the agency's fence on first and off only after it succeeds. A failure in one agency is reported
and the others still run; the command then exits non-zero, naming each failed agency and the error
type, never its details.
"""

import argparse
import time

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from cya.routing import names
from cya.routing.context import use_agency
from cya.routing.models import Agency
from cya.routing.schema import require_current_schema, set_maintenance


def selected_agencies(agency_id, all_agencies, include_suspended):
    states = [Agency.ACTIVE, Agency.SUSPENDED] if include_suspended else [Agency.ACTIVE]
    rows = Agency.objects.filter(state__in=states).order_by("pk")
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
            "--include-suspended", action="store_true", help="Include suspended agencies."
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
        failures = []
        for row in selected_agencies(agency, all_agencies, include_suspended):
            agency_id = str(row.pk)
            argv = [arg.replace("{agency}", agency_id) for arg in rest]
            self.stdout.write(f"== agency {agency_id}: {name}")
            try:
                if name == "migrate":
                    # TEN-11: every worker refuses this agency until its migration succeeds; a
                    # failure leaves the fence on.
                    set_maintenance(agency_id, True)
                    # Requests that passed the gate before the fence went up finish first: every
                    # request checks the fence, and none outlives the proxy timeout.
                    time.sleep(settings.CYA_MIGRATION_DRAIN_SECONDS)
                    with use_agency(agency_id, row.database_name):
                        call_command(name, *argv, stdout=self.stdout, stderr=self.stderr)
                    set_maintenance(agency_id, False)
                else:
                    with use_agency(agency_id, row.database_name):
                        require_current_schema(agency_id, row.maintenance, row.schema_generation)
                        call_command(name, *argv, stdout=self.stdout, stderr=self.stderr)
            except Exception as error:  # reported below; the other agencies still run
                failures.append((agency_id, type(error).__name__))
                self.stderr.write(f"agency {agency_id}: {name} failed ({type(error).__name__})")
        if failures:
            listed = ", ".join(f"{agency_id} ({kind})" for agency_id, kind in failures)
            raise CommandError(f"{name} failed for {len(failures)} agency(ies): {listed}")
