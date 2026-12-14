"""expiry_warning_setting: expiration warning intervals (SPEC 18.0.0 EXW-1, EXW-4; issue #609).

Append-only revisions per (organization, scope), attributed to the EXPIRY_WARNING_SET command.
The insert guard numbers revisions consecutively per scope and checks the days list: 0 to 5
distinct whole days from 1 to 365, largest first. A use_default revision has no days. Reversing
refuses while the table holds rows.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

UUID = "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
ROLES = (
    "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 5 and "
    'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\','
    "`actor_roles_at_time`)"
)
DAYS = (
    "json_type(`days`) = 'ARRAY' and json_length(`days`) <= 5 "
    "and (`use_default` = 0 or json_length(`days`) = 0)"
)

FOREIGN_KEYS = [
    (
        "expiry_warning_setting",
        f"cya_expiry_warning_setting_{column}_org_fk",
        f"ALTER TABLE `expiry_warning_setting` ADD CONSTRAINT "
        f"`cya_expiry_warning_setting_{column}_org_fk` FOREIGN KEY "
        f"(organization_id,{column}) REFERENCES `{target}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for column, target in [("actor_user_id", "user"), ("command_id", "command_receipt")]
]

CHECKS = [
    ("expiry_warning_setting", "cya_expiry_warning_setting_roles", ROLES),
    ("expiry_warning_setting", "cya_expiry_warning_setting_uuid", UUID),
    ("expiry_warning_setting", "cya_expiry_warning_setting_days", DAYS),
]

TRIGGERS = {
    "cya_expiry_warning_setting_bd": "CREATE TRIGGER cya_expiry_warning_setting_bd BEFORE DELETE ON expiry_warning_setting FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_expiry_warning_setting_bi": r"""CREATE TRIGGER cya_expiry_warning_setting_bi BEFORE INSERT ON expiry_warning_setting
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT JSON_LENGTH(NEW.days);
DECLARE day_value TEXT;
DECLARE previous INT DEFAULT 366;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='EXPIRY_WARNING_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expiry warning receipt attribution mismatch'; END IF;
IF NEW.revision <> 1 + (SELECT COUNT(*) FROM expiry_warning_setting s
 WHERE s.organization_id=NEW.organization_id AND s.scope=NEW.scope)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expiry warning revision mismatch'; END IF;
WHILE i < n DO
 SET day_value = JSON_UNQUOTE(JSON_EXTRACT(NEW.days, CONCAT('$[', i, ']')));
 IF JSON_TYPE(JSON_EXTRACT(NEW.days, CONCAT('$[', i, ']'))) <> 'INTEGER'
  OR CAST(day_value AS SIGNED) < 1 OR CAST(day_value AS SIGNED) >= previous
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expiry warning days must be distinct whole days from 1 to 365, largest first'; END IF;
 SET previous = CAST(day_value AS SIGNED);
 SET i = i + 1;
END WHILE;
END""",
    "cya_expiry_warning_setting_bu": "CREATE TRIGGER cya_expiry_warning_setting_bu BEFORE UPDATE ON expiry_warning_setting FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while expiry_warning_setting holds a row; it runs first on reverse."""
    model = apps.get_model("cya_core", "ExpiryWarningSetting")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse cya_core 0004 while expiry_warning_setting holds rows (issue #609); "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.CreateModel(
            name="ExpiryWarningSetting",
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
                ("scope", models.CharField(max_length=30)),
                ("revision", models.PositiveIntegerField()),
                ("days", models.JSONField(default=list)),
                ("use_default", models.BooleanField(default=False)),
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                "db_table": "expiry_warning_setting",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="expiry_warn_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "scope", "revision"), name="expiry_warn_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("scope__in", ("DEFAULT", "VEHICLE_CHECKS"))),
                        name="expiry_warn_scope",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="expiry_warn_rev"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("scope", "DEFAULT"), ("use_default", True), _negated=True
                        ),
                        name="expiry_warn_default_has_days",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
