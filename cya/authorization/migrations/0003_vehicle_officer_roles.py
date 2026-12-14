"""The Vehicle Officer role (SPEC 15.6.0, issue #535): role_grant may record it.

The model CHECK role_known is rebuilt by Django; the database-rules CHECKs (actor roles and role
codes) are rewritten from 0002 (cya.core.role_widening). Reversing is refused while any grant
names a Vehicle Officer; the guard is the last operation, so on reverse it runs first.
"""

import importlib

from django.db import migrations, models

from cya.core.role_widening import widen_checks

_RULES = importlib.import_module("cya.authorization.migrations.0002_database_rules")


def refuse_reverse_with_vehicle_officers(apps, schema_editor):
    RoleGrant = apps.get_model("cya_authorization", "RoleGrant")
    if (
        RoleGrant.objects.using(schema_editor.connection.alias)
        .filter(role="VEHICLE_OFFICER")
        .exists()
    ):
        raise RuntimeError("cannot remove the Vehicle Officer role while a grant names it")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_authorization", "0002_database_rules"),
        ("cya_core", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="rolegrant",
            name="role_known",
        ),
        migrations.AddConstraint(
            model_name="rolegrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "role__in",
                        [
                            "CREW",
                            "EMT",
                            "SUPERVISOR",
                            "SUPPLY_OFFICER",
                            "VEHICLE_OFFICER",
                            "ADMINISTRATOR",
                        ],
                    )
                ),
                name="role_known",
            ),
        ),
        widen_checks(_RULES.CHECKS),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_vehicle_officers),
    ]
