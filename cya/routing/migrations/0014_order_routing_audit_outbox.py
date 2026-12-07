from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0013_move_designated_relay")]

    operations = [
        migrations.RemoveIndex(
            model_name="routingauditoutbox",
            name="routing_outbox_agency",
        ),
        migrations.AddIndex(
            model_name="routingauditoutbox",
            index=models.Index(
                fields=["agency", "created_at", "id"], name="routing_outbox_agency"
            ),
        ),
    ]
