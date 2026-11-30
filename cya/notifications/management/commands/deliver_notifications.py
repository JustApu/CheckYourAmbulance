"""Run one bounded email delivery pass for every active organization (cron or systemd timer).

Each organization's email goes through its Outgoing-mail relay (SPEC DEP-13, issue #338) when
configured, otherwise through the app host's default MTA. CYA_NOTIFICATION_SENDER may name an
override. The delivery pass remains bounded and retries transient failures on a later run.
"""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.notifications.delivery import deliver_pending
from cya.notifications.senders import sender_for


class Command(BaseCommand):
    help = "Send due notification emails once; failures are retried by the next run."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            sender = sender_for(str(org.pk))
            report = deliver_pending(str(org.pk), sender, limit=options["limit"])
            self.stdout.write(
                f"{org.pk}: sent={report.sent} retrying={report.retrying} "
                f"gave_up={report.gave_up} collisions={report.collisions} errors={report.errors}"
            )
