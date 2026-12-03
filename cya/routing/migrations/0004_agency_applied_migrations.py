"""Record each agency database's applied migrations in its routing row (TEN-11; issue #392).

Routing database only. Existing rows get no record, so each agency is refused until its next
schema-owner migrate (for_agencies -- migrate or migrate_agencies) writes one. Reversing drops the
column; the code before this release does not read it.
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
    ]
