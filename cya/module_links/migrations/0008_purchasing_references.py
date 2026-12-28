"""Keys from Purchasing to vehicles, assets and storage locations (SPEC 20.0.0 PAL-1, PAL-4, #622)."""

from django.db import migrations, router

KEYS = (
    (
        "purchasing_list_value_version",
        "purch_val_v_storage_org_fk",
        "storage_location_id",
        "storage_location",
    ),
    ("purchase_allocation_part", "purch_part_vehicle_org_fk", "vehicle_id", "vehicle"),
    ("purchase_allocation_part", "purch_part_asset_org_fk", "asset_id", "property_asset"),
    (
        "purchase_allocation_part",
        "purch_part_storage_org_fk",
        "storage_location_id",
        "storage_location",
    ),
)


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table, _name, column, _target in KEYS:
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `{column}` IS NOT NULL)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {table} names other modules' records "
                    "(issue #622)"
                )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0007_maintenance_assets"),
        ("cya_purchasing", "0002_database_rules"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name, column, target in KEYS
            ],
            # MariaDB keeps the key's index, which would hold the name if this is applied again.
            reverse_sql=[
                statement
                for table, name, _column, _target in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
