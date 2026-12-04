"""Copy routing audit events into the agencies' own audit logs (SPEC 9.0.0 TEN-9; issue #368).

    manage.py deliver_routing_audit [--limit N] [--dry-run]
    manage.py deliver_routing_audit --reconcile-agency <id>

Run every minute by cya-routing-audit.timer as the runtime role; not wrapped in for_agencies, since
it selects each agency itself (cya.routing.audit_delivery). One line of counts per run. It exits
non-zero, so the unit fails and DEP-13 alerts, when an agency's row did not match, or when any row
has waited longer than CYA_ROUTING_AUDIT_ALERT_MINUTES; the other agencies are still delivered
first. An agency that is busy, fenced, behind or unreachable is skipped and retried next run.

--dry-run reads only: pending rows by agency, and the agencies past the threshold.

--reconcile-agency, after an agency restore: while an operator holds the agency's fence (after
agency_maintenance --restore-done and for_agencies --agency <id> -- migrate, before --off), every
outbox row of the agency is written into its audit log again or compared with the row there. It
prints present, rewritten, delivered and mismatched counts, and exits non-zero on any mismatch.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cya.routing.audit_delivery import (
    DeliveryBusy,
    NotReconcilable,
    deliver,
    pending_summary,
    reconcile,
)
from cya.routing.schema import AgencyBusy


def _ages(overdue):
    return ", ".join(f"{agency} ({minutes} min)" for agency, minutes in overdue.items())


class Command(BaseCommand):
    help = "Copy routing audit events into the agencies' audit logs."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=200, help="Rows per run (1-10000).")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Report pending rows only.")
        mode.add_argument(
            "--reconcile-agency",
            metavar="AGENCY_ID",
            help="After a restore, under an operator's fence: rewrite the agency's audit copies.",
        )

    def handle(self, *args, limit, dry_run, reconcile_agency, **options):
        alert_minutes = settings.CYA_ROUTING_AUDIT_ALERT_MINUTES
        if reconcile_agency:
            self._reconcile(reconcile_agency)
            return
        if dry_run:
            counts, overdue = pending_summary(alert_minutes)
            listed = ", ".join(f"{agency}={count}" for agency, count in counts.items())
            self.stdout.write(f"pending={sum(counts.values())} {listed}".rstrip())
            if overdue:
                self.stdout.write(f"overdue (>{alert_minutes} min): {_ages(overdue)}")
            return
        if not 1 <= limit <= 10000:
            raise CommandError("--limit is 1 to 10000")
        try:
            result = deliver(limit=limit, alert_minutes=alert_minutes)
        except DeliveryBusy:
            self.stdout.write("another delivery run is in progress; nothing done")
            return
        skipped = ", ".join(f"{agency} ({why})" for agency, why in result.skipped.items())
        self.stdout.write(
            f"delivered={result.delivered} present={result.present} "
            f"mismatched={len(result.mismatched)} skipped={len(result.skipped)}"
            + (f": {skipped}" if skipped else "")
        )
        problems = []
        if result.mismatched:
            listed = ", ".join(f"{agency} (event {event})" for agency, event in result.mismatched)
            problems.append(f"agency audit rows differ from their routing events: {listed}")
        if result.overdue:
            problems.append(
                f"undelivered past {alert_minutes} minutes, by agency: {_ages(result.overdue)}"
            )
        if problems:
            raise CommandError("; ".join(problems))

    def _reconcile(self, agency):
        try:
            result = reconcile(agency)
        except LookupError as error:
            raise CommandError("no such agency") from error
        except NotReconcilable as error:
            raise CommandError(str(error)) from error
        except AgencyBusy as error:
            raise CommandError("a migration or job holds the agency's lock; try again") from error
        self.stdout.write(
            f"agency {agency}: present={result.present} rewritten={result.rewritten} "
            f"delivered={result.delivered} mismatched={len(result.mismatched)}"
        )
        if result.mismatched:
            listed = ", ".join(str(event) for event in result.mismatched)
            raise CommandError(
                f"agency audit rows differ from their routing events: {listed}; nothing was "
                "overwritten"
            )
