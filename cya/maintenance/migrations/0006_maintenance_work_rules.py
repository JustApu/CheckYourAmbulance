"""Database rules of maintenance work records (SPEC 19.0.0 MWK-1 to MWK-7, issue #808)."""

import importlib

from django.db import migrations

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")
_refuse, _receipt, _next_revision, _insert = (
    RULES._refuse,
    RULES._receipt,
    RULES._next_revision,
    RULES._insert,
)

_REVISION_KEYS = {"command_id": "command_receipt", "actor_user_id": "user"}
# table: (constraint prefix, columns that are ids, {column: table it refers to})
TABLES = {
    "maintenance_work": ("maint_work", ("id", "vehicle_id"), _REVISION_KEYS),
    "maintenance_work_version": (
        "maint_work_v",
        ("id", "odometer_reading_id", "hours_reading_id"),
        {**_REVISION_KEYS, "work_id": "maintenance_work"},
    ),
    "maintenance_work_rule": (
        "maint_work_r",
        ("id",),
        {"version_id": "maintenance_work_version", "rule_id": "maintenance_rule"},
    ),
    "maintenance_work_draft": (
        "maint_work_d",
        ("id", "vehicle_id"),
        {
            "command_id": "command_receipt",
            "created_by_id": "user",
            "updated_by_id": "user",
            "work_id": "maintenance_work",
        },
    ),
    "maintenance_work_problem_event": (
        "maint_work_p",
        ("id", "problem_id"),
        {**_REVISION_KEYS, "work_id": "maintenance_work"},
    ),
}
WITH_ROLES = ("maintenance_work_version", "maintenance_work_problem_event")
# A draft is edited in place; every other table only grows.
APPEND_ONLY = tuple(table for table in TABLES if table != "maintenance_work_draft")


def _constraints():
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
                    f"CHECK (cast(`{column}` as char charset binary) regexp {RULES.UUID})",
                    False,
                )
            )
    for table in WITH_ROLES:
        prefix = TABLES[table][0]
        for name in ("roles", "custom_roles"):
            found.append(
                (
                    table,
                    f"cya_{prefix}_{name}",
                    next(
                        definition
                        for _table, other, definition, _key in RULES.CONSTRAINTS
                        if other == f"cya_maint_rule_v_{name}"
                    ),
                    False,
                )
            )
    found.append(
        (
            "maintenance_work_draft",
            "cya_maint_work_d_rules",
            "CHECK (json_type(`rule_ids`) = 'ARRAY')",
            False,
        )
    )
    return found


CONSTRAINTS = _constraints()

WORK_COMMANDS = (
    "((NEW.event='POSTED' AND r.command_type='MAINTENANCE_WORK_POST') "
    "OR (NEW.event='CORRECTED' AND r.command_type='MAINTENANCE_WORK_CORRECT') "
    "OR (NEW.event='VOIDED' AND r.command_type='MAINTENANCE_WORK_VOID'))"
)
PROBLEM_COMMANDS = (
    "((NEW.event='LINKED' AND r.command_type='MAINTENANCE_WORK_PROBLEM_LINK') "
    "OR (NEW.event='UNLINKED' AND r.command_type='MAINTENANCE_WORK_PROBLEM_UNLINK'))"
)


def _draft_receipt(states):
    return _refuse(
        "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
        "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.updated_at "
        f"AND r.actor_user_id=NEW.updated_by_id AND r.service_identity IS NULL AND ({states}))",
        "maintenance receipt attribution mismatch",
    )


TRIGGERS = {
    "cya_maintenance_work_bi": _insert(
        "maintenance_work", _receipt("r.command_type='MAINTENANCE_WORK_POST'")
    ),
    "cya_maintenance_work_version_bi": _insert(
        "maintenance_work_version",
        _next_revision("maintenance_work_version", "p.work_id=NEW.work_id")
        # A void is final (MWK-4).
        + _refuse(
            "EXISTS (SELECT 1 FROM maintenance_work_version p "
            "WHERE p.organization_id=NEW.organization_id AND p.work_id=NEW.work_id "
            "AND p.event='VOIDED')",
            "voided work cannot change",
        )
        + _receipt(WORK_COMMANDS),
    ),
    "cya_maintenance_work_rule_bi": _insert(
        "maintenance_work_rule",
        # Only with its version, and only a rule of the same vehicle.
        _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_work_version v "
            "JOIN maintenance_work w ON w.id=v.work_id JOIN maintenance_rule m ON m.id=NEW.rule_id "
            "WHERE v.id=NEW.version_id AND v.organization_id=NEW.organization_id "
            "AND m.organization_id=NEW.organization_id AND m.vehicle_id=w.vehicle_id "
            "AND NOT EXISTS (SELECT 1 FROM maintenance_work_version n "
            "WHERE n.work_id=v.work_id AND n.revision>v.revision))",
            "work completes rules of its own vehicle",
        ),
    ),
    "cya_maintenance_work_problem_event_bi": _insert(
        "maintenance_work_problem_event",
        _next_revision(
            "maintenance_work_problem_event",
            "p.work_id=NEW.work_id AND p.problem_id=NEW.problem_id",
        )
        # LINKED and UNLINKED alternate, starting with LINKED.
        + _refuse(
            "(NEW.event='LINKED') <> (NEW.revision % 2 = 1)",
            "a problem link cannot change that way",
        )
        + _receipt(PROBLEM_COMMANDS),
    ),
    "cya_maintenance_work_draft_bi": _insert(
        "maintenance_work_draft",
        _refuse(
            "NEW.revision<>1 OR NEW.state<>'OPEN' OR NEW.created_at<>NEW.updated_at "
            "OR NEW.created_by_id<>NEW.updated_by_id",
            "a maintenance draft starts open",
        )
        + _draft_receipt("r.command_type='MAINTENANCE_WORK_DRAFT_SAVE'"),
    ),
    "cya_maintenance_work_draft_bu": (
        "CREATE TRIGGER `cya_maintenance_work_draft_bu` BEFORE UPDATE ON `maintenance_work_draft`\n"
        "FOR EACH ROW BEGIN\n"
        + _refuse(
            "OLD.state<>'OPEN' OR NEW.revision<>OLD.revision+1 OR NEW.id<>OLD.id "
            "OR NEW.organization_id<>OLD.organization_id OR NEW.vehicle_id<>OLD.vehicle_id "
            "OR NEW.created_by_id<>OLD.created_by_id OR NEW.created_at<>OLD.created_at",
            "a maintenance draft cannot change that way",
        )
        + _draft_receipt(
            "(NEW.state='OPEN' AND r.command_type='MAINTENANCE_WORK_DRAFT_SAVE') "
            "OR (NEW.state='CANCELLED' AND r.command_type='MAINTENANCE_WORK_DRAFT_CANCEL') "
            "OR (NEW.state='POSTED' AND r.command_type='MAINTENANCE_WORK_POST')"
        )
        + "END"
    ),
    "cya_maintenance_work_draft_bd": (
        "CREATE TRIGGER `cya_maintenance_work_draft_bd` BEFORE DELETE ON `maintenance_work_draft` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a draft is cancelled, not deleted'"
    ),
    **{
        f"cya_{table}_{suffix}": f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} "
        f"ON `{table}` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for table in APPEND_ONLY
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    },
}


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("MaintenanceWork", "MaintenanceWorkDraft"):
        if apps.get_model("cya_maintenance", name).objects.using(alias).exists():
            raise RuntimeError("cannot reverse maintenance work while its tables hold rows")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0005_maintenance_work")]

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
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
