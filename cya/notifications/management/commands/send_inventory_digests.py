"""Send the due daily and weekly inventory email digests (SPEC IRP-1, NOT-6; issue #602).

Run hourly through for_agencies (cya-notify-inventory-digests). for_agencies runs it only in an
agency with Inventory (JOB_MODULES), so a digest is sent only while the agency has the module;
the held emails wait meanwhile (INVM-5). Each organization's email goes the way immediate delivery
sends it (senders.sender_for).
"""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.notifications.digests import send_digests
from cya.notifications.senders import sender_for


class Command(BaseCommand):
    help = "Send due inventory notification digests once; failures are retried by the next run."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            sender = sender_for(str(org.pk))
            if sender is None:
                self.stdout.write(f"{org.pk}: skipped=no_sender_configured")
                continue
            report = send_digests(str(org.pk), sender, limit=options["limit"])
            self.stdout.write(
                f"{org.pk}: emails={report.emails} sent={report.sent} "
                f"dropped={report.dropped} retrying={report.retrying} gave_up={report.gave_up} "
                f"collisions={report.collisions} errors={report.errors}"
            )
