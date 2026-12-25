"""Database rules for inventory_alert_state (SPEC 10.12 IRP-1, issue #602): the
organization-scoped command key, and guards that let only the condition job's running command
write a row, one revision at a time."""

from django.db import migrations

UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
# The command is still running while it has no audit row. ``since`` is the instant of the command
# that last changed the state; a change of what an active state covers keeps it.
RECEIPT = """IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='INVENTORY_CONDITION_ALERT'
  AND r.actor_user_id IS NULL AND r.service_identity='worker.inventory_conditions'
  AND r.recorded_at=IF({changed}, NEW.since, r.recorded_at)
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'alert state is written by its job'; END IF;"""

FORWARD = [
    "ALTER TABLE `inventory_alert_state` ADD CONSTRAINT `inv_alert_command_org_fk` FOREIGN KEY "
    "(`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) "
    "ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `inventory_alert_state` ADD CONSTRAINT `inv_alert_uuid` CHECK "
    f"(cast(`id` as char charset binary) regexp {UUID})",
    "CREATE TRIGGER `cya_inventory_alert_state_bi` BEFORE INSERT ON `inventory_alert_state` "
    f"FOR EACH ROW BEGIN\n{RECEIPT.format(changed='TRUE')}\n"
    "IF NEW.revision <> 1 OR NEW.state <> 'ACTIVE' THEN SIGNAL SQLSTATE '45000' "
    "SET MESSAGE_TEXT = 'alert state starts active at revision 1'; END IF;\nEND",
    "CREATE TRIGGER `cya_inventory_alert_state_bu` BEFORE UPDATE ON `inventory_alert_state` "
    f"FOR EACH ROW BEGIN\n{RECEIPT.format(changed='NEW.state <> OLD.state')}\n"
    "IF NEW.id <> OLD.id OR NEW.organization_id <> OLD.organization_id OR NEW.kind <> OLD.kind "
    "OR NEW.subject_key <> OLD.subject_key OR NEW.revision <> OLD.revision + 1 "
    "OR (NEW.state = OLD.state AND NEW.since <> OLD.since) "
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'alert state revision mismatch'; END IF;\n"
    "END",
    "CREATE TRIGGER `cya_inventory_alert_state_bd` BEFORE DELETE ON `inventory_alert_state` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'alert state is never deleted'",
]
REVERSE = [
    "DROP TRIGGER IF EXISTS `cya_inventory_alert_state_bd`",
    "DROP TRIGGER IF EXISTS `cya_inventory_alert_state_bu`",
    "DROP TRIGGER IF EXISTS `cya_inventory_alert_state_bi`",
    "ALTER TABLE `inventory_alert_state` DROP CONSTRAINT `inv_alert_uuid`",
    "ALTER TABLE `inventory_alert_state` DROP FOREIGN KEY `inv_alert_command_org_fk`",
]


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_inventory", "InventoryAlertState")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse while alert states hold rows (issue #602)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0005_inventory_alert_state")]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
