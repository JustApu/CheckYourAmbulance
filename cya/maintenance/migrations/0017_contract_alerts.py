"""Append-only contract alert events and their per-person held emails (SPEC MAL-1 to MAL-4, #813)."""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")
_refuse, _insert = RULES._refuse, RULES._insert
# table: (constraint prefix, {column: table it refers to})
TABLES = {
    "maintenance_contract_alert_event": (
        "maint_con_e",
        {"command_id": "command_receipt", "contract_id": "maintenance_contract"},
    ),
    "maintenance_contract_alert": (
        "maint_con_a",
        {
            "event_id": "maintenance_contract_alert_event",
            "recipient_user_id": "user",
            "outbox_id": "notification_outbox",
        },
    ),
}
KEYS = [
    (table, f"{prefix}_{column.removesuffix('_id')}_org_fk", column, target)
    for table, (prefix, keys) in TABLES.items()
    for column, target in keys.items()
]
TRIGGERS = {
    "cya_maintenance_contract_alert_event_bi": _insert(
        "maintenance_contract_alert_event",
        _refuse(
            "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
            "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at "
            "AND r.command_type='MAINTENANCE_CONTRACT_ALERT_DAILY' AND r.actor_user_id IS NULL "
            "AND r.service_identity='worker.maintenance_alerts')",
            "contract alert event receipt mismatch",
        )
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_term t "
            "WHERE t.organization_id=NEW.organization_id AND t.contract_id=NEW.contract_id "
            "AND t.number=NEW.number AND t.end_on=NEW.end_on)",
            "a contract alert is about the end of one of its terms",
        )
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_subject s "
            "WHERE s.organization_id=NEW.organization_id AND s.contract_id=NEW.contract_id "
            "AND ((NEW.module='vehicle_maintenance' AND s.vehicle_id IS NOT NULL) "
            "OR (NEW.module='equipment_maintenance' AND s.asset_id IS NOT NULL)))",
            "a contract alert is of a module that the contract is about",
        ),
    ),
    "cya_maintenance_contract_alert_bi": _insert(
        "maintenance_contract_alert",
        _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_alert_event e "
            "JOIN notification_outbox n ON n.organization_id=e.organization_id "
            "AND n.command_id=e.command_id WHERE e.id=NEW.event_id "
            "AND e.organization_id=NEW.organization_id AND e.outcome='SENT' "
            "AND n.id=NEW.outbox_id AND n.recipient_user_id=NEW.recipient_user_id "
            "AND ((e.module='vehicle_maintenance' "
            "AND n.event_type='maintenance.vehicle_contract_expiry') "
            "OR (e.module='equipment_maintenance' "
            "AND n.event_type='maintenance.equipment_contract_expiry')) "
            "AND n.source_event_type='maintenance_contract_expiry' AND n.source_event_id=e.id "
            "AND n.channel='EMAIL' AND n.digest_due_at IS NOT NULL)",
            "a contract alert needs its matching held email",
        ),
    ),
    **{
        f"cya_{table}_{suffix}": f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} "
        f"ON `{table}` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for table in TABLES
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    },
}


def refuse_reverse_with_rows(apps, schema_editor):
    events = apps.get_model("cya_maintenance", "MaintenanceContractAlertEvent").objects
    if events.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse contract alerts while event history exists")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_maintenance", "0016_contract_files"),
        ("cya_notifications", "0003_inventory_notifications"),
    ]

    operations = [
        migrations.CreateModel(
            name="MaintenanceContractAlertEvent",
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
                ("number", models.PositiveIntegerField()),
                ("end_on", models.DateField()),
                ("days", models.PositiveIntegerField()),
                ("outcome", models.CharField(max_length=10)),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "contract",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_maintenance.maintenancecontract",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_contract_alert_event",
            },
        ),
        migrations.CreateModel(
            name="MaintenanceContractAlert",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "outbox",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_notifications.notificationoutbox",
                    ),
                ),
                (
                    "recipient_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="alerts",
                        to="cya_maintenance.maintenancecontractalertevent",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_contract_alert",
            },
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalertevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_con_e_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalertevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "module", "contract", "number", "end_on", "days"),
                name="maint_con_e_once",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalertevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("module__in", ("vehicle_maintenance", "equipment_maintenance"))
                ),
                name="maint_con_e_module",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalertevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("days__lte", 365)), name="maint_con_e_days"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalertevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ("SENT", "BASELINE", "BACKDATED"))),
                name="maint_con_e_outcome",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalert",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_con_a_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancecontractalert",
            constraint=models.UniqueConstraint(
                fields=("organization", "event", "recipient_user"), name="maint_con_a_recipient"
            ),
        ),
        migrations.RunSQL(
            sql=[
                *(
                    f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                    f"(`organization_id`,`{column}`) REFERENCES `{target}` "
                    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
                    for table, name, column, target in KEYS
                ),
                *(
                    f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{prefix}_id_uuid` CHECK "
                    f"(cast(`id` as char charset binary) regexp {RULES.UUID})"
                    for table, (prefix, _keys) in TABLES.items()
                ),
                *TRIGGERS.values(),
            ],
            # The tables go next, and their triggers with them. The keys go first: a unique
            # index that a key uses could not be dropped.
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _column, _target in reversed(KEYS)
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
