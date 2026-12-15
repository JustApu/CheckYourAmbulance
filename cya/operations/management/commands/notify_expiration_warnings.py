"""Run one bounded expiration warning notice pass for every active organization (issue #609)."""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.operations.expiry_notices import notify_expiration_warnings
from cya.routing.modules import VEHICLE_CHECKS, current_resumed_at


class Command(BaseCommand):
    help = "Notify once per seal, expiration and interval when a seal is expiring soon (#609)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            try:
                report = notify_expiration_warnings(
                    str(org.pk),
                    limit=options["limit"],
                    not_before=current_resumed_at(VEHICLE_CHECKS),
                )
            except ValueError:
                # An organization beyond the reader's bounds never stops the others.
                self.stderr.write(f"{org.pk}: expiration warnings unavailable")
                continue
            self.stdout.write(
                f"{org.pk}: notified={report.notified} already={report.already} "
                f"skipped={report.skipped} errors={report.errors}"
            )
