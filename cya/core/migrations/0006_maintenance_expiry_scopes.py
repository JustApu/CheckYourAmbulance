"""The maintenance modules' expiration warning scopes (SPEC 19.0.0 MAL-1, EXW-4; issue #813).

Widens the scope CHECK to VEHICLE_MAINTENANCE and EQUIPMENT_MAINTENANCE. Reversing refuses while
any such revision exists, because the narrower CHECK could not be recreated over those rows.
"""

from django.db import migrations, models

ADDED = ("VEHICLE_MAINTENANCE", "EQUIPMENT_MAINTENANCE")


def refuse_reverse_with_maintenance_scope(apps, schema_editor):
    """Refuse to reverse while such a revision exists; it runs first on reverse."""
    setting = apps.get_model("cya_core", "ExpiryWarningSetting")
    if setting.objects.using(schema_editor.connection.alias).filter(scope__in=ADDED).exists():
        raise RuntimeError(
            "cannot reverse cya_core 0006 while maintenance expiration warning revisions exist "
            "(issue #813)"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_core", "0005_inventory_expiry_scope")]

    operations = [
        migrations.RemoveConstraint(
            model_name="expirywarningsetting",
            name="expiry_warn_scope",
        ),
        migrations.AddConstraint(
            model_name="expirywarningsetting",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("scope__in", ("DEFAULT", "VEHICLE_CHECKS", "INVENTORY", *ADDED))
                ),
                name="expiry_warn_scope",
            ),
        ),
        # Last, so that on reverse it runs first, before the CHECK is touched.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_maintenance_scope),
    ]
