"""List purge markers needing archive deletion or a late-upload recheck."""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    RoutingAuditEvent,
    RoutingPhotoPurge,
    RoutingPhotoPurgeArchiveDeletion,
)

LATE_UPLOAD_ACTION = "DEFICIENCY_PHOTO_ARCHIVE_LATE_UPLOAD"
DELETE_ACTIONS = (
    "DEFICIENCY_PHOTO_ARCHIVE_DELETE",
    "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY",
    "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE",
    "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE_RETRY",
    "MAINTENANCE_FILE_ARCHIVE_DELETE",
    "MAINTENANCE_FILE_ARCHIVE_DELETE_RETRY",
)


class Command(BaseCommand):
    help = "List purged archive objects without an operator deletion receipt or recheck."

    def add_arguments(self, parser):
        parser.add_argument("--max-age-minutes", type=int, default=15)
        parser.add_argument("--limit", type=int, default=1000)

    def handle(self, *args, **options):
        max_age_minutes = options["max_age_minutes"]
        limit = options["limit"]
        if not 1 <= max_age_minutes <= 10080:
            raise CommandError("max-age-minutes must be from 1 through 10080")
        if not 1 <= limit <= 10000:
            raise CommandError("limit must be from 1 through 10000")

        now = timezone.now()
        cutoff = now - timedelta(minutes=max_age_minutes)
        deletions = RoutingPhotoPurgeArchiveDeletion.objects.using(ROUTING_ALIAS).values("purge_id")
        pending = {}
        for purge_id, agency_id, file_identifier, recorded_at in (
            RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
            .exclude(pk__in=deletions)
            .order_by("recorded_at", "pk")
            .values_list("pk", "agency_id", "file_identifier", "recorded_at")[: limit + 1]
        ):
            pending[str(purge_id)] = {
                "agency_id": str(agency_id),
                "file_identifier": str(file_identifier),
                "pending_at": recorded_at,
                "reason": "purge",
            }

        later_deletions = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(
            agency_id=OuterRef("agency_id"),
            target_type="stored_file",
            target_id=OuterRef("target_id"),
            action__in=DELETE_ACTIONS,
            recorded_at__gt=OuterRef("recorded_at"),
        )
        late_uploads = (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action=LATE_UPLOAD_ACTION, target_type="stored_file")
            .annotate(is_resolved=Exists(later_deletions))
            .filter(is_resolved=False)
            .order_by("recorded_at", "pk")
            .values_list("agency_id", "target_id", "recorded_at")[: limit + 1]
        )
        for agency_id, file_identifier, recorded_at in late_uploads:
            marker = (
                RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
                .filter(agency_id=agency_id, file_identifier=file_identifier)
                .values_list("pk", flat=True)
                .first()
            )
            if marker is None:
                raise CommandError("late archive upload has no routing purge marker")
            purge_id = marker
            row = pending.get(str(purge_id))
            if row is None:
                pending[str(purge_id)] = {
                    "agency_id": str(agency_id),
                    "file_identifier": str(file_identifier),
                    "pending_at": recorded_at,
                    "reason": "late_archive_upload",
                }
            else:
                row["pending_at"] = max(row["pending_at"], recorded_at)
                row["reason"] = "late_archive_upload"

        rows = sorted(pending.items(), key=lambda item: (item[1]["pending_at"], item[0]))
        has_more = len(rows) > limit
        rows = rows[:limit]
        overdue = 0
        self.stdout.write(f"pending_archive_deletions={len(rows)} more={int(has_more)}")
        for purge_id, row in rows:
            age_seconds = max(0, int((now - row["pending_at"]).total_seconds()))
            self.stdout.write(
                f"purge_id={purge_id} agency_id={row['agency_id']} "
                f"file_identifier={row['file_identifier']} age_seconds={age_seconds} "
                f"reason={row['reason']}"
            )
            if row["pending_at"] <= cutoff:
                overdue += 1
        if overdue:
            raise CommandError(
                f"{overdue} photo archive deletion(s) are older than {max_age_minutes} minutes"
            )
