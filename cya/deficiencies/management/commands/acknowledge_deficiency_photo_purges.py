"""Acknowledge routing-recorded purge markers in one agency database."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_purge import acknowledge_agency_purges
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Acknowledge routing-recorded deficiency photo purges for one agency."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
            with use_agency(organization_id, database_name(organization_id)):
                report = acknowledge_agency_purges(organization_id, limit=options["limit"])
        except (ValueError, RuntimeError, OSError) as exc:
            raise CommandError("photo purge acknowledgement failed safely") from exc
        self.stdout.write(
            f"{organization_id}: acknowledged={report.acknowledged} skipped={report.skipped}"
        )
