"""Permit the TEN-15 audit snapshot to identify Inventory-only custom-role targets (#579)."""

from django.db import migrations


OLD_CHECK = (
    "json_type(`target_roles`) = 'ARRAY' and "
    "(`scope_kind` = 'VIEW_AS' and json_length(`target_roles`) between 1 and 5 or "
    "`scope_kind` <> 'VIEW_AS' and json_length(`target_roles`) = 0)"
)
NEW_CHECK = (
    "json_type(`target_roles`) = 'ARRAY' and "
    "(`scope_kind` = 'VIEW_AS' and json_length(`target_roles`) between 1 and 6 or "
    "`scope_kind` <> 'VIEW_AS' and json_length(`target_roles`) = 0)"
)


def refuse_reverse_with_custom_role_targets(apps, schema_editor):
    alias = schema_editor.connection.alias
    model = apps.get_model("cya_routing", "TroubleshootAccess")
    if model.objects.using(alias).filter(target_roles__contains=["CUSTOM_ROLE"]).exists():
        raise RuntimeError(
            "cannot reverse TEN-15 custom-role target snapshots; restore a backup or rebuild the database"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0006_contact_ticket_app_source")]

    operations = [
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `routing_troubleshoot_access` DROP CONSTRAINT `cya_routing_troubleshoot_access_target_roles`",
                f"ALTER TABLE `routing_troubleshoot_access` ADD CONSTRAINT `cya_routing_troubleshoot_access_target_roles` CHECK ({NEW_CHECK})",
            ],
            reverse_sql=[
                "ALTER TABLE `routing_troubleshoot_access` DROP CONSTRAINT `cya_routing_troubleshoot_access_target_roles`",
                f"ALTER TABLE `routing_troubleshoot_access` ADD CONSTRAINT `cya_routing_troubleshoot_access_target_roles` CHECK ({OLD_CHECK})",
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_custom_role_targets),
    ]
