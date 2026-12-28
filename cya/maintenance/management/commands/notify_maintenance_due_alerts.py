"""Daily rule-state alert job (SPEC MAL-1 to MAL-4)."""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.maintenance.alerts import notify_due_alerts
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_MAINTENANCE,
    current_resumed_at,
    module_is_subscribed,
)


class Command(BaseCommand):
    help = "Record new Vehicle and Equipment maintenance due states and enqueue daily emails."

    def handle(self, *args, **options):
        errors = 0
        for organization in Organization.objects.filter(active=True).order_by("id"):
            totals = {"transitions": 0, "notifications": 0, "baselined": 0, "errors": 0}
            for scope, module in (
                (VEHICLE_SCOPE, VEHICLE_MAINTENANCE),
                (ASSET_SCOPE, EQUIPMENT_MAINTENANCE),
            ):
                if not module_is_subscribed(module):
                    continue
                report = notify_due_alerts(
                    str(organization.pk),
                    scope,
                    resumed_at=current_resumed_at(module),
                )
                totals["transitions"] += report.transitions
                totals["notifications"] += report.notifications
                totals["baselined"] += report.baselined
                totals["errors"] += report.errors
            errors += totals["errors"]
            self.stdout.write(
                f"{organization.pk}: transitions={totals['transitions']} "
                f"notifications={totals['notifications']} baselined={totals['baselined']} "
                f"errors={totals['errors']}"
            )
        if errors:
            raise CommandError("some maintenance due alerts could not be checked")
