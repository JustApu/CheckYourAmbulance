"""Tenant-, checklist-, asset- and item-pinned keys for Equipment checklists (issue #833)."""

from django.db import migrations

KEYS = (
    ("equipment_checklist", "eq_chk_asset_fk", ("organization_id", "asset_id"), "property_asset", ("organization_id", "id")),
    ("equipment_checklist_open", "eq_chk_open_asset_fk", ("organization_id", "asset_id"), "property_asset", ("organization_id", "id")),
    ("equipment_checklist_open", "eq_chk_open_parent_fk", ("organization_id", "checklist_id", "asset_id"), "equipment_checklist", ("organization_id", "id", "asset_id")),
    ("equipment_checklist_end", "eq_chk_end_parent_fk", ("organization_id", "checklist_id", "asset_id"), "equipment_checklist", ("organization_id", "id", "asset_id")),
    ("equipment_checklist_item", "eq_chk_item_parent_fk", ("organization_id", "checklist_id", "asset_id"), "equipment_checklist", ("organization_id", "id", "asset_id")),
    ("equipment_checklist_draft", "eq_chk_draft_asset_fk", ("organization_id", "asset_id"), "property_asset", ("organization_id", "id")),
    ("equipment_checklist_draft", "eq_chk_draft_parent_fk", ("organization_id", "checklist_id", "asset_id"), "equipment_checklist", ("organization_id", "id", "asset_id")),
    ("equipment_checklist_draft", "eq_chk_draft_source_fk", ("organization_id", "source_version_id", "checklist_id", "asset_id"), "equipment_checklist_version", ("organization_id", "id", "checklist_id", "asset_id")),
    ("equipment_checklist_version", "eq_chk_version_parent_fk", ("organization_id", "checklist_id", "asset_id"), "equipment_checklist", ("organization_id", "id", "asset_id")),
    ("equipment_checklist_version_publication", "eq_chk_pub_version_fk", ("organization_id", "version_id", "checklist_id", "asset_id"), "equipment_checklist_version", ("organization_id", "id", "checklist_id", "asset_id")),
    ("equipment_checklist_version_item", "eq_chk_vi_version_fk", ("organization_id", "version_id", "checklist_id", "asset_id"), "equipment_checklist_version", ("organization_id", "id", "checklist_id", "asset_id")),
    ("equipment_checklist_version_item", "eq_chk_vi_item_fk", ("organization_id", "item_id", "checklist_id", "asset_id"), "equipment_checklist_item", ("organization_id", "id", "checklist_id", "asset_id")),
)


def _add_key(table, name, columns, target, target_columns):
    source = ",".join(f"`{column}`" for column in columns)
    destination = ",".join(f"`{column}`" for column in target_columns)
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY ({source}) "
        f"REFERENCES `{target}` ({destination}) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_equipment_maintenance", "0001_initial"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0008_maintenance_contracts"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[_add_key(*key) for key in KEYS],
            reverse_sql=[
                statement
                for table, name, _columns, _target, _target_columns in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        )
    ]
