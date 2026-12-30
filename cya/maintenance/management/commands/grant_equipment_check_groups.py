"""Give the groups for equipment checks to an agency that had the module before them (MAZ-2).

Run once with for_agencies in the release that opens equipment checks (issue #845). It is one
audited command per agency with a fixed operation id: rerunning it writes nothing, and what an
Administrator changed since stays. An agency without Equipment maintenance is left alone; it gets
the groups when it subscribes.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.maintenance.bootstrap import grant_check_groups
from cya.maintenance.check_gate import equipment_checks_open
from cya.routing.modules import EQUIPMENT_MAINTENANCE, module_is_subscribed


class Command(BaseCommand):
    help = "Give the groups for equipment checks to agencies that had the module before (once)."

    def handle(self, *args, **options):
        if not equipment_checks_open():
            raise CommandError("equipment checks are not open in this release")
        if not module_is_subscribed(EQUIPMENT_MAINTENANCE):
            self.stdout.write("Skipped: no Equipment maintenance")
            return
        for organization in Organization.objects.order_by("id"):
            result = grant_check_groups(str(organization.pk))
            self.stdout.write(
                f"{organization.pk}: grants={result.body['grants_created']}"
                + ("; replayed the earlier run" if result.replayed else "")
            )
