"""Keys from maintenance rules, work and drafts to the asset list (SPEC 19.0.0 §11.7, #812)."""

from django.db import migrations, router

KEYS = (
    ("maintenance_rule", "maint_rule_asset_org_fk"),
    ("maintenance_work", "maint_work_asset_org_fk"),
    ("maintenance_work_draft", "maint_work_d_asset_org_fk"),
)


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table, _name in KEYS:
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `asset_id` IS NOT NULL)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {table} names assets (issue #812)"
                )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0016_service_vendors"),
        ("cya_maintenance", "0012_asset_subjects"),
        ("cya_module_links", "0006_maintenance_files"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                "(`organization_id`,`asset_id`) REFERENCES `property_asset` "
                "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name in KEYS
            ],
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
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
