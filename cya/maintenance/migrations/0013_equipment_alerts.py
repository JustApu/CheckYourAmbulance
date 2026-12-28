"""Allow Equipment's asset due alerts through the shared maintenance alert tables."""

from django.db import migrations, models

RECEIPT = """IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='MAINTENANCE_DUE_ALERT_DAILY'
  AND r.actor_user_id IS NULL AND r.service_identity='worker.maintenance_alerts'
  AND r.recorded_at=NEW.recorded_at AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert event receipt mismatch'; END IF;"""

SUBJECT = """IF NOT (
 (NEW.module='vehicle_maintenance' AND NEW.subject_kind='vehicle' AND EXISTS (
  SELECT 1 FROM maintenance_rule r WHERE r.organization_id=NEW.organization_id
   AND r.id=NEW.rule_id AND r.vehicle_id=NEW.subject_id))
 OR
 (NEW.module='equipment_maintenance' AND NEW.subject_kind='asset' AND EXISTS (
  SELECT 1 FROM maintenance_rule r WHERE r.organization_id=NEW.organization_id
   AND r.id=NEW.rule_id AND r.asset_id=NEW.subject_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert event subject mismatch'; END IF;"""

FORWARD = [
    "DROP TRIGGER `cya_maintenance_alert_event_bi`",
    "DROP TRIGGER `cya_maintenance_alert_bi`",
    "CREATE TRIGGER `cya_maintenance_alert_event_bi` BEFORE INSERT ON `maintenance_alert_event` "
    "FOR EACH ROW BEGIN\n" + RECEIPT + "\n" + SUBJECT + "\nEND",
    "CREATE TRIGGER `cya_maintenance_alert_bi` BEFORE INSERT ON `maintenance_alert` "
    "FOR EACH ROW BEGIN\n"
    "IF NOT EXISTS (SELECT 1 FROM maintenance_alert_event e "
    "JOIN notification_outbox n ON n.organization_id=e.organization_id AND n.command_id=e.command_id "
    "WHERE e.id=NEW.event_id AND e.organization_id=NEW.organization_id AND e.outcome='SENT' "
    "AND n.id=NEW.outbox_id AND n.recipient_user_id=NEW.recipient_user_id "
    "AND ((e.module='vehicle_maintenance' AND n.event_type='maintenance.vehicle_rule_due') "
    "OR (e.module='equipment_maintenance' AND n.event_type='maintenance.equipment_rule_due')) "
    "AND n.source_event_type='maintenance_rule_due_transition' "
    "AND n.source_event_id=e.id AND n.channel='EMAIL' AND n.digest_due_at IS NOT NULL) "
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert needs its matching held email'; END IF;\n"
    "END",
]

REVERSE = [
    "DROP TRIGGER `cya_maintenance_alert_bi`",
    "DROP TRIGGER `cya_maintenance_alert_event_bi`",
    "CREATE TRIGGER `cya_maintenance_alert_event_bi` BEFORE INSERT ON `maintenance_alert_event` "
    "FOR EACH ROW BEGIN\n"
    + RECEIPT
    + "\nIF NEW.module <> 'vehicle_maintenance' OR NEW.subject_kind <> 'vehicle' OR NOT EXISTS (\n"
    " SELECT 1 FROM maintenance_rule r WHERE r.organization_id=NEW.organization_id\n"
    "  AND r.id=NEW.rule_id AND r.vehicle_id=NEW.subject_id)\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert event subject mismatch'; END IF;\nEND",
    "CREATE TRIGGER `cya_maintenance_alert_bi` BEFORE INSERT ON `maintenance_alert` "
    "FOR EACH ROW BEGIN\n"
    "IF NOT EXISTS (SELECT 1 FROM maintenance_alert_event e "
    "JOIN notification_outbox n ON n.organization_id=e.organization_id AND n.command_id=e.command_id "
    "WHERE e.id=NEW.event_id AND e.organization_id=NEW.organization_id AND e.outcome='SENT' "
    "AND n.id=NEW.outbox_id AND n.recipient_user_id=NEW.recipient_user_id "
    "AND n.event_type='maintenance.vehicle_rule_due' "
    "AND n.source_event_type='maintenance_rule_due_transition' "
    "AND n.source_event_id=e.id AND n.channel='EMAIL' AND n.digest_due_at IS NOT NULL) "
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert needs its matching held email'; END IF;\n"
    "END",
]


def refuse_reverse_with_equipment_alerts(apps, schema_editor):
    alias = schema_editor.connection.alias
    events = apps.get_model("cya_maintenance", "MaintenanceAlertEvent").objects.using(alias)
    if events.filter(module="equipment_maintenance", subject_kind="asset").exists():
        raise RuntimeError("cannot reverse equipment alert support while equipment events remain")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0012_asset_subjects")]

    operations = [
        migrations.RemoveConstraint(
            model_name="maintenancealertevent", name="maint_alert_e_module_subject"
        ),
        migrations.AddConstraint(
            model_name="maintenancealertevent",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(module="vehicle_maintenance", subject_kind="vehicle")
                    | models.Q(module="equipment_maintenance", subject_kind="asset")
                ),
                name="maint_alert_e_module_subject",
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
        # Run first on reversal, before restoring the vehicle-only CHECK or triggers.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_equipment_alerts),
    ]
