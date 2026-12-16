"""The Inventory expiration warning scope (SPEC 18.0.0 EXW-1, EXW-4; issue #601).

Widens the scope CHECK to INVENTORY. Reversing refuses while any INVENTORY revision exists,
because the narrower CHECK could not be recreated over those rows.
"""

from django.db import migrations, models


def refuse_reverse_with_inventory_scope(apps, schema_editor):
    """Refuse to reverse while an INVENTORY revision exists; it runs first on reverse."""
    setting = apps.get_model("cya_core", "ExpiryWarningSetting")
    if setting.objects.using(schema_editor.connection.alias).filter(scope="INVENTORY").exists():
        raise RuntimeError(
            "cannot reverse cya_core 0005 while Inventory expiration warning revisions exist "
            "(issue #601)"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0004_expiry_warning_setting"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="expirywarningsetting",
            name="expiry_warn_scope",
        ),
        migrations.AddConstraint(
            model_name="expirywarningsetting",
            constraint=models.CheckConstraint(
                condition=models.Q(("scope__in", ("DEFAULT", "VEHICLE_CHECKS", "INVENTORY"))),
                name="expiry_warn_scope",
            ),
        ),
        # Last, so that on reverse it runs first, before the CHECK is touched.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_inventory_scope),
    ]
