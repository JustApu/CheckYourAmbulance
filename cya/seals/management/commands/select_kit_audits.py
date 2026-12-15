"""Select scheduled and random kit and cabinet audits for every active organization (issue #608).

Runs hourly from a timer. Each program period is selected once (a rerun replays), and
outstanding audits whose kit or cabinet is no longer sealable are withdrawn (SPEC 18.0.0 KAUD-4).
--dry-run lists each due period's candidate count and the audits that would be withdrawn, and
writes nothing.
"""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.seals.audit_selection import select_audits


class Command(BaseCommand):
    help = "Select due kit and cabinet audits and withdraw unsealable ones (issue #608)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            report = select_audits(str(org.pk), dry_run=options["dry_run"])
            line = (
                f"{org.pk}: selected={report.selected} requested={report.requested} "
                f"already={report.already} withdrawn={report.withdrawn} errors={report.errors}"
            )
            if options["dry_run"]:
                due = ", ".join(f"{p}#{i}:{n}" for p, i, n in report.periods) or "none"
                line += f" dry_run due_periods={due}"
            self.stdout.write(line)
