"""Organization scoping and immutable identity for user dashboard preferences (issue #603)."""

from django.db import migrations


TABLE = "inventory_dashboard_preference"
FK = "cya_inventory_dashboard_preference_user_org_fk"
UUID = "cya_inventory_dashboard_preference_uuid"
TRIGGER = "cya_inventory_dashboard_preference_immutable_bu"


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_inventory", "InventoryDashboardPreference")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse inventory dashboard preferences while saved layouts exist (issue #603)"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0009_inventory_dashboard_preference")]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{FK}` "
                "FOREIGN KEY (organization_id,user_id) "
                "REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{UUID}` CHECK "
                "(cast(`id` as char charset binary) regexp "
                "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')",
                f"CREATE TRIGGER `{TRIGGER}` BEFORE UPDATE ON `{TABLE}` FOR EACH ROW BEGIN "
                "IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) "
                "OR NOT (BINARY OLD.`organization_id` <=> BINARY NEW.`organization_id`) "
                "OR NOT (BINARY OLD.`user_id` <=> BINARY NEW.`user_id`) "
                "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; "
                "END IF; END",
            ],
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `{TRIGGER}`",
                f"ALTER TABLE `{TABLE}` DROP CONSTRAINT `{UUID}`",
                f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `{FK}`",
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
