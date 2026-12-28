"""Database rules of maintenance files (SPEC 19.0.0 PHO-11, PHO-7; issue #809)."""

import importlib

from django.db import migrations

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")
_refuse, _receipt, _insert = RULES._refuse, RULES._receipt, RULES._insert
TABLES = {
    "maintenance_file": (
        "maint_file",
        ("id", "operation_id"),
        {
            "command_id": "command_receipt",
            "actor_user_id": "user",
            "draft_id": "maintenance_work_draft",
            "work_id": "maintenance_work",
            "stored_file_id": "stored_file",
        },
    ),
    "maintenance_file_event": (
        "maint_file_e",
        ("id", "operation_id"),
        {
            "command_id": "command_receipt",
            "actor_user_id": "user",
            "file_id": "maintenance_file",
        },
    ),
}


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
    return found


CONSTRAINTS = _constraints()

# The files numbered and counted together: those of a work record and of the draft it came from.
SAME_RECORD = (
    "(f.draft_id=NEW.draft_id OR f.work_id=NEW.work_id OR f.draft_id IN "
    "(SELECT d.id FROM maintenance_work_draft d WHERE d.work_id=NEW.work_id))"
)
EVENT_COMMANDS = (
    "((NEW.event_type IN ('INVOICE','NOT_INVOICE') AND r.command_type='MAINTENANCE_FILE_MARK') "
    "OR (NEW.event_type='REMOVE' AND r.command_type='MAINTENANCE_FILE_REMOVE') "
    "OR (NEW.event_type='PURGE' AND r.command_type='MAINTENANCE_FILE_PURGE'))"
)
RESPONSE_FILE = "JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))"
TRIGGERS = {
    "cya_maintenance_file_bi": _insert(
        "maintenance_file",
        _receipt(
            "r.operation_id=NEW.operation_id AND r.command_type='MAINTENANCE_FILE_ADD' "
            f"AND {RESPONSE_FILE}=NEW.id"
        )
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM stored_file s WHERE s.id=NEW.stored_file_id "
            "AND s.organization_id=NEW.organization_id AND s.command_id=NEW.command_id)",
            "a maintenance file is the stored file its command wrote",
        )
        + _refuse(
            "NEW.draft_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM maintenance_work_draft d "
            "WHERE d.id=NEW.draft_id AND d.organization_id=NEW.organization_id "
            "AND d.state='OPEN')",
            "files are added to an open draft",
        )
        + _refuse(
            "NEW.work_id IS NOT NULL AND EXISTS (SELECT 1 FROM maintenance_work_version v "
            "WHERE v.work_id=NEW.work_id AND v.event='VOIDED')",
            "voided work takes no files",
        )
        + _refuse(
            "NEW.sequence <> (SELECT COALESCE(MAX(f.sequence),0)+1 FROM maintenance_file f "
            f"WHERE f.organization_id=NEW.organization_id AND {SAME_RECORD})",
            "maintenance file sequence mismatch",
        )
        + _refuse(
            "(SELECT COUNT(*) FROM maintenance_file f "
            f"WHERE f.organization_id=NEW.organization_id AND {SAME_RECORD} "
            "AND NOT EXISTS (SELECT 1 FROM maintenance_file_event e "
            "WHERE e.file_id=f.id AND e.event_type='REMOVE')) >= 10",
            "a work record holds at most ten files",
        ),
    ),
    "cya_maintenance_file_event_bi": _insert(
        "maintenance_file_event",
        # A user, or the replay of a purge after a restore.
        _refuse(
            "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
            "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at "
            f"AND r.operation_id=NEW.operation_id AND {RESPONSE_FILE}=NEW.file_id "
            f"AND {EVENT_COMMANDS} "
            "AND ((NEW.actor_user_id IS NOT NULL AND r.actor_user_id=NEW.actor_user_id "
            "AND NEW.service_identity='' AND NEW.job_key='' "
            "AND r.service_identity IS NULL AND r.job_key IS NULL) "
            "OR (NEW.actor_user_id IS NULL AND r.actor_user_id IS NULL "
            "AND NEW.event_type IN ('REMOVE','PURGE') "
            "AND NEW.service_identity='worker.photo_purge_restore' AND NEW.job_key<>'' "
            "AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key)))",
            "maintenance receipt attribution mismatch",
        )
        + _refuse(
            "NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM maintenance_file_event e "
            "WHERE e.file_id=NEW.file_id)",
            "maintenance file event sequence mismatch",
        )
        # Removed once, then purged at most once; nothing else follows a removal.
        + _refuse(
            "(NEW.event_type='PURGE') <> EXISTS (SELECT 1 FROM maintenance_file_event e "
            "WHERE e.file_id=NEW.file_id AND e.event_type='REMOVE') "
            "OR EXISTS (SELECT 1 FROM maintenance_file_event e "
            "WHERE e.file_id=NEW.file_id AND e.event_type='PURGE')",
            "a maintenance file cannot change that way",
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
    files = apps.get_model("cya_maintenance", "MaintenanceFile").objects
    if files.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse maintenance files while one exists")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0009_work_files")]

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
