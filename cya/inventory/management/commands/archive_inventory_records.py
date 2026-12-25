"""Archive the finished Inventory records each agency's rules make due (SPEC IRP-5; issue #606).

Run daily through for_agencies (cya-archive-inventory-records), which runs it only in an agency
with Inventory. Each record is archived once by its own audited command; an interrupted or
repeated run continues where it stopped. Held records and records with open work are skipped.
"""

from django.core.management.base import BaseCommand

from cya.accounts.models import Organization
from cya.inventory.archive import MAX_PER_TYPE, run_job


class Command(BaseCommand):
    help = "Archive finished inventory records that each agency's archive rules make due."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=MAX_PER_TYPE)

    def handle(self, *args, **options):
        for org in Organization.objects.filter(active=True).order_by("id"):
            report = run_job(str(org.pk), limit=options["limit"])
            self.stdout.write(f"{org.pk}: archived={report.archived} skipped={report.skipped}")
