"""A withdrawal's link to the problem it restocks (SPEC 10.16 INT-3, INT-4, AC-55; issue #610).

``inventory_withdrawal.deficiency_id`` names the problem (deficiency) a linked withdrawal was
started from. It is set only when the withdrawal is created, never changed, and a linked
withdrawal goes to an ambulance chosen from the vehicles (this CHECK) that is the problem's
vehicle (0038). Nothing about the problem changes (INT-4). ``withdrawal_deficiency_link_rules``
(0038) adds the database rules and, last, the refuse-reverse guard.

Renumbering note (#610): a placeholder number after 0036_item_catalog_map_rules. Issues #680 to
#688 take the next numbers, so this migration and 0038 are renumbered at the final rebase, and
their dependencies follow the latest migration then on main.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0010_vehicle_officer"),
        ("cya_inventory", "0036_item_catalog_map_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="inventorywithdrawal",
            name="deficiency",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_deficiencies.deficiency",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventorywithdrawal",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("deficiency__isnull", True),
                    models.Q(("destination", "AMBULANCE"), ("vehicle__isnull", False)),
                    _connector="OR",
                ),
                name="inv_withdrawal_link_vehicle",
            ),
        ),
        # Reverse guard runs first on unapply, so it goes last in 0038.
    ]
