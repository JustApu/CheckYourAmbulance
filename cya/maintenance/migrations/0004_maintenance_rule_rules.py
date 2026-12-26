"""Database rules of maintenance templates, rules and margins (SPEC 19.0.0 MRL-1 to MRL-8, #807)."""

from django.db import migrations

# table: (constraint prefix, columns that are ids, {column: table it refers to})
_REVISION_KEYS = {"command_id": "command_receipt", "actor_user_id": "user"}
TABLES = {
    "maintenance_template": ("maint_tpl", ("id", "template_key"), _REVISION_KEYS),
    "maintenance_rule": (
        "maint_rule",
        ("id",),
        {**_REVISION_KEYS, "vehicle_id": "vehicle"},
    ),
    "maintenance_rule_version": (
        "maint_rule_v",
        ("id",),
        {
            **_REVISION_KEYS,
            "rule_id": "maintenance_rule",
            "source_template_id": "maintenance_template",
        },
    ),
    "maintenance_setting": ("maint_set", ("id",), _REVISION_KEYS),
}
REVISIONED = tuple(table for table in TABLES if table != "maintenance_rule")
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"


def _constraints():
    """(table, name, definition, whether it is a foreign key)."""
    found = []
    for table, (prefix, ids, keys) in TABLES.items():
        for column, target in keys.items():
            found.append(
                (
                    table,
                    f"{prefix}_{column.removesuffix('_id')}_org_fk",
                    f"FOREIGN KEY (`organization_id`,`{column}`) REFERENCES `{target}` "
                    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
                    True,
                )
            )
        for column in ids:
            found.append(
                (
                    table,
                    f"cya_{prefix}_{column}_uuid",
                    f"CHECK (cast(`{column}` as char charset binary) regexp {UUID})",
                    False,
                )
            )
    for table in REVISIONED:
        prefix = TABLES[table][0]
        found.append(
            (
                table,
                f"cya_{prefix}_roles",
                "CHECK (json_type(`actor_roles_at_time`) = 'ARRAY' and "
                "json_length(`actor_roles_at_time`) <= 6 and "
                'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER",'
                '"ADMINISTRATOR"]\',`actor_roles_at_time`))',
                False,
            )
        )
        found.append(
            (
                table,
                f"cya_{prefix}_custom_roles",
                "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
                False,
            )
        )
    return found


CONSTRAINTS = _constraints()


def _refuse(condition, message):
    return (
        f"  IF {condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


def _receipt(commands):
    return _refuse(
        "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
        "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at "
        "AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL "
        f"AND {commands})",
        "maintenance receipt attribution mismatch",
    )


def _next_revision(table, same):
    return _refuse(
        f"NEW.revision <> (SELECT COALESCE(MAX(p.revision),0)+1 FROM {table} p "
        f"WHERE p.organization_id=NEW.organization_id AND {same})",
        "maintenance revision mismatch",
    )


def _insert(table, body):
    return (
        f"CREATE TRIGGER `cya_{table}_bi` BEFORE INSERT ON `{table}`\nFOR EACH ROW BEGIN\n{body}END"
    )


# The event of a rule version and the command that may write it.
RULE_COMMANDS = (
    "((NEW.event='CREATED' AND r.command_type IN "
    "('MAINTENANCE_RULE_CREATE','MAINTENANCE_TEMPLATE_APPLY')) "
    "OR (NEW.event='CHANGED' AND r.command_type='MAINTENANCE_RULE_CHANGE') "
    "OR (NEW.event='ENDED' AND r.command_type='MAINTENANCE_RULE_END') "
    "OR (NEW.event='RESTARTED' AND r.command_type='MAINTENANCE_RULE_RESTART'))"
)
INSERT_TRIGGERS = (
    _insert(
        "maintenance_template",
        _next_revision("maintenance_template", "p.template_key=NEW.template_key")
        + _refuse(
            "EXISTS (SELECT 1 FROM maintenance_template p "
            "WHERE p.organization_id=NEW.organization_id AND p.template_key=NEW.template_key "
            "AND BINARY p.module<>BINARY NEW.module)",
            "a maintenance template keeps its module",
        )
        + _receipt(
            "r.command_type IN ('MAINTENANCE_TEMPLATE_SAVE','MAINTENANCE_TEMPLATE_SET_ACTIVE')"
        ),
    ),
    _insert(
        "maintenance_rule",
        _receipt("r.command_type IN ('MAINTENANCE_RULE_CREATE','MAINTENANCE_TEMPLATE_APPLY')"),
    ),
    _insert(
        "maintenance_rule_version",
        _next_revision("maintenance_rule_version", "p.rule_id=NEW.rule_id")
        # An ended rule can only be restarted; an active one cannot be restarted (MRL-7).
        + _refuse(
            "NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM maintenance_rule_version p "
            "WHERE p.organization_id=NEW.organization_id AND p.rule_id=NEW.rule_id "
            "AND p.revision=NEW.revision-1 AND p.active=(NEW.event<>'RESTARTED'))",
            "a maintenance rule cannot change that way",
        )
        + _refuse(
            "NEW.source_template_id IS NOT NULL AND NOT EXISTS (SELECT 1 "
            "FROM maintenance_template t WHERE t.id=NEW.source_template_id "
            "AND t.organization_id=NEW.organization_id AND t.module='vehicle_maintenance')",
            "a vehicle rule needs a vehicle template",
        )
        + _receipt(RULE_COMMANDS),
    ),
    _insert(
        "maintenance_setting",
        _next_revision("maintenance_setting", "BINARY p.module=BINARY NEW.module")
        + _receipt("r.command_type='MAINTENANCE_MARGINS_SET'"),
    ),
)
APPEND_ONLY = tuple(
    f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    for table in TABLES
    for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
)


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in (
        "MaintenanceTemplate",
        "MaintenanceRule",
        "MaintenanceRuleVersion",
        "MaintenanceSetting",
    ):
        if apps.get_model("cya_maintenance", name).objects.using(alias).exists():
            raise RuntimeError("cannot reverse the maintenance rules while their tables hold rows")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0003_maintenance_rules")]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` {definition}"
                for table, name, definition, _is_key in CONSTRAINTS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP {'FOREIGN KEY' if is_key else 'CONSTRAINT'} `{name}`"
                for table, name, _definition, is_key in reversed(CONSTRAINTS)
            ],
        ),
        migrations.RunSQL(
            sql=[*INSERT_TRIGGERS, *APPEND_ONLY],
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`"
                for table in reversed(TABLES)
                for suffix in ("bd", "bu", "bi")
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
