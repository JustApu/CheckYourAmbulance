"""Each receipt line's cost author and cost lineage (SPEC 10.8 MOV-1, 10.7 CST-3, AC-49 item 7;
issue #667, cost option B).

``cost_author`` is the user who entered or last changed the line's known cost, with financial
manage at the line's location then; ``cost_stale`` turns on when a cost-affecting field changes
after that, and only giving the cost again clears it. Lines saved before this migration have no
cost author: their known costs are posted only by a user with financial manage, as before.
``receipt_cost_author_rules`` (0027) adds the database rules.
"""

import django.db.models.deletion
from django.db import migrations, models


def refuse_reverse_with_cost_authorship(apps, schema_editor):
    """Refuse to drop the columns while any line records a cost author or a stale cost."""
    alias = schema_editor.connection.alias
    line = apps.get_model("cya_inventory", "InventoryReceiptLine")
    rows = line._default_manager.using(alias)
    if rows.filter(cost_author__isnull=False).exists() or rows.filter(cost_stale=True).exists():
        raise RuntimeError(
            "cannot reverse receipt cost authorship while inventory_receipt_line records it; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_inventory", "0025_receipt_type_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="inventoryreceiptline",
            name="cost_author",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="inventoryreceiptline",
            name="cost_stale",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="inventoryreceiptline",
            constraint=models.CheckConstraint(
                condition=models.Q(unit_cost__isnull=False)
                | models.Q(cost_author__isnull=True, cost_stale=False),
                name="inv_receipt_line_cost_author",
            ),
        ),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_cost_authorship),
    ]
