"""Vehicle and Equipment maintenance as agency modules (SPEC 19.0.0 TEN-7, issue #806).

Only the accepted module names and the column sizes change; no row is read or written.
Reversing is refused while a subscription or a provisioning request names one of the two modules
(the guard is last, so it runs first).
"""

from django.db import migrations, models

NEW_MODULES = ("vehicle_maintenance", "equipment_maintenance")
PATTERN = (
    r"^(equipment_maintenance|inventory|vehicle_checks|vehicle_maintenance)"
    r"(,(equipment_maintenance|inventory|vehicle_checks|vehicle_maintenance)){0,3}$"
)


def refuse_reverse_with_maintenance_modules(apps, schema_editor):
    alias = schema_editor.connection.alias
    changes = apps.get_model("cya_routing", "AgencyModuleChange").objects.using(alias)
    requests = apps.get_model("cya_routing", "ProvisioningRequest").objects.using(alias)
    if (
        changes.filter(module__in=NEW_MODULES).exists()
        or requests.filter(modules__contains="maintenance").exists()
    ):
        raise RuntimeError("an agency or a setup request uses a maintenance module")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0008_routing_purge_owner")]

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
                    ]
                ),
                name="routing_module_change_module",
            ),
        ),
        migrations.RemoveConstraint(model_name="provisioningrequest", name="routing_prov_modules"),
        migrations.AlterField(
            model_name="provisioningrequest",
            name="modules",
            field=models.CharField(max_length=128),
        ),
        migrations.AddConstraint(
            model_name="provisioningrequest",
            constraint=models.CheckConstraint(
                condition=models.Q(modules__regex=PATTERN), name="routing_prov_modules"
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_maintenance_modules),
    ]
