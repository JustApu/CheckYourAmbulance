"""The database rules for a problem about an asset (SPEC §11.12 EQC-11, issue #836).

Each trigger keeps its text for a vehicle's problem and gains a branch for an asset's. The text is
changed at named places only, and each place must be there exactly as often as stated, so a changed
earlier rule stops the migration instead of being installed half changed.

The rights on an asset's problem come from the groups of Equipment maintenance (MAZ-6), which the
command reads under lock. A receipt holds no proof of a group, so the role conditions below apply to
a vehicle's problem only; closing and reopening by an Administrator keep theirs for both.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.deficiencies.migrations.0002_database_rules_reset")
CHILDREN = (
    ("deficiency_affected_item", "defaffect_problem_asset_fk"),
    ("verification_scope_row", "verscope_problem_asset_fk"),
    ("deficiency_scope_expansion", "defexpansion_problem_asset_fk"),
    ("check_suspension", "checksusp_problem_asset_fk"),
)
# Each child's older key to its problem. MariaDB made an index for it, and removes that index when
# the longer one of the new key can serve both. The undo makes the older key again, with its index.
OLDER_KEYS = {
    "deficiency_affected_item": "cya_def_fk_13",
    "verification_scope_row": "cya_verscope_fk_03",
    "deficiency_scope_expansion": "cya_defexp_fk_03",
    "check_suspension": "cya_checksusp_fk_03",
}
BEGIN = "FOR EACH ROW BEGIN\n"
ABOUT_ASSET = (
    "DECLARE about_asset BOOLEAN DEFAULT EXISTS (SELECT 1 FROM deficiency ad"
    " WHERE ad.id=NEW.deficiency_id AND ad.organization_id=NEW.organization_id"
    " AND ad.asset_id IS NOT NULL);\n"
)
_SUPERVISOR = "JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPERVISOR\"')"
_ADMINISTRATOR = "JSON_CONTAINS(NEW.actor_roles_at_time,'\"ADMINISTRATOR\"')"
_CREW = "JSON_CONTAINS(NEW.actor_roles_at_time,'\"CREW\"')"
_ASSIGNEE = "IF NEW.assignee_id IS NOT NULL AND NEW.event_type IN ('REPORTED','ASSIGNED') AND NOT EXISTS (\n"


def _refuse(condition, message):
    return f"IF {condition}\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"


def _changed(name, *places):
    text = RULES.TRIGGERS[name]
    for old, new, times in places:
        if text.count(old) != times:
            raise RuntimeError(f"{name}: expected {times} of {old!r}")
        text = text.replace(old, new)
    return text


def _vehicle_only(condition):
    """The place where a role condition starts; an asset's problem skips it."""
    return (condition, condition.replace("IF ", "IF NOT about_asset AND ", 1), 1)


def _same_item(row, *, version):
    """The item of `row`; with `version`, as the same checklist version held it.

    An item keeps its identity when its checklist is edited (EQC-5). A row carried over from the
    revision before names the same version. A correction names the version in force, which can be
    newer than the one the problem, its affected items or an added item were written with.
    """
    new = f"{row}.item_id<=>NEW.item_id AND {row}.asset_item_id<=>NEW.asset_item_id"
    if version:
        new += f" AND {row}.asset_item_version_id<=>NEW.asset_item_version_id"
    return f"{row}.item_id=NEW.item_id", new


# A vehicle's row of an asset's problem has no asset, so the key to the problem does not see it.
SAME_KIND = _refuse(
    "NEW.item_id IS NULL<>about_asset",
    "an item row is about the vehicle or the asset of its problem",
)
EVENT_RULES = _refuse(
    "about_asset AND NEW.event_type IN ('VERIFICATION_CLOSED','VERIFICATION_FAILED',"
    "'VERIFICATION_REOPENED','REPORTED_IN_ERROR','CORRECTION_NOTICE','REOPENED')",
    "a problem on an asset has no checks of a vehicle",
) + _refuse(
    "about_asset AND NEW.assignee_id IS NOT NULL AND NEW.event_type IN ('REPORTED','ASSIGNED')\n"
    " AND NOT EXISTS (SELECT 1 FROM `user` u WHERE u.id=NEW.assignee_id\n"
    "  AND u.organization_id=NEW.organization_id AND u.active)",
    "the assignee of a problem on an asset is not an active user",
)
HEADER_COLUMNS = ("asset_id", "asset_item_id", "asset_item_version_id")
_LAST_HEADER_COLUMN = "OR NOT (OLD.operation_ordinal <=> NEW.operation_ordinal)"

