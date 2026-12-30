"""Append-only events of the email about equipment checks, and who got each (SPEC MAL-1, #843)."""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")
_refuse, _insert = RULES._refuse, RULES._insert
EVENT, ALERT = "equipment_check_alert_event", "equipment_check_alert"
PREFIXES = {EVENT: "eq_alert_e", ALERT: "eq_alert_a"}
# (table, name, its columns, the table it refers to, the columns there)
KEYS = [
    (EVENT, "eq_alert_e_command_org_fk", ("command_id",), "command_receipt", ("id",)),
    (
        EVENT,
        "eq_alert_e_checklist_fk",
        ("checklist_id", "asset_id"),
        "equipment_checklist",
        ("id", "asset_id"),
    ),
    (
        EVENT,
        "eq_alert_e_item_fk",
        ("item_id", "checklist_id", "asset_id"),
        "equipment_checklist_item",
        ("id", "checklist_id", "asset_id"),
    ),
    (ALERT, "eq_alert_a_event_org_fk", ("event_id",), EVENT, ("id",)),
    (ALERT, "eq_alert_a_recipient_user_org_fk", ("recipient_user_id",), "user", ("id",)),
    (ALERT, "eq_alert_a_outbox_org_fk", ("outbox_id",), "notification_outbox", ("id",)),
]
TRIGGERS = [
    _insert(
        EVENT,
        _refuse(
            "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
            "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at "
            "AND r.command_type='EQUIPMENT_CHECK_ALERT_DAILY' AND r.actor_user_id IS NULL "
            "AND r.service_identity='worker.maintenance_alerts')",
            "equipment check alert event receipt mismatch",
        )
        + _refuse(
            "NEW.item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM equipment_checklist_item i "
            "WHERE i.id=NEW.item_id AND i.organization_id=NEW.organization_id "
            "AND i.kind='expiration_date')",
            "a date alert is about an expiration date",
        ),
    ),
    _insert(
        ALERT,
        _refuse(
            f"NOT EXISTS (SELECT 1 FROM {EVENT} e "
            "JOIN notification_outbox n ON n.organization_id=e.organization_id "
            "AND n.command_id=e.command_id WHERE e.id=NEW.event_id "
            "AND e.organization_id=NEW.organization_id AND e.outcome='SENT' "
            "AND n.id=NEW.outbox_id AND n.recipient_user_id=NEW.recipient_user_id "
            "AND n.event_type='maintenance.equipment_check_alert' "
            "AND n.source_event_type='equipment_check_alert' AND n.source_event_id=e.id "
            "AND n.channel='EMAIL' AND n.digest_due_at IS NOT NULL)",
            "an equipment check alert needs its matching held email",
        ),
    ),
    *(
        f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` FOR EACH ROW "
        "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for table in PREFIXES
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    ),
]


def _key(table, name, columns, target, target_columns):
    source, destination = (
        ",".join(f"`{column}`" for column in ("organization_id", *each))
        for each in (columns, target_columns)
    )
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY ({source}) "
        f"REFERENCES `{target}` ({destination}) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


def refuse_reverse_with_rows(apps, schema_editor):
    events = apps.get_model("cya_equipment_maintenance", "EquipmentCheckAlertEvent").objects
    if events.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse equipment check alerts while event history exists")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_equipment_maintenance", "0007_schedule_zone_change"),
        ("cya_notifications", "0003_inventory_notifications"),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentCheckAlertEvent",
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
                    "checklist_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "asset_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("due_at", models.DateTimeField(null=True)),
                (
                    "item_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("observed_date", models.DateField(null=True)),
                ("days", models.PositiveIntegerField(null=True)),
                ("outcome", models.CharField(max_length=10)),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_core.commandreceipt"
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
                "db_table": "equipment_check_alert_event",
            },
        ),
        migrations.CreateModel(
            name="EquipmentCheckAlert",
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
                        on_delete=django.db.models.deletion.PROTECT, to="cya_accounts.organization"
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
                        to="cya_equipment_maintenance.equipmentcheckalertevent",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_check_alert",
            },
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalertevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="eq_alert_e_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalertevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "asset_id", "due_at"), name="eq_alert_e_due_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalertevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "asset_id", "item_id", "observed_date", "days"),
                name="eq_alert_e_date_once",
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalertevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("days__isnull", True),
                        ("due_at__isnull", False),
                        ("item_id__isnull", True),
                        ("observed_date__isnull", True),
                    ),
                    models.Q(
                        ("days__isnull", False),
                        ("days__lte", 365),
                        ("due_at__isnull", True),
                        ("item_id__isnull", False),
                        ("observed_date__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="eq_alert_e_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalertevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ("SENT", "BASELINE"))), name="eq_alert_e_outcome"
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalert",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="eq_alert_a_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentcheckalert",
            constraint=models.UniqueConstraint(
                fields=("organization", "event", "recipient_user"), name="eq_alert_a_recipient"
            ),
        ),
        migrations.RunSQL(
            sql=[
                *(_key(*key) for key in KEYS),
                *(
                    f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{prefix}_id_uuid` CHECK "
                    f"(cast(`id` as char charset binary) regexp {RULES.UUID})"
                    for table, prefix in PREFIXES.items()
                ),
                *TRIGGERS,
            ],
            # The tables go next, and their triggers with them. The keys go first: a unique
            # index that a key uses could not be dropped.
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, *_columns in reversed(KEYS)
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
