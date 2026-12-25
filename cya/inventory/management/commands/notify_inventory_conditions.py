"""Alert the inventory conditions that have begun (SPEC IRP-1, PROP-10; issue #602).

Run hourly through for_agencies (cya-notify-inventory-conditions), which runs it only in an
agency with Inventory. A repeated run alerts nothing twice.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.inventory.condition_notices import notify_conditions
from cya.routing.modules import INVENTORY, current_resumed_at


class Command(BaseCommand):
    help = "Alert stock, expiry, audit and count conditions that have begun (#602)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        errors = 0
        for org in Organization.objects.filter(active=True).order_by("id"):
            report = notify_conditions(
                str(org.pk), limit=options["limit"], resumed_at=current_resumed_at(INVENTORY)
            )
            errors += report.errors
            self.stdout.write(
                f"{org.pk}: notified={report.notified} updated={report.updated} "
                f"cleared={report.cleared} baselined={report.baselined} "
                f"waiting={report.waiting} errors={report.errors}"
            )
        if errors:
            raise CommandError("some inventory conditions could not be checked")