CHANGED = {
    "cya_deficiency_immutable_bu": _changed(
        "cya_deficiency_immutable_bu",
        (
            _LAST_HEADER_COLUMN,
            _LAST_HEADER_COLUMN
            + "".join(
                f" OR NOT (BINARY OLD.{column} <=> BINARY NEW.{column})"
                for column in HEADER_COLUMNS
            ),
            1,
        ),
    ),
    "cya_deficiency_event_bi": _changed(
        "cya_deficiency_event_bi",
        (BEGIN, BEGIN + ABOUT_ASSET + EVENT_RULES, 1),
        _vehicle_only(
            "IF NEW.event_type IN ('ASSIGNED','DEADLINE_SET','WORK_STARTED') "
            f"AND NOT ({_SUPERVISOR}"
        ),
        _vehicle_only(_ASSIGNEE),
        _vehicle_only(
            "IF NEW.event_type IN ('DEPENDENCY_ENTERED','DEPENDENCY_REVISED','DEPENDENCY_ENDED',"
            f"'PROGRESS_NOTE') AND NOT ({_CREW}"
        ),
        _vehicle_only(f"IF NEW.event_type='EXTENSION_REQUESTED' AND NOT ({_CREW}"),
        _vehicle_only(f"IF NEW.event_type='EXTENSION_DECIDED' AND NOT ({_SUPERVISOR}"),
        _vehicle_only(f"IF NEW.event_type='ESCALATION_ACKNOWLEDGED' AND NOT\n ({_SUPERVISOR}"),
        _vehicle_only(f"IF NEW.event_type='EMPTY_SCOPE_CLOSED' AND NOT (\n {_SUPERVISOR}"),
        # Expanding a scope, suspending checks and ending a suspension early.
        (
            f"OR NOT ({_SUPERVISOR} OR {_ADMINISTRATOR})",
            f"OR NOT (about_asset OR {_SUPERVISOR} OR {_ADMINISTRATOR})",
            3,
        ),
    ),
    "cya_deficiency_affected_item_bi": _changed(
        "cya_deficiency_affected_item_bi", (BEGIN, BEGIN + ABOUT_ASSET + SAME_KIND, 1)
    ),
    "cya_deficiency_scope_expansion_bi": _changed(
        "cya_deficiency_scope_expansion_bi", (BEGIN, BEGIN + ABOUT_ASSET + SAME_KIND, 1)
    ),
    "cya_verification_scope_row_bi": _changed(
        "cya_verification_scope_row_bi",
        (BEGIN, BEGIN + ABOUT_ASSET + SAME_KIND, 1),
        (*_same_item(" p", version=True), 1),
        (*_same_item("se", version=False), 1),
        (*_same_item("rp", version=True), 2),
        (
            "  (d.item_id IS NOT NULL AND d.kit_id IS NULL AND NEW.item_id=d.item_id) OR\n",
            "  (d.item_id IS NOT NULL AND d.kit_id IS NULL AND NEW.item_id=d.item_id) OR\n"
            "  (d.asset_id IS NOT NULL AND (NEW.asset_item_id=d.asset_item_id OR\n"
            "   (d.asset_item_id IS NULL AND EXISTS (SELECT 1 FROM deficiency_affected_item aa\n"
            "    WHERE aa.deficiency_id=d.id AND aa.asset_item_id=NEW.asset_item_id)))) OR\n",
            1,
        ),
    ),
    "cya_check_suspension_bi": _changed(
        "cya_check_suspension_bi",
        (
            "AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id)",
            "AND d.organization_id=NEW.organization_id AND (d.vehicle_id=NEW.vehicle_id\n"
            "  OR (NEW.vehicle_id IS NULL AND d.asset_id=NEW.asset_id)))",
            1,
        ),
        (
            "s.action='START' AND s.item_id=NEW.item_id\n",
            "s.action='START' AND s.item_id<=>NEW.item_id\n"
            "  AND s.asset_item_id<=>NEW.asset_item_id\n",
            1,
        ),
        (
            "s.deficiency_id=NEW.deficiency_id AND s.vehicle_id=NEW.vehicle_id\n"
            "  AND s.item_id=NEW.item_id AND",
            "s.deficiency_id=NEW.deficiency_id AND s.vehicle_id<=>NEW.vehicle_id\n"
            "  AND s.asset_id<=>NEW.asset_id AND s.asset_item_id<=>NEW.asset_item_id\n"
            "  AND s.asset_item_version_id<=>NEW.asset_item_version_id\n"
            "  AND s.item_id<=>NEW.item_id AND",
            1,
        ),
    ),
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while a problem is about an asset."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `deficiency` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_deficiencies while a problem is about an asset (issue #836)"
            )


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0004_asset_problems")]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                "(`organization_id`,`deficiency_id`,`asset_id`) REFERENCES `deficiency` "
                "(`organization_id`,`id`,`asset_id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name in CHILDREN
            ],
            # MariaDB keeps the key's index; without the column it would hold the name.
            reverse_sql=[
                statement
                for table, name in reversed(CHILDREN)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{OLDER_KEYS[table]}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                    f"ALTER TABLE `{table}` ADD CONSTRAINT `{OLDER_KEYS[table]}` FOREIGN KEY "
                    "(`organization_id`,`deficiency_id`) REFERENCES `deficiency` "
                    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
                )
            ],
        ),
        *(replace_trigger(name, RULES.TRIGGERS[name], text) for name, text in CHANGED.items()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
