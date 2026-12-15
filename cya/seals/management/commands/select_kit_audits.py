"""Select scheduled and random kit and cabinet audits for every active organization (issue #608).

Runs hourly from a timer. Each program period is selected once (a rerun replays), and
outstanding audits whose kit or cabinet is no longer sealable are withdrawn (SPEC 18.0.0 KAUD-4).
--dry-run lists each due period's candidate count and the audits that would be withdrawn, and
writes nothing.

A failure in one program or one organization is logged with a fixed code and counted; the rest
still run. The command then exits with an error if anything failed, so the timer's monitor sees
it.
"""

import logging

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.seals.audit_selection import select_audits

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Select due kit and cabinet audits and withdraw unsealable ones (issue #608)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        failed = 0
        for org_id in (
            Organization.objects.filter(active=True).order_by("id").values_list("id", flat=True)
        ):
            try:
                report = select_audits(str(org_id), dry_run=options["dry_run"])
            except Exception:  # one organization never stops the others
                logger.exception("KIT_AUDIT_ORGANIZATION_FAILED")
                self.stdout.write(f"{org_id}: failed (KIT_AUDIT_ORGANIZATION_FAILED)")
                failed += 1
                continue
            failed += report.errors
            line = (
                f"{org_id}: selected={report.selected} requested={report.requested} "
                f"already={report.already} idle={report.idle} withdrawn={report.withdrawn} "
                f"errors={report.errors}"
            )
            if options["dry_run"]:
                due = ", ".join(f"{p}#{i}:{n}" for p, i, n in report.periods) or "none"
                line += f" dry_run due_periods={due}"
            self.stdout.write(line)
        if failed:
            raise CommandError(f"{failed} audit selection failures; see the log")
