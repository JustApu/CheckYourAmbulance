"""Archive a bounded page for exactly one selected agency (#343, FS-3)."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_lifecycle import archive_pending_photos
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Archive pending deficiency photos for one agency (issue #343)."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise CommandError("--organization-id must be a canonical UUID") from exc
        try:
            with use_agency(organization_id, database_name(organization_id)):
                report = archive_pending_photos(
                    organization_id,
                    limit=options["limit"],
                )
        except (RuntimeError, ValueError) as exc:
            raise CommandError("photo archive job could not select the agency") from exc
        self.stdout.write(
            f"{organization_id}: archived={report.archived} already={report.already} "
            f"skipped={report.skipped} errors={report.errors} pending={report.pending} "
            f"oldest_pending={report.oldest_pending_at or '-'} overdue={int(report.overdue)}"
        )
        if report.errors or report.overdue:
            raise CommandError("photo archive has failed transfers or files overdue for archiving")
