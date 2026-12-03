"""Record each agency database's applied migrations in its routing row, and who holds its fence
(TEN-11; issue #392). Routing database only.

Existing rows get no record, so each agency is refused until its next schema-owner migrate
(for_agencies -- migrate or migrate_agencies) writes one. An existing raised fence gets no holder;
a migration treats it as an operator's (it records but does not lower it). Reversing drops both
columns; the code before this release reads neither.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0003_agency_synthetic")]

    operations = [
        migrations.AddField(
            model_name="agency",
            name="applied_migrations",
            field=models.JSONField(default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="agency",
            name="maintenance_reason",
            field=models.CharField(blank=True, default="", editable=False, max_length=8),
        ),
        migrations.AddConstraint(
            model_name="agency",
            constraint=models.CheckConstraint(
                condition=models.Q(maintenance_reason__in=["", "MIGRATE", "MANUAL", "RESTORE"]),
                name="routing_agency_maintenance_reason",
            ),
        ),
    ]
