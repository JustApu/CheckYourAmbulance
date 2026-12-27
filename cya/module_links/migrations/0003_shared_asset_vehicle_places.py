"""Validate the shared asset's vehicle place with a same-agency key (issue #811)."""

from importlib import import_module

from django.db import migrations, router

from cya.core.role_widening import replace_trigger

ASSET_TABLES = ("property_asset", "property_asset_event")
ASSET_TRIGGER_NAMES = (
    "cya_property_asset_bi",
    "cya_property_asset_bu",
    "cya_property_asset_evt_bi",
)
VEHICLE_GUARD = (
    "IF NEW.place_kind='VEHICLE' THEN SIGNAL SQLSTATE '45000' "
    "SET MESSAGE_TEXT = 'vehicle places require module link rules'; END IF;\n"
)
VEHICLE_VALIDATION = (
    "IF NEW.place_kind='VEHICLE' AND NOT EXISTS (SELECT 1 FROM vehicle v "
    "WHERE v.id=NEW.place_vehicle_id AND v.organization_id=NEW.organization_id) "
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle place is invalid'; END IF;\n"
)
VEHICLE_KEYS = (
    (
        "property_asset",
        "cya_asset_place_vehicle_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_asset_place_vehicle_org_fk` "
        "FOREIGN KEY (`organization_id`,`place_vehicle_id`) REFERENCES `vehicle` "
        "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_asset_evt_vehicle_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_asset_evt_vehicle_org_fk` "
        "FOREIGN KEY (`organization_id`,`place_vehicle_id`) REFERENCES `vehicle` "
        "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
)


def _asset_vehicle_triggers():
    inventory_migration = import_module(
        "cya.inventory.migrations.0015_shared_asset_identity_and_places"
    )
    triggers = inventory_migration._asset_triggers()
    widened = {}
    for name in ASSET_TRIGGER_NAMES:
        sql = triggers[name]
        if sql.count(VEHICLE_GUARD) != 1:
            raise RuntimeError(f"Unexpected vehicle guard in {name}")
        widened[name] = sql.replace(VEHICLE_GUARD, VEHICLE_VALIDATION)
    return widened


def refuse_reverse_with_vehicle_places(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table in ASSET_TABLES:
            cursor.execute(
                f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `place_vehicle_id` IS NOT NULL)"
            )
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    "cannot reverse shared asset vehicle places while an asset or event "
                    "names a vehicle"
                )


def _trigger_operations():
    inventory_migration = import_module(
        "cya.inventory.migrations.0015_shared_asset_identity_and_places"
    )
    prior = inventory_migration._asset_triggers()
    triggers = _asset_vehicle_triggers()
    return tuple(replace_trigger(name, prior[name], triggers[name]) for name in ASSET_TRIGGER_NAMES)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0015_shared_asset_identity_and_places"),
        ("cya_module_links", "0002_maintenance_rule_vehicle"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in VEHICLE_KEYS],
            reverse_sql=[
                statement
                for table, name, _sql in reversed(VEHICLE_KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"ALTER TABLE `{table}` DROP INDEX `{name}`",
                )
            ],
        ),
        *_trigger_operations(),
        # This guard runs before the trigger or key reversal and leaves both intact on refusal.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_vehicle_places),
    ]
