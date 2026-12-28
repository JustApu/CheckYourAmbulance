"""Keys and guards from problems on an asset to other modules (SPEC MWK-7, EQC-11, issue #836)."""

import importlib

from django.db import migrations, router

from cya.core.role_widening import replace_trigger

WORK = importlib.import_module("cya.module_links.migrations.0003_maintenance_work")
LINKS = importlib.import_module("cya.module_links.migrations.0001_database_rules")
ASSET_KEY = ("deficiency", "deficiency_asset_org_fk")
ITEM_KEYS = (
    ("deficiency", "deficiency_asset_item_fk"),
    ("deficiency_affected_item", "defaffect_asset_item_fk"),
    ("verification_scope_row", "verscope_asset_item_fk"),
    ("deficiency_scope_expansion", "defexpansion_asset_item_fk"),
    ("check_suspension", "checksusp_asset_item_fk"),
)
KEYS = (ASSET_KEY, *ITEM_KEYS)


def _once(name, text, old, new):
    if text.count(old) != 1:
        raise RuntimeError(f"{name}: expected one {old!r}")
    return text.replace(old, new)


_WORK_NAME = "cya_maint_work_p_vehicle_bi"
_WITHDRAWALS = ("cya_inv_withdrawal_bi", "cya_inv_withdrawal_bu")
_ITS_VEHICLE = "AND d.vehicle_id <=> NEW.vehicle_id)"
CHANGED = {
    # A vehicle's work links to that vehicle's problems. An asset's work links to that asset's
    # problems and to problems on vehicles (MWK-7).
    _WORK_NAME: (
        WORK.TRIGGERS[_WORK_NAME],
        _once(
            _WORK_NAME,
            WORK.TRIGGERS[_WORK_NAME],
            "AND e.vehicle_id=w.vehicle_id)",
            "AND (e.vehicle_id=w.vehicle_id OR (w.asset_id IS NOT NULL "
            "AND (e.asset_id=w.asset_id OR e.vehicle_id IS NOT NULL))))",
        ).replace("problems of its own vehicle", "problems of its own subject"),
    ),
    # Supplies go to a vehicle's problem only: without this, two empty vehicles are equal.
    **{
        name: (
            LINKS.FULL[name],
            _once(
                name,
                LINKS.FULL[name],
                _ITS_VEHICLE,
                "AND d.asset_id IS NULL " + _ITS_VEHICLE,
            ),
        )
        for name in _WITHDRAWALS
    },
}


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `deficiency` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_module_links while a problem is about an asset (issue #836)"
            )


def _key(table, name):
    if (table, name) == ASSET_KEY:
        columns, target, parents = "`asset_id`", "property_asset", "`id`"
    else:
        columns = "`asset_item_version_id`,`asset_item_id`,`asset_id`"
        target, parents = "equipment_checklist_version_item", "`version_id`,`item_id`,`asset_id`"
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY (`organization_id`,{columns}) "
        f"REFERENCES `{target}` (`organization_id`,{parents}) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0005_asset_problem_rules"),
        ("cya_equipment_maintenance", "0002_database_rules"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0009_equipment_checklists"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[_key(table, name) for table, name in KEYS],
            # MariaDB keeps the key's index; without the column it would hold the name.
            reverse_sql=[
                statement
                for table, name in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        *(replace_trigger(name, old, new) for name, (old, new) in CHANGED.items()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
