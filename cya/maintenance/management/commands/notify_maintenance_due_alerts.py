"""Daily rule-state alert job (SPEC MAL-1 to MAL-4)."""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.maintenance.alerts import notify_due_alerts
from cya.maintenance.subjects import VEHICLE_SCOPE
from cya.routing.modules import VEHICLE_MAINTENANCE, current_resumed_at


class Command(BaseCommand):
    help = "Record new Vehicle maintenance due states and enqueue daily emails."

    def handle(self, *args, **options):
        errors = 0
        for organization in Organization.objects.filter(active=True).order_by("id"):
            report = notify_due_alerts(
                str(organization.pk),
                VEHICLE_SCOPE,
                resumed_at=current_resumed_at(VEHICLE_MAINTENANCE),
            )
            errors += report.errors
            self.stdout.write(
                f"{organization.pk}: transitions={report.transitions} "
                f"notifications={report.notifications} baselined={report.baselined} "
                f"errors={report.errors}"
            )
        if errors:
            raise CommandError("some maintenance due alerts could not be checked")
