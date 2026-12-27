"""Keys from maintenance work to the supplier directory (SPEC 19.0.0 MVN-1, issue #809)."""

from django.db import migrations, router

KEYS = (
    ("maintenance_work_version", "maint_work_v_vendor_org_fk"),
    ("maintenance_work_draft", "maint_work_d_vendor_org_fk"),
)


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table, _name in KEYS:
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `vendor_id` IS NOT NULL)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {table} names vendors (issue #809)"
                )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0016_service_vendors"),
        ("cya_maintenance", "0008_work_cost_rules"),
        ("cya_module_links", "0004_shared_asset_vehicle_places"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                "(`organization_id`,`vendor_id`) REFERENCES `supplier` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name in KEYS
            ],
            # MariaDB keeps the key's index. Without the column it would hold the name with other
            # columns, and applying this again would fail.
            reverse_sql=[
                statement
                for table, name in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
