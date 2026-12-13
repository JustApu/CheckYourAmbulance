"""Remove expired local photo copies when the verified archive already holds them (FS-4)."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_lifecycle import remove_expired_server_copies
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Remove local photo copies for closed deficiencies after 30 days."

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
                report = remove_expired_server_copies(
                    organization_id,
                    limit=options["limit"],
                )
        except (RuntimeError, ValueError) as exc:
            raise CommandError("photo retention job could not select the agency") from exc
        self.stdout.write(
            f"{organization_id}: removed={report.removed} already={report.already} "
            f"skipped={report.skipped} errors={report.errors}"
        )
        if report.errors:
            raise CommandError("one or more expired photo copies could not be removed safely")
