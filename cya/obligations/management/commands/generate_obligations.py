"""Materialize routine obligations ahead of time; safe to run as often as needed (TIME-1)."""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.maintenance.check_gate import equipment_checks_open
from cya.obligations.asset_obligations import run_asset_generation
from cya.obligations.generation import (
    MAX_HORIZON_HOURS,
    MAX_LOOKBACK_HOURS,
    RunSummary,
    horizon_hours,
    lookback_hours,
    run_generation,
)
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    current_resumed_at,
    module_is_subscribed,
)


class Command(BaseCommand):
    help = (
        "Generate and reconcile obligations from --lookback-hours ago through --horizon-hours "
        "ahead for one organization. Idempotent: a run that finds everything current writes "
        "nothing, and a missed run is repaired by the next. Each unit is its own audited "
        "command. Exits non-zero if any unit failed."
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization", required=True, help="Organization UUID")
        parser.add_argument(
            "--horizon-hours",
            type=int,
            default=horizon_hours(),
            help=f"Hours ahead to materialize, 0-{MAX_HORIZON_HOURS} (default %(default)s)",
        )
        parser.add_argument(
            "--lookback-hours",
            type=int,
            default=lookback_hours(),
            help=f"Hours back to repair after a missed run, 0-{MAX_LOOKBACK_HOURS} "
            "(default %(default)s)",
        )
        parser.add_argument(
            "--vehicle",
            action="append",
            help="Limit to this vehicle UUID (repeatable); leaves out what assets owe",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be written; nothing is written, audited or reserved",
        )

    def handle(self, *args, organization, dry_run, **options):
        try:
            for vehicle_id in options["vehicle"] or []:
                canonical_id(vehicle_id)
            org = Organization.objects.get(pk=organization, active=True)
            hours = {"horizon": options["horizon_hours"], "lookback": options["lookback_hours"]}
            summary = RunSummary()
            if module_is_subscribed(VEHICLE_CHECKS):
                summary = run_generation(
                    str(org.pk),
                    vehicle_ids=options["vehicle"],
                    dry_run=dry_run,
                    not_before=current_resumed_at(VEHICLE_CHECKS),
                    **hours,
                )
            if (
                not options["vehicle"]
                and module_is_subscribed(EQUIPMENT_MAINTENANCE)
                and equipment_checks_open()
            ):
                assets = run_asset_generation(str(org.pk), dry_run=dry_run, **hours)
                summary.results += assets.results
                summary.failures += assets.failures
        except (Organization.DoesNotExist, ValueError) as exc:
            raise CommandError(f"Invalid organization or option: {exc}") from exc
        verb = "Would write" if dry_run else "Wrote"
        for result in summary.changed:
            c = result.counts
            self.stdout.write(
                f"{result.vehicle_id} {result.due_at.isoformat()}: {verb.lower()} "
                f"{c['selected']} selected, {c['replaced']} replaced, {c['retired']} retired, "
                f"{c.get('odometer', 0)} odometer"
            )
        unchanged = sum(r.status in ("UNCHANGED", "REPLAYED") for r in summary.results)
        self.stdout.write(
            f"{verb}: {summary.total('selected')} selected, {summary.total('replaced')} replaced, "
            f"{summary.total('retired')} retired, {summary.total('odometer')} odometer "
            f"in {len(summary.changed)} unit(s); {unchanged} unit(s) already current; "
            f"{len(summary.failures)} failed."
        )
        for failure in summary.failures:
            self.stderr.write(
                f"FAILED {failure.vehicle_id} {failure.due_at.isoformat()}: {failure.error}"
            )
        if summary.failures:
            raise CommandError(f"{len(summary.failures)} unit(s) failed; rerun after fixing")
