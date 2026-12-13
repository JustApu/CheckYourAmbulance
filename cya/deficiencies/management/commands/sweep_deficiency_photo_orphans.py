"""Remove old unreferenced server photos for one agency (SPEC FS-3, issue #343)."""

from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cya.deficiencies.models import StoredFile
from cya.deficiencies.photo_store import PhotoStoreError, sweep_orphan_files
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Remove old unreferenced deficiency photo files for one agency."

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
                removed = sweep_orphan_files(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    known_ids,
                    older_than=timezone.now() - timedelta(hours=1),
                    limit=options["limit"],
                )
        except (PhotoStoreError, ValueError) as exc:
            raise CommandError("photo orphan sweep failed safely") from exc

        self.stdout.write(f"{organization_id}: orphan_files_removed={removed}")
        if removed:
            raise CommandError(f"removed {removed} orphaned photo file(s); investigate the cause")
