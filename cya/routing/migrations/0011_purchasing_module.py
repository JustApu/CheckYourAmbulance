"""Purchasing as an agency module (SPEC 20.0.0 TEN-7, issue #622).

Only the accepted module names change; no row is read or written. Reversing is refused while a
subscription or a provisioning request names the module (the guard is last, so it runs first).
"""

from django.db import migrations, models

MODULE = "purchasing"
PATTERN = (
    r"^(equipment_maintenance|inventory|purchasing|vehicle_checks|vehicle_maintenance)"
    r"(,(equipment_maintenance|inventory|purchasing|vehicle_checks|vehicle_maintenance)){0,4}$"
)


def refuse_reverse_with_purchasing(apps, schema_editor):
    alias = schema_editor.connection.alias
    changes = apps.get_model("cya_routing", "AgencyModuleChange").objects.using(alias)
    requests = apps.get_model("cya_routing", "ProvisioningRequest").objects.using(alias)
    if changes.filter(module=MODULE).exists() or requests.filter(modules__contains=MODULE).exists():
        raise RuntimeError("an agency or a setup request uses the Purchasing module")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0010_maintenance_file_purge_owner")]

    operations = [
        migrations.RemoveConstraint(
            model_name="agencymodulechange", name="routing_module_change_module"
        ),
        migrations.AlterField(
            model_name="agencymodulechange",
            name="module",
            field=models.CharField(
                choices=[
                    ("vehicle_checks", "Ambulance checks"),
                    ("inventory", "Inventory"),
                    ("vehicle_maintenance", "Vehicle maintenance"),
                    ("equipment_maintenance", "Equipment maintenance"),
                    ("purchasing", "Purchasing"),
                ],
                max_length=32,
            ),
        ),
        migrations.AddConstraint(
            model_name="agencymodulechange",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    module__in=[
                        "vehicle_checks",
                        "inventory",
                        "vehicle_maintenance",
                        "equipment_maintenance",
                        "purchasing",
                    ]
                ),
                name="routing_module_change_module",
            ),
        ),
        migrations.RemoveConstraint(model_name="provisioningrequest", name="routing_prov_modules"),
        migrations.AddConstraint(
            model_name="provisioningrequest",
            constraint=models.CheckConstraint(
                condition=models.Q(modules__regex=PATTERN), name="routing_prov_modules"
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_purchasing),
    ]
