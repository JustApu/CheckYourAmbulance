"""Mark synthetic test agencies (SPEC 10.0.0 TEN-12; issue #364). Routing database only.

Existing rows become non-synthetic; none starts with the synthetic name prefix.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0002_agency_maintenance")]

    operations = [
        migrations.AddField(
            model_name="agency",
            name="synthetic",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="agency",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(synthetic=True, name__startswith="Synthetic test agency")
                    | (
                        models.Q(synthetic=False)
                        & ~models.Q(name__startswith="Synthetic test agency")
                    )
                ),
                name="routing_agency_synthetic_name",
            ),
        ),
    ]
