"""Copy routing photo-purge markers to durable spool before an agency restore is released."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_purge import export_routing_photo_purges_for_restore


class Command(BaseCommand):
    help = "Export one agency's routing purge markers without connecting to its database."

    def add_arguments(self, parser):
        parser.add_argument("--agency-id", required=True)
        parser.add_argument("--limit", type=int, default=10000)

    def handle(self, *args, **options):
        agency_id = options["agency_id"]
        try:
            if str(UUID(agency_id)) != agency_id:
                raise ValueError
            count = export_routing_photo_purges_for_restore(
                agency_id, limit=options["limit"]
            )
        except (ValueError, OSError) as exc:
            raise CommandError("restore photo purge export failed safely") from exc
        self.stdout.write(f"agency={agency_id} exported={count}")
