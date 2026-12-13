"""List routing purge markers whose off-host image archive still needs operator deletion."""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingPhotoPurge, RoutingPhotoPurgeArchiveDeletion


class Command(BaseCommand):
    help = "List purged photo archive objects without an operator deletion receipt."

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
        deletions = RoutingPhotoPurgeArchiveDeletion.objects.using(ROUTING_ALIAS).values(
            "purge_id"
        )
        rows = list(
            RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
            .exclude(pk__in=deletions)
            .order_by("recorded_at", "pk")
            .values_list("pk", "agency_id", "file_identifier", "recorded_at")[: limit + 1]
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        overdue = 0
        self.stdout.write(f"pending_archive_deletions={len(rows)} more={int(has_more)}")
        for purge_id, agency_id, file_identifier, recorded_at in rows:
            age_seconds = max(0, int((now - recorded_at).total_seconds()))
            self.stdout.write(
                f"purge_id={purge_id} agency_id={agency_id} "
                f"file_identifier={file_identifier} age_seconds={age_seconds}"
            )
            if recorded_at <= cutoff:
                overdue += 1
        if overdue:
            raise CommandError(
                f"{overdue} photo archive deletion(s) are older than {max_age_minutes} minutes"
            )