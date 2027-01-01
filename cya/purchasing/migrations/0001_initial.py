"""Purchasing lists and allocations (SPEC 20.0.0 PAL-1 to PAL-4, issue #622)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
    ]

    operations = [
        migrations.CreateModel(
            name="PurchaseAllocation",
            fields=[
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("basis", models.CharField(max_length=7)),
                ("total", models.DecimalField(decimal_places=2, max_digits=14)),
                ("part_count", models.PositiveSmallIntegerField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "purchase_allocation",
            },
        ),
        migrations.CreateModel(
            name="PurchasingListValue",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("kind", models.CharField(max_length=11)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "purchasing_list_value",
            },
        ),
        migrations.CreateModel(
            name="PurchaseAllocationPart",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("ordinal", models.PositiveSmallIntegerField()),
                ("share", models.DecimalField(decimal_places=2, max_digits=14)),
                ("category_name", models.CharField(default="", max_length=612)),
                ("cost_center_name", models.CharField(default="", max_length=612)),
                ("project_name", models.CharField(default="", max_length=612)),
                ("location_name", models.CharField(default="", max_length=612)),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("vehicle_name", models.CharField(default="", max_length=612)),
                (
                    "asset_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("asset_name", models.CharField(default="", max_length=612)),
                (
                    "storage_location_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("storage_location_name", models.CharField(default="", max_length=612)),
                (
                    "allocation",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="parts",
                        to="cya_purchasing.purchaseallocation",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "category",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
                (
                    "cost_center",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
            ],
            options={
                "db_table": "purchase_allocation_part",
            },
        ),
        migrations.CreateModel(
            name="PurchasingListValueVersion",
            fields=[
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("event", models.CharField(max_length=8)),
                ("name", models.CharField(max_length=120)),
                ("address", models.CharField(default="", max_length=500)),
                (
                    "storage_location_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("active", models.BooleanField()),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "parent",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
                (
                    "value",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="versions",
                        to="cya_purchasing.purchasinglistvalue",
                    ),
                ),
            ],
            options={
                "db_table": "purchasing_list_value_version",
            },
        ),
        migrations.AddConstraint(
            model_name="purchaseallocation",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="purch_alloc_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("basis", "PERCENT"), ("total", 100)),
                    models.Q(("basis", "AMOUNT"), ("total__gt", 0)),
                    _connector="OR",
                ),
                name="purch_alloc_basis",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocation",
            constraint=models.CheckConstraint(
                condition=models.Q(("part_count__gte", 1), ("part_count__lte", 50)),
                name="purch_alloc_parts",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalue",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="purch_val_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalue",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("kind__in", ("CATEGORY", "COST_CENTER", "PROJECT", "LOCATION"))
                ),
                name="purch_val_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="purch_part_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.UniqueConstraint(
                fields=("organization", "allocation", "ordinal"),
                name="purch_part_ordinal",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(("ordinal__gte", 1), ("ordinal__lte", 50), ("share__gt", 0)),
                name="purch_part_share",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("category_id__isnull", True), ("category_name", "")),
                    models.Q(("category_id__isnull", False), ("category_name__regex", "\\S")),
                    _connector="OR",
                ),
                name="purch_part_category",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("cost_center_id__isnull", True), ("cost_center_name", "")),
                    models.Q(
                        ("cost_center_id__isnull", False),
                        ("cost_center_name__regex", "\\S"),
                    ),
                    _connector="OR",
                ),
                name="purch_part_cost_center",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("project_id__isnull", True), ("project_name", "")),
                    models.Q(("project_id__isnull", False), ("project_name__regex", "\\S")),
                    _connector="OR",
                ),
                name="purch_part_project",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("location_id__isnull", True), ("location_name", "")),
                    models.Q(("location_id__isnull", False), ("location_name__regex", "\\S")),
                    _connector="OR",
                ),
                name="purch_part_location",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("vehicle_id__isnull", True),
                    ("vehicle_name__regex", "\\S"),
                    _connector="OR",
                ),
                name="purch_part_vehicle",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("asset_id__isnull", True),
                    ("asset_name__regex", "\\S"),
                    _connector="OR",
                ),
                name="purch_part_asset",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseallocationpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("storage_location_id__isnull", True),
                    ("storage_location_name__regex", "\\S"),
                    _connector="OR",
                ),
                name="purch_part_storage_location",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalueversion",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="purch_val_v_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalueversion",
            constraint=models.UniqueConstraint(
                fields=("organization", "value", "revision"),
                name="purch_val_v_revision",
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalueversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="purch_val_v_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="purchasinglistvalueversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("active", True), ("event", "CREATED"), ("revision", 1)),
                    models.Q(
                        ("active", True),
                        ("event__in", ("CHANGED", "RESTORED")),
                        ("revision__gt", 1),
                    ),
                    models.Q(("active", False), ("event", "RETIRED"), ("revision__gt", 1)),
                    _connector="OR",
                ),
                name="purch_val_v_event",
            ),
        ),
    ]
