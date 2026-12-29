"""Run one bounded deadline-overdue notice pass for every active organization (cron or timer)."""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.deficiencies.overdue import notify_overdue
from cya.maintenance.check_gate import equipment_checks_open
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    current_resumed_at,
    module_is_subscribed,
)


class Command(BaseCommand):
    help = "Notify each newly overdue deficiency once per governing deadline (issue 14)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            # Each kind of problem follows its own module (issue #836).
            for module, about_asset, label in (
                (VEHICLE_CHECKS, False, ""),
                (EQUIPMENT_MAINTENANCE, True, "equipment "),
            ):
                if not module_is_subscribed(module) or (
                    about_asset and not equipment_checks_open()
                ):
                    continue
                report = notify_overdue(
                    str(org.pk),
                    limit=options["limit"],
                    not_before=current_resumed_at(module),
                    about_asset=about_asset,
                )
                self.stdout.write(
                    f"{org.pk}: {label}notified={report.notified} already={report.already} "
                    f"suppressed={report.suppressed} skipped={report.skipped} "
                    f"errors={report.errors}"
                )
