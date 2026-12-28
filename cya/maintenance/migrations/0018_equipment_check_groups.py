"""Allow the groups for equipment checks in grants (SPEC 22.0.0 MAZ-1, issue #832).

Two CHECKs are replaced with wider ones. No row is written or changed: the groups are given when
equipment checks open (issue #845).
"""

from django.db import migrations, models

CHECK_GROUPS = ("check_equipment", "manage_checks")


def refuse_reverse_with_check_groups(apps, schema_editor):
    grants = apps.get_model("cya_maintenance", "MaintenanceGrant").objects
    if grants.using(schema_editor.connection.alias).filter(group__in=CHECK_GROUPS).exists():
        raise RuntimeError("cannot reverse the equipment check groups while grants name them")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0013_equipment_alerts")]

    operations = [
        migrations.RemoveConstraint(model_name="maintenancegrant", name="maint_grant_group"),
        migrations.AddConstraint(
            model_name="maintenancegrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "group__in",
                        (
                            "view",
                            "record_work",
                            "manage_rules",
                            "costs",
                            "contracts",
                            "manage_equipment",
                            "check_equipment",
                            "manage_checks",
                        ),
                    )
                ),
                name="maint_grant_group",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="maintenancegrant", name="maint_grant_equipment_only"
        ),
        migrations.AddConstraint(
            model_name="maintenancegrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("group__in", ("manage_equipment", "check_equipment", "manage_checks")),
                        _negated=True,
                    ),
                    ("module", "equipment_maintenance"),
                    _connector="OR",
                ),
                name="maint_grant_equipment_only",
            ),
        ),
        # Run first on reversal, before a narrower CHECK is restored.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_check_groups),
    ]
