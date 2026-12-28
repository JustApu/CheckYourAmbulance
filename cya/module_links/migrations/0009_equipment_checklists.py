"""Keys from Equipment checklists to the shared asset list (issue #833)."""

from django.db import migrations, router

ASSET_KEYS = (
    ("equipment_checklist", "eq_chk_asset_fk"),
    ("equipment_checklist_open", "eq_chk_open_asset_fk"),
    ("equipment_checklist_draft", "eq_chk_draft_asset_fk"),
)
CHECKLIST_TABLES = (
    "equipment_checklist",
    "equipment_checklist_open",
    "equipment_checklist_end",
    "equipment_checklist_item",
    "equipment_checklist_draft",
    "equipment_checklist_version",
    "equipment_checklist_version_publication",
    "equipment_checklist_version_item",
)


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table in CHECKLIST_TABLES:
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}`)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    "cannot reverse cya_module_links while Equipment checklists contain rows "
                    "(issue #833)"
                )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_equipment_maintenance", "0002_database_rules"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0008_maintenance_contracts"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                "(`organization_id`,`asset_id`) REFERENCES `property_asset` "
                "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name in ASSET_KEYS
            ],
            reverse_sql=[
                statement
                for table, name in reversed(ASSET_KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        # Reverse guard runs before removing the foreign keys.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
