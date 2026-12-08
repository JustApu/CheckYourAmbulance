"""The agency's time zone in its routing entry (SPEC TIME-5; issue #484).

routing_agency gains station_zone, a copy of the organization's IANA zone, so the console shows it
in every state, closed included. Provisioning writes it; record_agency_zone fills entries made
before this migration. Neither the console nor the routing runtime login changes it; the operator
procedure for a zone change (issue #481) must change it together with the organization's.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0017_offboarding_drop")]

    operations = [
        migrations.AddField(
            model_name="agency",
            name="station_zone",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
    ]
