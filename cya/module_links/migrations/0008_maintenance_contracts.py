"""Keys from maintenance contracts to vendors, vehicles and assets (SPEC 19.0.0 MCO-1, #813)."""

from django.db import migrations, router

KEYS = (
    ("maintenance_contract_version", "maint_con_v_vendor_org_fk", "vendor_id", "supplier"),
    ("maintenance_contract_subject", "maint_con_s_vehicle_org_fk", "vehicle_id", "vehicle"),
    ("maintenance_contract_subject", "maint_con_s_asset_org_fk", "asset_id", "property_asset"),
)


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `maintenance_contract`)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_module_links while there are maintenance contracts (issue #813)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0016_service_vendors"),
        ("cya_maintenance", "0015_contract_rules"),
        ("cya_module_links", "0007_maintenance_assets"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name, column, target in KEYS
            ],
            # MariaDB keeps the key's index; without the column it would hold the name.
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
