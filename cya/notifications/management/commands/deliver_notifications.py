"""Run one bounded email delivery pass for every active organization (cron or systemd timer).

Each organization's email goes through its Outgoing-mail relay (SPEC DEP-13, issue #338) when
configured, otherwise through the app host's default MTA when configured. CYA_NOTIFICATION_SENDER
may name an override. The delivery pass remains bounded and retries transient failures on a later
run.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.notifications.delivery import deliver_pending, pending_summary
from cya.notifications.models import MailRelay
from cya.notifications.senders import sender_for


def dry_run_route(organization_id):
    """Describe the route without instantiating a sender or submitting email."""
    if settings.CYA_NOTIFICATION_SENDER:
        return "override"
    if MailRelay.objects.filter(organization_id=organization_id).exists():
        return "agency-relay"
    return "local-mta" if settings.CYA_MAIL_DEFAULT_FROM else "unconfigured"


class Command(BaseCommand):
    help = "Send due notification emails once; failures are retried by the next run."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show unresolved email counts and oldest timestamps without sending.",
        )

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            if options["dry_run"]:
                pending, oldest = pending_summary(str(org.pk))
                oldest_value = oldest.isoformat() if oldest is not None else "-"
                route = dry_run_route(str(org.pk))
                self.stdout.write(
                    f"{org.pk}: route={route} pending_emails={pending} oldest={oldest_value} dry_run=1"
                )
                continue
            sender = sender_for(str(org.pk))
            if sender is None:
                self.stdout.write(f"{org.pk}: skipped=no_sender_configured")
                continue
            report = deliver_pending(str(org.pk), sender, limit=options["limit"])
            self.stdout.write(
                f"{org.pk}: sent={report.sent} retrying={report.retrying} "
                f"gave_up={report.gave_up} collisions={report.collisions} errors={report.errors}"
            )
