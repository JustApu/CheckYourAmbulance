"""The key from a maintenance rule to its vehicle (SPEC 19.0.0 MRL-1, issue #807)."""

from django.db import migrations, router

TABLE = "maintenance_rule"
KEY = "maint_rule_vehicle_org_fk"


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{TABLE}`)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                f"cannot reverse cya_module_links while {TABLE} holds rows (issue #807)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_maintenance", "0004_maintenance_rule_rules"),
        ("cya_module_links", "0001_database_rules"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{KEY}` "
                "FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` "
                "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
            ],
            reverse_sql=[f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `{KEY}`"],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
