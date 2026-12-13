"""Export one agency's purge outbox to the shared fsynced handoff spool."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_purge import export_agency_purges
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Export pending deficiency photo purge intents for one agency."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
            with use_agency(organization_id, database_name(organization_id)):
                report = export_agency_purges(organization_id, limit=options["limit"])
        except (ValueError, RuntimeError, OSError) as exc:
            raise CommandError("photo purge export failed safely") from exc
        self.stdout.write(
            f"{organization_id}: exported={report.exported} pending={report.pending} "
            f"oldest_pending={report.oldest_pending_at or '-'} overdue={int(report.overdue)}"
        )
        if report.overdue:
            raise CommandError("photo purge outbox has an intent older than 10 minutes")
