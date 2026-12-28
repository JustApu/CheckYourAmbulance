"""Database rules of warranties and service contracts (SPEC 19.0.0 MCO-1 to MCO-6, issue #813)."""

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
_PART_KEYS = {**_REVISION_KEYS, "contract_id": "maintenance_contract"}
# table: (constraint prefix, columns that are ids, {column: table it refers to})
TABLES = {
    "maintenance_contract": ("maint_con", ("id",), _REVISION_KEYS),
    "maintenance_contract_version": ("maint_con_v", ("id", "vendor_id"), _PART_KEYS),
    "maintenance_contract_reason": (
        "maint_con_r",
        ("id",),
        {"version_id": "maintenance_contract_version"},
    ),
    "maintenance_contract_term": ("maint_con_t", ("id",), _PART_KEYS),
    "maintenance_contract_cost": ("maint_con_c", ("id",), _PART_KEYS),
    "maintenance_contract_coverage": ("maint_con_x", ("id",), _PART_KEYS),
    "maintenance_contract_subject": (
        "maint_con_s",
        ("id", "vehicle_id", "asset_id"),
        _PART_KEYS,
    ),
    "maintenance_contract_link": (
        "maint_con_l",
        ("id",),
        {**_PART_KEYS, "work_id": "maintenance_work"},
    ),
}
WITH_ROLES = tuple(
    table
    for table in TABLES
    if table not in ("maintenance_contract", "maintenance_contract_reason")
)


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
        for name in ("roles", "custom_roles") if table in WITH_ROLES else ():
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

CREATE = "'MAINTENANCE_CONTRACT_CREATE'"
VERSION_COMMANDS = (
    f"((NEW.event='CREATED' AND r.command_type={CREATE}) "
    "OR (NEW.event='CHANGED' AND r.command_type='MAINTENANCE_CONTRACT_CHANGE') "
    "OR (NEW.event='ENDED' AND r.command_type='MAINTENANCE_CONTRACT_END'))"
)
TERM_COMMANDS = f"r.command_type IN ({CREATE},'MAINTENANCE_CONTRACT_TERMS')"
COVER_COMMANDS = f"r.command_type IN ({CREATE},'MAINTENANCE_CONTRACT_COVER')"
LINK_COMMANDS = (
    "((NEW.event='LINKED' AND r.command_type IN "
    "('MAINTENANCE_WORK_POST','MAINTENANCE_WORK_CONTRACT_LINK')) "
    "OR (NEW.event='UNLINKED' AND r.command_type='MAINTENANCE_WORK_CONTRACT_UNLINK'))"
)
# An ended contract is final (MCO-3); only what it cost may still become known.
NOT_ENDED = _refuse(
    "EXISTS (SELECT 1 FROM maintenance_contract_version p "
    "WHERE p.organization_id=NEW.organization_id AND p.contract_id=NEW.contract_id "
    "AND p.event='ENDED')",
    "an ended contract cannot change",
)
SAME_TERM = "p.contract_id=NEW.contract_id AND p.number=NEW.number"

TRIGGERS = {
    "cya_maintenance_contract_bi": _insert(
        "maintenance_contract", _receipt(f"r.command_type={CREATE}")
    ),
    "cya_maintenance_contract_version_bi": _insert(
        "maintenance_contract_version",
        _next_revision("maintenance_contract_version", "p.contract_id=NEW.contract_id")
        + NOT_ENDED
        + _receipt(VERSION_COMMANDS),
    ),
    "cya_maintenance_contract_reason_bi": _insert(
        "maintenance_contract_reason",
        _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_version v WHERE v.id=NEW.version_id "
            "AND v.organization_id=NEW.organization_id AND v.event='ENDED')",
            "only an ended contract has a reason",
        ),
    ),
    "cya_maintenance_contract_term_bi": _insert(
        "maintenance_contract_term",
        _next_revision("maintenance_contract_term", SAME_TERM)
        + NOT_ENDED
        + _refuse(
            "NEW.revision=1 AND NEW.number <> (SELECT COALESCE(MAX(p.number),0)+1 "
            "FROM maintenance_contract_term p WHERE p.contract_id=NEW.contract_id)",
            "a renewal is the next term",
        )
        + _refuse(
            "EXISTS (SELECT 1 FROM maintenance_contract_term p "
            f"WHERE p.organization_id=NEW.organization_id AND {SAME_TERM} AND p.removed)",
            "a removed term cannot change",
        )
        + _receipt(TERM_COMMANDS),
    ),
    "cya_maintenance_contract_cost_bi": _insert(
        "maintenance_contract_cost",
        _next_revision("maintenance_contract_cost", SAME_TERM)
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_term p "
            f"WHERE p.organization_id=NEW.organization_id AND {SAME_TERM})",
            "a contract cost names a term",
        )
        + _receipt(TERM_COMMANDS),
    ),
    "cya_maintenance_contract_coverage_bi": _insert(
        "maintenance_contract_coverage",
        _next_revision(
            "maintenance_contract_coverage",
            "p.contract_id=NEW.contract_id AND p.subject_kind=NEW.subject_kind",
        )
        + NOT_ENDED
        + _receipt(COVER_COMMANDS),
    ),
    "cya_maintenance_contract_subject_bi": _insert(
        "maintenance_contract_subject",
        _next_revision(
            "maintenance_contract_subject",
            "p.contract_id=NEW.contract_id AND p.vehicle_id <=> NEW.vehicle_id "
            "AND p.asset_id <=> NEW.asset_id",
        )
        + NOT_ENDED
        # ADDED and REMOVED alternate, starting with ADDED.
        + _refuse(
            "(NEW.event='ADDED') <> (NEW.revision % 2 = 1)",
            "a covered subject cannot change that way",
        )
        + _receipt(COVER_COMMANDS),
    ),
    "cya_maintenance_contract_link_bi": _insert(
        "maintenance_contract_link",
        _next_revision(
            "maintenance_contract_link",
            "p.work_id=NEW.work_id AND p.contract_id=NEW.contract_id",
        )
        + _refuse(
            "(NEW.event='LINKED') <> (NEW.revision % 2 = 1)",
            "a contract link cannot change that way",
        )
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_contract_subject s "
            "JOIN maintenance_work w ON w.id=NEW.work_id AND w.organization_id=s.organization_id "
            "WHERE s.organization_id=NEW.organization_id AND s.contract_id=NEW.contract_id "
            "AND s.vehicle_id <=> w.vehicle_id AND s.asset_id <=> w.asset_id)",
            "work links to a contract of its own subject",
        )
        + _receipt(LINK_COMMANDS),
    ),
    **{
        f"cya_{table}_{suffix}": f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} "
        f"ON `{table}` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for table in TABLES
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    },
}


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    if apps.get_model("cya_maintenance", "MaintenanceContract").objects.using(alias).exists():
        raise RuntimeError("cannot reverse maintenance contracts while there are any")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0014_contracts")]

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
