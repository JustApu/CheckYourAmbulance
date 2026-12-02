"""TEN-11 fence: an agency maintenance flag and schema generation (issue #363). Routing DB only."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="agency",
            name="maintenance",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="agency",
            name="schema_generation",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
