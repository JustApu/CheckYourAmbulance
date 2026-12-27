"""Append-only maintenance alert events and their per-recipient held emails (MAL-1 to MAL-4)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
RECEIPT = """IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='MAINTENANCE_DUE_ALERT_DAILY'
  AND r.actor_user_id IS NULL AND r.service_identity='worker.maintenance_alerts'
  AND r.recorded_at=NEW.recorded_at AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert event receipt mismatch'; END IF;"""
SUBJECT = """IF NEW.module <> 'vehicle_maintenance' OR NEW.subject_kind <> 'vehicle' OR NOT EXISTS (
 SELECT 1 FROM maintenance_rule r WHERE r.organization_id=NEW.organization_id
  AND r.id=NEW.rule_id AND r.vehicle_id=NEW.subject_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert event subject mismatch'; END IF;"""

FORWARD = [
    "ALTER TABLE `maintenance_alert_event` ADD CONSTRAINT `maint_alert_e_rule_fk` "
    "FOREIGN KEY (`organization_id`,`rule_id`) REFERENCES `maintenance_rule` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `maintenance_alert_event` ADD CONSTRAINT `maint_alert_e_command_fk` "
    "FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `maintenance_alert_event` ADD CONSTRAINT `cya_maint_alert_e_uuid` CHECK "
    f"(cast(`id` as char charset binary) regexp {UUID})",
    "ALTER TABLE `maintenance_alert_event` ADD CONSTRAINT `cya_maint_alert_e_rule_uuid` CHECK "
    f"(cast(`rule_id` as char charset binary) regexp {UUID})",
    "ALTER TABLE `maintenance_alert_event` ADD CONSTRAINT `cya_maint_alert_e_subject_uuid` CHECK "
    f"(cast(`subject_id` as char charset binary) regexp {UUID})",
    "ALTER TABLE `maintenance_alert` ADD CONSTRAINT `maint_alert_event_fk` "
    "FOREIGN KEY (`organization_id`,`event_id`) REFERENCES `maintenance_alert_event` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `maintenance_alert` ADD CONSTRAINT `maint_alert_recipient_fk` "
    "FOREIGN KEY (`organization_id`,`recipient_user_id`) REFERENCES `user` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `maintenance_alert` ADD CONSTRAINT `maint_alert_outbox_fk` "
    "FOREIGN KEY (`organization_id`,`outbox_id`) REFERENCES `notification_outbox` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `maintenance_alert` ADD CONSTRAINT `cya_maint_alert_uuid` CHECK "
    f"(cast(`id` as char charset binary) regexp {UUID})",
    "CREATE TRIGGER `cya_maintenance_alert_event_bi` BEFORE INSERT ON `maintenance_alert_event` "
    "FOR EACH ROW BEGIN\n" + RECEIPT + "\n" + SUBJECT + "\nEND",
    "CREATE TRIGGER `cya_maintenance_alert_event_bu` BEFORE UPDATE ON `maintenance_alert_event` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert events are append-only'",
    "CREATE TRIGGER `cya_maintenance_alert_event_bd` BEFORE DELETE ON `maintenance_alert_event` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alert events are append-only'",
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
    "CREATE TRIGGER `cya_maintenance_alert_bu` BEFORE UPDATE ON `maintenance_alert` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alerts are append-only'",
    "CREATE TRIGGER `cya_maintenance_alert_bd` BEFORE DELETE ON `maintenance_alert` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance alerts are append-only'",
]

REVERSE = [
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_bd`",
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_bu`",
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_bi`",
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_event_bd`",
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_event_bu`",
    "DROP TRIGGER IF EXISTS `cya_maintenance_alert_event_bi`",
    "ALTER TABLE `maintenance_alert` DROP FOREIGN KEY `maint_alert_outbox_fk`",
    "ALTER TABLE `maintenance_alert` DROP FOREIGN KEY `maint_alert_recipient_fk`",
    "ALTER TABLE `maintenance_alert` DROP FOREIGN KEY `maint_alert_event_fk`",
    "ALTER TABLE `maintenance_alert_event` DROP CONSTRAINT `cya_maint_alert_e_rule_uuid`",
    "ALTER TABLE `maintenance_alert_event` DROP CONSTRAINT `cya_maint_alert_e_subject_uuid`",
    "ALTER TABLE `maintenance_alert_event` DROP CONSTRAINT `cya_maint_alert_e_uuid`",
    "ALTER TABLE `maintenance_alert_event` DROP FOREIGN KEY `maint_alert_e_command_fk`",
    "ALTER TABLE `maintenance_alert_event` DROP FOREIGN KEY `maint_alert_e_rule_fk`",
]


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    event = apps.get_model("cya_maintenance", "MaintenanceAlertEvent")
    alert = apps.get_model("cya_maintenance", "MaintenanceAlert")
    if event.objects.using(alias).exists() or alert.objects.using(alias).exists():
        raise RuntimeError("cannot reverse maintenance alerts while event history exists")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_maintenance", "0010_work_file_rules"),
        ("cya_notifications", "0003_inventory_notifications"),
    ]

    operations = [
        migrations.CreateModel(
            name="MaintenanceAlertEvent",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("module", models.CharField(max_length=32)),
                ("subject_kind", models.CharField(max_length=16)),
                (
                    "subject_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "rule_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("cycle_key", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("stage", models.CharField(max_length=10)),
                ("outcome", models.CharField(max_length=10)),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_accounts.organization"
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_alert_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="maint_alert_e_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=(
                            "organization",
                            "module",
                            "subject_kind",
                            "subject_id",
                            "rule_id",
                            "cycle_key",
                            "stage",
                        ),
                        name="maint_alert_e_transition",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("module__in", ("vehicle_maintenance",)),
                            ("subject_kind", "vehicle"),
                        ),
                        name="maint_alert_e_module_subject",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("stage__in", ("DUE_SOON", "OVERDUE"))),
                        name="maint_alert_e_stage",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("outcome__in", ("SENT", "BASELINE", "BACKDATED"))),
                        name="maint_alert_e_outcome",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("cycle_key__regex", "^[0-9a-f]{64}$")),
                        name="maint_alert_e_cycle",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="MaintenanceAlert",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="alerts",
                        to="cya_maintenance.maintenancealertevent",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_accounts.organization"
                    ),
                ),
                (
                    "outbox",
                    models.OneToOneField(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_notifications.notificationoutbox",
                    ),
                ),
                (
                    "recipient_user",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.user",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_alert",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="maint_alert_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "event", "recipient_user"),
                        name="maint_alert_recipient",
                    ),
                ],
            },
        ),
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
        # Reverse guard is last, so it runs before trigger and table teardown.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
