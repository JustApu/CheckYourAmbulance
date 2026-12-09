"""Copy an agency's time zone into its routing entry, once (SPEC TIME-5; issue #484).

    manage.py for_agencies --all-agencies --include-suspended -- record_agency_zone {agency}

for_agencies runs it inside each agency's database. It reads the organization's IANA zone there
and writes it to the agency's routing entry if the entry has none, so the console shows the zone
in every state. Provisioning records it from #484 on; this fills entries made before. A closed
agency's database is gone, so its zone can't be recorded.

Running it again changes nothing. A recorded zone that differs from the agency's own is reported as
an error and left as it is: only the operator procedure for a zone change (TIME-5; issue #481,
change_agency_zone) changes it, together with the organization's.
"""

import zoneinfo

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.models import Organization
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency


class Command(BaseCommand):
    help = "Copy the agency's time zone into its routing entry if it has none."

    def add_arguments(self, parser):
        parser.add_argument("agency_id")

    def handle(self, *args, agency_id, **options):
        zones = list(Organization.objects.values_list("station_zone", flat=True))
        if len(zones) != 1 or zones[0] not in zoneinfo.available_timezones():
            raise CommandError("the agency's database has no single organization with a valid zone")
        zone = zones[0]
        entries = Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id)
        if entries.filter(station_zone="").update(station_zone=zone):
            self.stdout.write(f"recorded {zone}")
            return
        recorded = entries.values_list("station_zone", flat=True).first()
        if recorded is None:
            raise CommandError("no routing entry for this agency")
        if recorded != zone:
            raise CommandError("the recorded zone differs from the agency's own; left unchanged")
        self.stdout.write(f"already recorded {zone}")
