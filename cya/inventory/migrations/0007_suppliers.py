"""Shared supplier directory, an item's suppliers and their history (SPEC 10.6 CAT-8, issue #582)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0004_expiry_warning_setting"),
        ("cya_inventory", "0006_catalog_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="CatalogSupplierItem",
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
                ("variant_key", models.CharField(blank=True, default="", max_length=36)),
                ("supplier_item_code", models.CharField(blank=True, default="", max_length=100)),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "catalog_supplier_item",
            },
        ),
        migrations.CreateModel(
            name="Supplier",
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
                ("name", models.CharField(max_length=200)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=600)),
                ("supplier_type", models.CharField(blank=True, default="", max_length=100)),
                ("contact_person", models.CharField(blank=True, default="", max_length=200)),
                ("email", models.CharField(blank=True, default="", max_length=254)),
                ("phone", models.CharField(blank=True, default="", max_length=40)),
                ("address", models.TextField(blank=True, default="")),
                ("website", models.CharField(blank=True, default="", max_length=300)),
                ("account_number", models.CharField(blank=True, default="", max_length=100)),
                ("notes", models.TextField(blank=True, default="")),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "supplier",
            },
        ),
        migrations.CreateModel(
            name="SupplierEvent",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=12)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "supplier_event",
            },
        ),
        migrations.RemoveConstraint(
            model_name="catalogevent",
            name="catalog_evt_type",
        ),
        migrations.AddField(
            model_name="catalogsupplieritem",
            name="item",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="supplier_items",
                to="cya_inventory.catalogitem",
            ),
        ),
        migrations.AddField(
            model_name="catalogsupplieritem",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="catalogsupplieritem",
            name="variant",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="supplier_items",
                to="cya_inventory.catalogvariant",
            ),
        ),
        migrations.AddField(
            model_name="catalogevent",
            name="supplier_item",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="events",
                to="cya_inventory.catalogsupplieritem",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "event_type__in",
                        (
                            "ITEM_CREATED",
                            "ITEM_UPDATED",
                            "ITEM_DEACTIVATED",
                            "ITEM_REACTIVATED",
                            "VARIANT_CREATED",
                            "VARIANT_UPDATED",
                            "VARIANT_DEACTIVATED",
                            "VARIANT_REACTIVATED",
                            "BARCODE_ADDED",
                            "BARCODE_RETIRED",
                            "SOURCE_ADDED",
                            "SOURCE_UPDATED",
                            "SOURCE_DEACTIVATED",
                            "SOURCE_REACTIVATED",
                        ),
                    )
                ),
                name="catalog_evt_type",
            ),
        ),
        migrations.AddField(
            model_name="supplier",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="catalogsupplieritem",
            name="supplier",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="catalog_items",
                to="cya_inventory.supplier",
            ),
        ),
        migrations.AddField(
            model_name="supplierevent",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="supplierevent",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="supplierevent",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="supplierevent",
            name="supplier",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="events",
                to="cya_inventory.supplier",
            ),
        ),
        migrations.AddConstraint(
            model_name="supplier",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="supplier_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplier",
            constraint=models.UniqueConstraint(
                fields=("organization", "name_key"), name="supplier_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplier",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="supplier_name_text"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplier",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="supplier_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogsupplieritem",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="catalog_source_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogsupplieritem",
            constraint=models.UniqueConstraint(
                fields=("supplier", "item", "variant_key"), name="catalog_source_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogsupplieritem",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="catalog_source_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="supplier_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierevent",
            constraint=models.UniqueConstraint(
                fields=("supplier", "sequence"), name="supplier_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="supplier_evt_seq_min"
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                ),
                name="supplier_evt_type",
            ),
        ),
    ]
