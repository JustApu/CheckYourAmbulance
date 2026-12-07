from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0013_move_designated_relay")]

    operations = [
        # Keep an agency-leading index available for the InnoDB foreign key while replacing the
        # previous index. On reverse, Django restores the old index before removing this one.
        migrations.AddIndex(
            model_name="routingauditoutbox",
            index=models.Index(
                fields=["agency", "created_at", "id"], name="routing_outbox_agency_time"
            ),
        ),
        migrations.RemoveIndex(
            model_name="routingauditoutbox",
            name="routing_outbox_agency",
        ),
    ]
