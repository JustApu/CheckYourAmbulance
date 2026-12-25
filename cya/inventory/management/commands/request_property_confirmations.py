"""Ask for due possession verifications, record missed deadlines and send reminders (SPEC PROP-7,
PROP-8; issue #614).

Run hourly through for_agencies (cya-property-confirmations), which runs it only in an agency
with Inventory. A repeated run writes and sends nothing twice.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.inventory.confirmations import run_confirmations
from cya.routing.modules import INVENTORY, current_resumed_at


class Command(BaseCommand):
    help = "Request, remind of and close property confirmations that are due (#614)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        errors = 0
        for org in Organization.objects.filter(active=True).order_by("id"):
            report = run_confirmations(
                str(org.pk), limit=options["limit"], resumed_at=current_resumed_at(INVENTORY)
            )
            errors += report.errors
            self.stdout.write(
                f"{org.pk}: requested={report.requested} reminded={report.reminded} "
                f"missed={report.missed} closed={report.closed} skipped={report.skipped} "
                f"waiting={report.waiting} errors={report.errors}"
            )
        if errors:
            raise CommandError("some property confirmations could not be written")
