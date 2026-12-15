"""Shared catalog tables: items, variants, barcodes and their history (SPEC 10.6, issue #580)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0004_expiry_warning_setting"),
        ("cya_inventory", "0004_inventory_grants"),
    ]

    operations = [
        migrations.CreateModel(
            name="CatalogItem",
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
                ("internal_id", models.CharField(max_length=64)),
                ("name", models.CharField(max_length=200)),
                ("base_unit", models.CharField(max_length=40)),
                ("description", models.TextField(blank=True, default="")),
                ("category", models.CharField(blank=True, default="", max_length=100)),
                ("alternate_names", models.JSONField(default=list)),
                ("notes", models.TextField(blank=True, default="")),
                ("kind", models.CharField(max_length=10)),
                ("tracking_mode", models.CharField(max_length=12, null=True)),
                ("lot_policy", models.CharField(max_length=12, null=True)),
                ("expiry_policy", models.CharField(max_length=12, null=True)),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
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
                "db_table": "catalog_item",
            },
        ),
        migrations.CreateModel(
            name="CatalogBarcode",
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
                ("code", models.CharField(max_length=128)),
                ("active_code", models.CharField(max_length=128, null=True)),
                ("state", models.CharField(default="ACTIVE", max_length=8)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="barcodes",
                        to="cya_inventory.catalogitem",
                    ),
                ),
            ],
            options={
                "db_table": "catalog_barcode",
            },
        ),
        migrations.CreateModel(
            name="CatalogVariant",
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
                ("internal_id", models.CharField(max_length=64)),
                ("attributes", models.JSONField(default=dict)),
                ("lot_policy", models.CharField(max_length=12, null=True)),
                ("expiry_policy", models.CharField(max_length=12, null=True)),
                ("notes", models.TextField(blank=True, default="")),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="variants",
                        to="cya_inventory.catalogitem",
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
                "db_table": "catalog_variant",
            },
        ),
        migrations.CreateModel(
            name="CatalogEvent",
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
                ("event_type", models.CharField(max_length=20)),
                ("snapshot", models.JSONField()),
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
                    "barcode",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.catalogbarcode",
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
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
            ],
            options={
                "db_table": "catalog_event",
            },
        ),
        migrations.AddField(
            model_name="catalogbarcode",
            name="variant",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="barcodes",
                to="cya_inventory.catalogvariant",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="catalog_item_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.UniqueConstraint(
                fields=("organization", "internal_id"), name="catalog_item_internal_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ("INVENTORY", "NON_STOCK", "SERVICE"))),
                name="catalog_item_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("expiry_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                        ("kind", "INVENTORY"),
                        ("lot_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                        ("tracking_mode__in", ("CONSUMABLE", "RETURNABLE", "INDIVIDUAL")),
                    ),
                    models.Q(
                        models.Q(("kind", "INVENTORY"), _negated=True),
                        ("expiry_policy__isnull", True),
                        ("lot_policy__isnull", True),
                        ("tracking_mode__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="catalog_item_inventory_settings",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="catalog_item_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("internal_id__regex", "\\S")),
                name="catalog_item_internal_id_text",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("base_unit__regex", "\\S")), name="catalog_item_base_unit"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="catalog_item_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="catalog_variant_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.UniqueConstraint(
                fields=("organization", "internal_id"), name="catalog_variant_internal_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("lot_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                    ("lot_policy__isnull", True),
                    _connector="OR",
                ),
                name="catalog_variant_lot_policy",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expiry_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                    ("expiry_policy__isnull", True),
                    _connector="OR",
                ),
                name="catalog_variant_expiry_policy",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.CheckConstraint(
                condition=models.Q(("internal_id__regex", "\\S")),
                name="catalog_variant_internal_id_text",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogvariant",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="catalog_variant_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="catalog_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogevent",
            constraint=models.UniqueConstraint(
                fields=("item", "sequence"), name="catalog_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="catalog_evt_seq_min"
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
                        ),
                    )
                ),
                name="catalog_evt_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogbarcode",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="catalog_barcode_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogbarcode",
            constraint=models.UniqueConstraint(
                fields=("organization", "active_code"), name="catalog_barcode_active_code"
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogbarcode",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("active_code", models.F("code")), ("state", "ACTIVE")),
                    models.Q(("active_code__isnull", True), ("state", "RETIRED")),
                    _connector="OR",
                ),
                name="catalog_barcode_state",
            ),
        ),
        migrations.AddConstraint(
            model_name="catalogbarcode",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[!-~]+$")), name="catalog_barcode_code"
            ),
        ),
    ]
