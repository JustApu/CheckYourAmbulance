"""Clean up orphaned and purged server photos for one agency (SPEC FS-3, issue #343)."""

from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cya.deficiencies.models import StoredFile, StoredFileEvent
from cya.deficiencies.photo_lifecycle import PURGE_CLEANUP_COMMAND
from cya.deficiencies.photo_store import PhotoStoreError, sweep_orphan_files
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Clean up orphaned and purged deficiency photo files for one agency."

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
                known_ids = StoredFile.objects.filter(organization_id=organization_id).values_list(
                    "id", flat=True
                )
                purged_ids = set(
                    StoredFileEvent.objects.filter(
                        organization_id=organization_id,
                        event_type=StoredFileEvent.PURGED,
                    ).values_list("stored_file_id", flat=True)
                )
                cleanup_ids = set(
                    StoredFileEvent.objects.filter(
                        organization_id=organization_id,
                        event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                        command__command_type=PURGE_CLEANUP_COMMAND,
                    ).values_list("stored_file_id", flat=True)
                )
                purge_cleanup_ids = purged_ids & cleanup_ids
                report = sweep_orphan_files(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    known_ids,
                    older_than=timezone.now() - timedelta(hours=1),
                    limit=options["limit"],
                    purge_cleanup_file_ids=purge_cleanup_ids,
                )
        except (PhotoStoreError, ValueError) as exc:
            raise CommandError("photo orphan sweep failed safely") from exc

        self.stdout.write(
            f"{organization_id}: orphan_files_removed={report.orphaned_removed} "
            f"purged_files_removed={report.purged_removed}"
        )
        if report.removed:
            raise CommandError(
                f"removed {report.orphaned_removed} orphaned and "
                f"{report.purged_removed} purged photo file(s); investigate the cause"
            )
