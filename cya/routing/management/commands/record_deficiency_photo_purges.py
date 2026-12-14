"""Record shared-spool photo purge intents in the routing database only."""

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_purge import record_spooled_purges


class Command(BaseCommand):
    help = "Record pending deficiency photo purge markers in routing DB."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        try:
            report = record_spooled_purges(limit=options["limit"])
        except (ValueError, OSError) as exc:
            raise CommandError("routing photo purge recording failed safely") from exc
        self.stdout.write(f"recorded={report.recorded} errors={report.errors}")
        if report.errors:
            raise CommandError(f"{report.errors} photo purge spool record(s) need attention")
