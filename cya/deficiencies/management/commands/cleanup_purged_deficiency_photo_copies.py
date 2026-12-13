"""Remove local copies only after routing recorded and delivery acknowledged a purge."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_lifecycle import cleanup_purged_server_copies
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Remove server copies of deficiency photos whose purge reached routing."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
            with use_agency(organization_id, database_name(organization_id)):
                report = cleanup_purged_server_copies(organization_id, limit=options["limit"])
        except (ValueError, RuntimeError, OSError) as exc:
            raise CommandError("purged photo cleanup failed safely") from exc
        self.stdout.write(
            f"{organization_id}: removed={report.removed} skipped={report.skipped} errors={report.errors}"
        )
        if report.errors:
            raise CommandError("one or more purged photo server copies need attention")
