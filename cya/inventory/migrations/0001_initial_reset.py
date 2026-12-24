"""Every inventory table, as the old chain of 70 migrations left them (issue #720)."""

import django.db.models.deletion
import django.db.models.expressions
import django.db.models.functions.comparison
import django.db.models.functions.math
import django.db.models.functions.text
import django.db.models.lookups
import django.utils.timezone
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_authorization", "0004_custom_roles"),
        ("cya_core", "0001_initial"),
        ("cya_stored_files", "0001_initial"),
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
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
                ("expiry_warning_days", models.JSONField(null=True)),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "catalog_item",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="catalog_item_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "internal_id"), name="catalog_item_internal_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("INVENTORY", "NON_STOCK", "SERVICE"))),
                        name="catalog_item_kind",
                    ),
                    models.CheckConstraint(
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
                                ("expiry_warning_days__isnull", True),
                                ("lot_policy__isnull", True),
                                ("tracking_mode__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="catalog_item_inventory_settings",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="catalog_item_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("internal_id__regex", "\\S")),
                        name="catalog_item_internal_id_text",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("base_unit__regex", "\\S")),
                        name="catalog_item_base_unit",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="catalog_item_revision"
                    ),
                ],
                "indexes": [],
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
                        related_name="variants",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                ("internal_id", models.CharField(max_length=64)),
                ("attributes", models.JSONField(default=dict)),
                ("lot_policy", models.CharField(max_length=12, null=True)),
                ("expiry_policy", models.CharField(max_length=12, null=True)),
                ("notes", models.TextField(blank=True, default="")),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "catalog_variant",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="catalog_variant_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "internal_id"), name="catalog_variant_internal_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("lot_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                            ("lot_policy__isnull", True),
                            _connector="OR",
                        ),
                        name="catalog_variant_lot_policy",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("expiry_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                            ("expiry_policy__isnull", True),
                            _connector="OR",
                        ),
                        name="catalog_variant_expiry_policy",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("internal_id__regex", "\\S")),
                        name="catalog_variant_internal_id_text",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="catalog_variant_revision"
                    ),
                ],
                "indexes": [],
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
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
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="supplier_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "name_key"), name="supplier_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="supplier_name_text"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="supplier_revision"
                    ),
                ],
                "indexes": [],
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "supplier",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.supplier",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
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
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="supplier_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("supplier", "sequence"), name="supplier_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="supplier_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                        ),
                        name="supplier_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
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
                        related_name="supplier_items",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="supplier_items",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("variant_key", models.CharField(blank=True, default="", max_length=36)),
                (
                    "supplier",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="catalog_items",
                        to="cya_inventory.supplier",
                    ),
                ),
                ("supplier_item_code", models.CharField(blank=True, default="", max_length=100)),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "catalog_supplier_item",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="catalog_source_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("supplier", "item", "variant_key"), name="catalog_source_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="catalog_source_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="UnitConversion",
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
                        related_name="unit_conversions",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="unit_conversions",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("variant_key", models.CharField(blank=True, default="", max_length=36)),
                ("unit", models.CharField(max_length=40)),
                ("unit_key", models.CharField(db_collation="utf8mb4_bin", max_length=120)),
                (
                    "active_unit_key",
                    models.CharField(db_collation="utf8mb4_bin", max_length=120, null=True),
                ),
                ("base_quantity", models.PositiveIntegerField()),
                ("base_unit", models.CharField(max_length=40)),
                ("state", models.CharField(default="ACTIVE", max_length=8)),
            ],
            options={
                "db_table": "unit_conversion",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="unit_conversion_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("item", "variant_key", "active_unit_key"),
                        name="unit_conversion_active",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("active_unit_key", models.F("unit_key")), ("state", "ACTIVE")
                            ),
                            models.Q(("active_unit_key__isnull", True), ("state", "RETIRED")),
                            _connector="OR",
                        ),
                        name="unit_conversion_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("base_quantity__gte", 1), ("base_quantity__lte", 1000000)
                        ),
                        name="unit_conversion_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("unit__regex", "\\S")), name="unit_conversion_unit"
                    ),
                ],
                "indexes": [],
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
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="barcodes",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("code", models.CharField(db_collation="ascii_bin", max_length=128)),
                (
                    "active_code",
                    models.CharField(db_collation="ascii_bin", max_length=128, null=True),
                ),
                ("state", models.CharField(default="ACTIVE", max_length=8)),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="barcodes",
                        to="cya_inventory.unitconversion",
                    ),
                ),
            ],
            options={
                "db_table": "catalog_barcode",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="catalog_barcode_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "active_code"), name="catalog_barcode_active_code"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("active_code", models.F("code")), ("state", "ACTIVE")),
                            models.Q(("active_code__isnull", True), ("state", "RETIRED")),
                            _connector="OR",
                        ),
                        name="catalog_barcode_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[!-~]+$")), name="catalog_barcode_code"
                    ),
                ],
                "indexes": [],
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
                    "supplier_item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.catalogsupplieritem",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.unitconversion",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=20)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "catalog_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="catalog_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("item", "sequence"), name="catalog_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="catalog_evt_seq_min"
                    ),
                    models.CheckConstraint(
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
                                    "UNIT_ADDED",
                                    "UNIT_RETIRED",
                                ),
                            )
                        ),
                        name="catalog_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="Recipient",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("kind", models.CharField(max_length=12)),
                ("external", models.BooleanField(default=False)),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="recipient_entries",
                        to="cya_accounts.user",
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=600)),
                ("email", models.CharField(blank=True, default="", max_length=254)),
                (
                    "email_key",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", max_length=254, null=True
                    ),
                ),
                ("phone", models.CharField(blank=True, default="", max_length=40)),
                ("address", models.TextField(blank=True, default="")),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "recipient",
                "indexes": [
                    models.Index(fields=["organization", "name_key"], name="recipient_name")
                ],
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="recipient_org_id"),
                    models.UniqueConstraint(fields=("organization", "user"), name="recipient_user"),
                    models.UniqueConstraint(
                        fields=("organization", "email_key"), name="recipient_email"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("PERSON", "ORGANIZATION"))),
                        name="recipient_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("user__isnull", True),
                            models.Q(("external", False), ("kind", "PERSON")),
                            _connector="OR",
                        ),
                        name="recipient_user_is_member",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="recipient_name_text"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("email", ""), ("email_key__isnull", True)),
                            models.Q(
                                models.Q(("email", ""), _negated=True), ("email_key__isnull", False)
                            ),
                            _connector="OR",
                        ),
                        name="recipient_email_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="recipient_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="RecipientEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "recipient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.recipient",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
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
                "db_table": "recipient_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="recipient_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("recipient", "sequence"), name="recipient_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="recipient_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED", "LINKED"),
                            )
                        ),
                        name="recipient_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="SupplierQuote",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "supplier_item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="quotes",
                        to="cya_inventory.catalogsupplieritem",
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("price", models.DecimalField(decimal_places=4, max_digits=14)),
                ("quoted_on", models.DateField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "catalog_supplier_quote",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="supplier_quote_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("supplier_item", "sequence"), name="supplier_quote_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="supplier_quote_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("price__gte", 0)), name="supplier_quote_price"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="ReceiptType",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=300)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("active", models.BooleanField(default=True)),
                ("seed_key", models.CharField(db_collation="utf8mb4_bin", max_length=8, null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "receipt_type",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="receipt_type_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "name_key"), name="receipt_type_name"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "seed_key"), name="receipt_type_seed"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="receipt_type_name_text"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("seed_key__isnull", True),
                            ("seed_key__in", ("PURCHASE", "DONATION", "OTHER")),
                            _connector="OR",
                        ),
                        name="receipt_type_seed_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sort_order__lte", 1000000)),
                        name="receipt_type_sort_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="receipt_type_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="ReceiptTypeEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "receipt_type",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.receipttype",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=11)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "receipt_type_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="receipt_type_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("receipt_type", "sequence"), name="receipt_type_evt_sequence"
                    ),
                    models.UniqueConstraint(fields=("command",), name="receipt_type_evt_command"),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="receipt_type_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                        ),
                        name="receipt_type_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyReturnPolicy",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("scope", models.CharField(max_length=8)),
                (
                    "category",
                    models.CharField(db_collation="utf8mb4_bin", max_length=100, null=True),
                ),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("policy", models.CharField(max_length=14)),
                ("days", models.PositiveIntegerField(null=True)),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_return_policy",
                "indexes": [
                    models.Index(fields=["organization", "scope"], name="property_policy_scope_idx")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_return_policy_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "category", "revision"),
                        name="property_return_policy_cat_rev",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "item", "revision"),
                        name="property_return_policy_item_rev",
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="property_return_policy_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("category__regex", "\\S"),
                                ("item__isnull", True),
                                ("scope", "CATEGORY"),
                            ),
                            models.Q(
                                ("category__isnull", True),
                                ("item__isnull", False),
                                ("scope", "ITEM"),
                            ),
                            _connector="OR",
                        ),
                        name="property_return_policy_scope",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("days__gte", 1), ("days__lte", 3650), ("policy", "DAYS")),
                            models.Q(
                                ("days__isnull", True),
                                ("policy__in", ("INDEFINITE", "NEVER_RETURNED", "NONE")),
                            ),
                            _connector="OR",
                        ),
                        name="property_return_policy_value",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)),
                        name="property_return_policy_revision",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PropertyCondition",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=300)),
                (
                    "seed_key",
                    models.CharField(db_collation="utf8mb4_bin", max_length=16, null=True),
                ),
                ("active", models.BooleanField(default=True)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_condition",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_condition_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "name_key"), name="property_condition_name"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "seed_key"), name="property_condition_seed"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="property_condition_named"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("seed_key__isnull", True),
                            ("seed_key__in", ("GOOD", "FAIR", "DAMAGED", "UNSERVICEABLE")),
                            _connector="OR",
                        ),
                        name="property_condition_seed_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sort_order__lte", 1000000)),
                        name="property_condition_sort_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="property_condition_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyConditionEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "condition",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertycondition",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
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
                "db_table": "property_condition_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_condition_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("condition", "sequence"), name="property_condition_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="property_condition_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)),
                        name="property_condition_evt_seq_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                        ),
                        name="property_condition_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDestination",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=100)),
                ("active", models.BooleanField(default=True)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "inventory_destination",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_destination_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "name_key"), name="inv_destination_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="inv_destination_named"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_destination_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDestinationEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "destination",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorydestination",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=7)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_destination_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_destination_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("destination", "sequence"), name="inv_destination_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="inv_destination_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_destination_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("CREATED", "UPDATED"))),
                        name="inv_destination_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDispositionReason",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=300)),
                (
                    "seed_key",
                    models.CharField(db_collation="utf8mb4_bin", max_length=24, null=True),
                ),
                ("active", models.BooleanField(default=True)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "inventory_disposition_reason",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_reason_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "name_key"), name="inv_disposition_reason_name"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "seed_key"), name="inv_disposition_reason_seed"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")),
                        name="inv_disposition_reason_named",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("seed_key__isnull", True),
                            (
                                "seed_key__in",
                                ("EXPIRED", "DAMAGED", "DISCARDED", "RETURNED_TO_SUPPLIER"),
                            ),
                            _connector="OR",
                        ),
                        name="inv_disposition_reason_seed_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sort_order__lte", 1000000)),
                        name="inv_disposition_reason_sort_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)),
                        name="inv_disposition_reason_revision",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDispositionReasonEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "reason",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorydispositionreason",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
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
                "db_table": "inventory_disposition_reason_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_reason_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("reason", "sequence"), name="inv_disposition_reason_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="inv_disposition_reason_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)),
                        name="inv_disposition_reason_evt_seq_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                        ),
                        name="inv_disposition_reason_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InspectionItemCatalogMap",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "inspection_item_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "catalog_item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inspection_item_maps",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "catalog_variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inspection_item_maps",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("variant_key", models.CharField(blank=True, default="", max_length=36)),
                ("effect", models.CharField(max_length=8)),
                ("revision", models.PositiveIntegerField()),
                (
                    "prior_map",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inspectionitemcatalogmap",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inspection_item_catalog_map",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="item_catalog_map_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=(
                            "organization",
                            "inspection_item_id",
                            "catalog_item",
                            "variant_key",
                            "revision",
                        ),
                        name="item_catalog_map_revision_once",
                    ),
                    models.UniqueConstraint(fields=("command",), name="item_catalog_map_command"),
                    models.CheckConstraint(
                        condition=models.Q(("effect__in", ("MAPPED", "UNMAPPED"))),
                        name="item_catalog_map_effect",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="item_catalog_map_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("prior_map__isnull", True), ("revision", 1)),
                            models.Q(("prior_map__isnull", False), ("revision__gt", 1)),
                            _connector="OR",
                        ),
                        name="item_catalog_map_prior_revision",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryBackdatingWindow",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("window_hours", models.PositiveIntegerField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_role_names_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_backdating_window",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inventory_backdating_window_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "revision"), name="inventory_backdating_window_rev"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="inventory_backdating_window_cmd"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)),
                        name="inventory_backdating_window_revision",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("window_hours__gte", 0), ("window_hours__lte", 720)),
                        name="inventory_backdating_window_hours",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="SavedFilter",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("name", models.CharField(max_length=120)),
                ("report_kind", models.CharField(max_length=40)),
                ("definition", models.JSONField(default=dict)),
                ("shared_roles", models.JSONField(default=list)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "saved_filter",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="saved_filter_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="saved_filter_named"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("report_kind__regex", "\\S")),
                        name="saved_filter_report_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="saved_filter_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="StorageLocation",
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
                        related_name="children",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("kind", models.CharField(default="ORDINARY", max_length=20)),
                ("state", models.CharField(default="ACTIVE", max_length=10)),
            ],
            options={
                "db_table": "storage_location",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storage_loc_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "parent", "name"), name="storage_loc_sibling"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("ORDINARY", "QUARANTINE", "IN_TRANSIT"))),
                        name="storage_loc_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ("ACTIVE", "RETIRED"))),
                        name="storage_loc_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="storage_loc_name"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="StorageLocationEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.storagelocation",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=12)),
                ("name", models.CharField(max_length=200)),
                (
                    "parent_id_at_time",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("kind", models.CharField(max_length=20)),
                ("state", models.CharField(max_length=10)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "storage_location_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storage_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("location", "sequence"), name="storage_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="storage_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                ("CREATED", "RENAMED", "MOVED", "RETIRED", "RESTORED"),
                            )
                        ),
                        name="storage_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("ORDINARY", "QUARANTINE", "IN_TRANSIT"))),
                        name="storage_evt_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ("ACTIVE", "RETIRED"))),
                        name="storage_evt_state",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryGrant",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("built_in_role", models.CharField(max_length=30, null=True)),
                (
                    "custom_role",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inventory_grants",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inventory_grants",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("permission", models.CharField(max_length=32)),
                ("effect", models.CharField(max_length=5)),
                ("revision", models.PositiveIntegerField()),
                (
                    "prior_grant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_inventory.inventorygrant",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_core.commandreceipt"
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_grant",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="inv_grant_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("built_in_role__isnull", False), ("custom_role__isnull", True)
                            ),
                            models.Q(
                                ("built_in_role__isnull", True), ("custom_role__isnull", False)
                            ),
                            _connector="OR",
                        ),
                        name="inv_grant_one_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "built_in_role__in",
                                (
                                    "CREW",
                                    "SUPERVISOR",
                                    "SUPPLY_OFFICER",
                                    "VEHICLE_OFFICER",
                                    "ADMINISTRATOR",
                                ),
                            ),
                            ("built_in_role__isnull", True),
                            _connector="OR",
                        ),
                        name="inv_grant_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "permission__in",
                                (
                                    "view_stock",
                                    "withdraw",
                                    "manage_stock",
                                    "adjust",
                                    "manage_storage",
                                    "manage_access",
                                    "catalog",
                                    "financial_view",
                                    "financial_manage",
                                    "property",
                                    "directory",
                                    "inventory_settings",
                                    "backdate_beyond_window",
                                ),
                            )
                        ),
                        name="inv_grant_permission",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effect__in", ("ALLOW", "DENY", "NONE"))),
                        name="inv_grant_effect",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_grant_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("prior_grant__isnull", True), ("revision", 1)),
                            models.Q(("prior_grant__isnull", False), ("revision__gt", 1)),
                            _connector="OR",
                        ),
                        name="inv_grant_prior_revision",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("location__isnull", True),
                                ("permission__in", ("catalog", "directory", "inventory_settings")),
                            ),
                            models.Q(
                                ("permission__in", ("catalog", "directory", "inventory_settings")),
                                _negated=True,
                            ),
                            _connector="OR",
                        ),
                        name="inv_grant_root_scope",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="StockBalance",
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
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("group_key", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("quantity", models.BigIntegerField(default=0)),
            ],
            options={
                "db_table": "stock_balance",
                "indexes": [
                    models.Index(fields=["organization", "location"], name="stock_balance_loc")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="stock_balance_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "group_key"), name="stock_balance_group"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 0)), name="stock_balance_nonnegative"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("group_key__regex", "^[0-9a-f]{64}$")),
                        name="stock_balance_group_key",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ScanLabel",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("code", models.CharField(db_collation="ascii_bin", max_length=11)),
                ("kind", models.CharField(max_length=12)),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("target_key", models.CharField(db_collation="ascii_bin", max_length=64)),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "scan_label",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="scan_label_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "code"), name="scan_label_code"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "target_key"), name="scan_label_target"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "kind__in",
                                ("ITEM", "VARIANT", "PACKAGING", "LOCATION", "STOCK_GROUP"),
                            )
                        ),
                        name="scan_label_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^CYA[A-Z2-7]{8}$")),
                        name="scan_label_code_form",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("target_key__regex", "^[0-9a-f]{64}$")),
                        name="scan_label_target_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("item__isnull", False),
                                ("kind", "ITEM"),
                                ("location__isnull", True),
                                ("unit_conversion__isnull", True),
                                ("variant__isnull", True),
                            ),
                            models.Q(
                                ("item__isnull", False),
                                ("kind", "VARIANT"),
                                ("location__isnull", True),
                                ("unit_conversion__isnull", True),
                                ("variant__isnull", False),
                            ),
                            models.Q(
                                ("item__isnull", False),
                                ("kind", "PACKAGING"),
                                ("location__isnull", True),
                                ("unit_conversion__isnull", False),
                            ),
                            models.Q(
                                ("item__isnull", True),
                                ("kind", "LOCATION"),
                                ("location__isnull", False),
                                ("unit_conversion__isnull", True),
                                ("variant__isnull", True),
                            ),
                            models.Q(
                                ("item__isnull", False),
                                ("kind", "STOCK_GROUP"),
                                ("location__isnull", False),
                                ("unit_conversion__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="scan_label_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind", "STOCK_GROUP"),
                            models.Q(("expiry__isnull", True), ("lot", "")),
                            _connector="OR",
                        ),
                        name="scan_label_lot_expiry",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAsset",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("asset_tag", models.CharField(max_length=64)),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assets",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assets",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("serial_number", models.CharField(blank=True, default="", max_length=100)),
                ("make", models.CharField(blank=True, default="", max_length=100)),
                ("model_name", models.CharField(blank=True, default="", max_length=100)),
                ("barcode", models.CharField(db_collation="ascii_bin", max_length=128, null=True)),
                (
                    "acquisition_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                ("acquired_on", models.DateField(null=True)),
                (
                    "condition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertycondition",
                    ),
                ),
                ("status", models.CharField(default="IN_SERVICE", max_length=20)),
                (
                    "home_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "responsible",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "parent",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="attached",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_asset",
                "indexes": [
                    models.Index(
                        fields=["organization", "serial_number"], name="property_asset_serial"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_asset_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "asset_tag"), name="property_asset_tag"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "barcode"), name="property_asset_barcode"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("asset_tag__regex", "\\S")),
                        name="property_asset_tag_text",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("barcode__isnull", True),
                            ("barcode__regex", "^[!-~]+$"),
                            _connector="OR",
                        ),
                        name="property_asset_barcode_code",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "status__in",
                                (
                                    "IN_SERVICE",
                                    "OUT_OF_SERVICE",
                                    "PERMANENTLY_ISSUED",
                                    "RETIRED",
                                    "WRITTEN_OFF",
                                ),
                            )
                        ),
                        name="property_asset_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("acquisition_cost__isnull", True),
                            ("acquisition_cost__gte", 0),
                            _connector="OR",
                        ),
                        name="property_asset_cost",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("status", "PERMANENTLY_ISSUED"), _negated=True),
                            ("custodian__isnull", False),
                            _connector="OR",
                        ),
                        name="property_asset_permanent_custodian",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("parent", models.F("id")), _negated=True),
                        name="property_asset_not_own_parent",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="property_asset_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PropertyAssetEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "asset",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyasset",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=24)),
                ("status", models.CharField(max_length=20)),
                (
                    "home_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "responsible",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "parent",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                (
                    "acquisition_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                (
                    "condition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertycondition",
                    ),
                ),
                ("snapshot", models.JSONField()),
                ("reason", models.TextField(blank=True, default="")),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_asset_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_asset_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("asset", "sequence"), name="property_asset_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command", "event_type"), name="property_asset_evt_command_type"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="property_asset_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "CREATED",
                                    "UPDATED",
                                    "MOVED",
                                    "CUSTODY_CHANGED",
                                    "RESPONSIBILITY_CHANGED",
                                    "REHOMED",
                                    "ATTACHED",
                                    "DETACHED",
                                    "STATUS_CHANGED",
                                    "COST_CORRECTED",
                                    "CONDITION_CHANGED",
                                ),
                            )
                        ),
                        name="property_asset_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "status__in",
                                (
                                    "IN_SERVICE",
                                    "OUT_OF_SERVICE",
                                    "PERMANENTLY_ISSUED",
                                    "RETIRED",
                                    "WRITTEN_OFF",
                                ),
                            )
                        ),
                        name="property_asset_evt_status",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAssignment",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "asset",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assignments",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("quantity", models.BigIntegerField(null=True)),
                (
                    "home_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("assignee_kind", models.CharField(max_length=9)),
                (
                    "recipient",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="property_assignments",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("vehicle_text", models.CharField(blank=True, default="", max_length=200)),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "target_asset",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                ("kind", models.CharField(max_length=10)),
                ("expected_return_on", models.DateField(null=True)),
                ("return_policy", models.CharField(max_length=14, null=True)),
                ("return_policy_days", models.PositiveIntegerField(null=True)),
                ("policy_overridden", models.BooleanField(default=False)),
                ("override_reason", models.TextField(blank=True, default="")),
                ("prior_status", models.CharField(max_length=20, null=True)),
            ],
            options={
                "db_table": "property_assignment",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_assignment_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("asset__isnull", False),
                                ("item__isnull", True),
                                ("quantity__isnull", True),
                                ("variant__isnull", True),
                            ),
                            models.Q(
                                ("asset__isnull", True),
                                ("item__isnull", False),
                                ("quantity__gte", 1),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_subject",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("assignee_kind", "RECIPIENT"),
                                ("location__isnull", True),
                                ("recipient__isnull", False),
                                ("target_asset__isnull", True),
                                ("vehicle_id__isnull", True),
                                ("vehicle_text", ""),
                            ),
                            models.Q(
                                ("assignee_kind", "VEHICLE"),
                                ("location__isnull", True),
                                ("recipient__isnull", True),
                                ("target_asset__isnull", True),
                                ("vehicle_id__isnull", False),
                                ("vehicle_text", ""),
                            ),
                            models.Q(
                                ("assignee_kind", "VEHICLE"),
                                ("location__isnull", True),
                                ("recipient__isnull", True),
                                ("target_asset__isnull", True),
                                ("vehicle_id__isnull", True),
                                ("vehicle_text__regex", "\\S"),
                            ),
                            models.Q(
                                ("assignee_kind", "LOCATION"),
                                ("location__isnull", False),
                                ("recipient__isnull", True),
                                ("target_asset__isnull", True),
                                ("vehicle_id__isnull", True),
                                ("vehicle_text", ""),
                            ),
                            models.Q(
                                ("assignee_kind", "ASSET"),
                                ("location__isnull", True),
                                ("recipient__isnull", True),
                                ("target_asset__isnull", False),
                                ("vehicle_id__isnull", True),
                                ("vehicle_text", ""),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_assignee",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("target_asset", models.F("asset")), _negated=True),
                        name="property_assignment_not_itself",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("expected_return_on__isnull", False), ("kind", "TEMPORARY")),
                            models.Q(
                                ("expected_return_on__isnull", True),
                                ("kind__in", ("INDEFINITE", "PERMANENT")),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "PERMANENT"), _negated=True),
                            ("assignee_kind", "RECIPIENT"),
                            _connector="OR",
                        ),
                        name="property_assignment_permanent_recipient",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("return_policy__isnull", True),
                                ("return_policy_days__isnull", True),
                            ),
                            models.Q(
                                ("return_policy", "DAYS"),
                                ("return_policy_days__gte", 1),
                                ("return_policy_days__lte", 3650),
                            ),
                            models.Q(
                                ("return_policy__in", ("INDEFINITE", "NEVER_RETURNED")),
                                ("return_policy_days__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_policy",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("override_reason", ""), ("policy_overridden", False)),
                            models.Q(
                                ("override_reason__regex", "\\S"), ("policy_overridden", True)
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_override",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("asset__isnull", False),
                                ("kind", "PERMANENT"),
                                ("prior_status__in", ("IN_SERVICE", "OUT_OF_SERVICE")),
                            ),
                            models.Q(
                                models.Q(
                                    ("asset__isnull", False), ("kind", "PERMANENT"), _negated=True
                                ),
                                ("prior_status__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_prior_status",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAssignmentEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "assignment",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyassignment",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=17)),
                ("kind", models.CharField(max_length=10)),
                ("expected_return_on", models.DateField(null=True)),
                ("policy_overridden", models.BooleanField(default=False)),
                ("prior_status", models.CharField(max_length=20, null=True)),
                ("reason", models.TextField(blank=True, default="")),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
                ("quantity", models.BigIntegerField(null=True)),
                ("outstanding_quantity", models.BigIntegerField(null=True)),
                ("issued_quantity", models.BigIntegerField(null=True)),
            ],
            options={
                "db_table": "property_assignment_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_assignment_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("assignment", "sequence"), name="property_assignment_evt_seq"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="property_assignment_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)),
                        name="property_assignment_evt_seq_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                ("ASSIGNED", "RETURNED", "CONVERTED", "POLICY_OVERRIDDEN"),
                            )
                        ),
                        name="property_assignment_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("expected_return_on__isnull", False), ("kind", "TEMPORARY")),
                            models.Q(
                                ("expected_return_on__isnull", True),
                                ("kind__in", ("INDEFINITE", "PERMANENT")),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_evt_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("prior_status__isnull", True),
                            ("prior_status__in", ("IN_SERVICE", "OUT_OF_SERVICE")),
                            _connector="OR",
                        ),
                        name="property_assignment_evt_prior",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("CONVERTED", "POLICY_OVERRIDDEN")),
                                _negated=True,
                            ),
                            ("reason__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="property_assignment_evt_reason",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("issued_quantity__isnull", True),
                                ("outstanding_quantity__isnull", True),
                                ("quantity__isnull", True),
                            ),
                            models.Q(
                                ("issued_quantity__gte", 0),
                                ("outstanding_quantity__gte", 0),
                                models.Q(
                                    ("quantity__isnull", True),
                                    ("quantity__gte", 1),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="property_assignment_evt_quantity",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyIncident",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "asset",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="incidents",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                (
                    "assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="incidents",
                        to="cya_inventory.propertyassignment",
                    ),
                ),
                ("kind", models.CharField(max_length=11)),
                ("description", models.TextField()),
                (
                    "reported_condition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertycondition",
                    ),
                ),
                (
                    "reported_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("reported_at", models.DateTimeField()),
                ("status", models.CharField(default="OPEN", max_length=8)),
                ("outcome", models.CharField(max_length=11, null=True)),
                ("recovered_status", models.CharField(max_length=14, null=True)),
                ("resolution_reason", models.TextField(blank=True, default="")),
                (
                    "resolved_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("resolved_at", models.DateTimeField(null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_incident",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_incident_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("asset__isnull", False), ("assignment__isnull", False), _connector="OR"
                        ),
                        name="property_incident_subject",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ("LOSS", "DAMAGE", "MALFUNCTION")),
                            models.Q(
                                ("asset__isnull", False),
                                ("kind__in", ("LOSS", "DAMAGE")),
                                _connector="OR",
                            ),
                        ),
                        name="property_incident_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("description__regex", "\\S")),
                        name="property_incident_description",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("outcome__isnull", True),
                                ("recovered_status__isnull", True),
                                ("resolution_reason", ""),
                                ("resolved_at__isnull", True),
                                ("resolved_by__isnull", True),
                                ("status", "OPEN"),
                            ),
                            models.Q(
                                (
                                    "outcome__in",
                                    (
                                        "AVAILABLE",
                                        "UNAVAILABLE",
                                        "RECOVERED",
                                        "RETIRED",
                                        "WRITTEN_OFF",
                                        "RECORDED",
                                    ),
                                ),
                                ("resolved_at__isnull", False),
                                ("resolved_by__isnull", False),
                                ("status", "RESOLVED"),
                            ),
                            _connector="OR",
                        ),
                        name="property_incident_resolution",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("outcome", "RECOVERED"),
                                ("recovered_status__in", ("IN_SERVICE", "OUT_OF_SERVICE")),
                            ),
                            models.Q(
                                models.Q(("outcome", "RECOVERED"), _negated=True),
                                ("recovered_status__isnull", True),
                            ),
                            ("outcome__isnull", True),
                            _connector="OR",
                        ),
                        name="property_incident_recovered",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("outcome__isnull", True),
                            models.Q(
                                ("outcome__in", ("RETIRED", "WRITTEN_OFF", "RECORDED")),
                                _negated=True,
                            ),
                            ("resolution_reason__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="property_incident_reason",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("outcome__isnull", True),
                            models.Q(("outcome", "RECOVERED"), _negated=True),
                            ("kind", "LOSS"),
                            _connector="OR",
                        ),
                        name="property_incident_recovery_loss",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__in", (1, 2))),
                        name="property_incident_revision",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyIncidentEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "incident",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyincident",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=8)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_incident_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_incident_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("incident", "sequence"), name="property_incident_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="property_incident_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__in", (1, 2))),
                        name="property_incident_evt_seq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "REPORTED"), ("sequence", 1)),
                            models.Q(("event_type", "RESOLVED"), ("sequence", 2)),
                            _connector="OR",
                        ),
                        name="property_incident_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyIncidentFile",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "incident",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="cya_inventory.propertyincident",
                    ),
                ),
                (
                    "stored_file",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_stored_files.storedfile",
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
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_incident_file",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_incident_file_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="property_incident_file_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("incident", "sequence"), name="property_incident_file_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="property_incident_file_seq"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyIncidentFileEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyincidentfile",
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
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("reason", models.TextField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("service_identity", models.CharField(blank=True, default="", max_length=200)),
                ("job_key", models.CharField(blank=True, default="", max_length=200)),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_incident_file_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="property_incident_fevt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="property_incident_fevt_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("file", "sequence"), name="property_incident_fevt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "REMOVE"), ("sequence", 1)),
                            models.Q(("event_type", "PURGE"), ("sequence", 2)),
                            _connector="OR",
                        ),
                        name="property_incident_fevt_seq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("REMOVE", "PURGE"))),
                        name="property_incident_fevt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")),
                        name="property_incident_fevt_reason",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCount",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("kind", models.CharField(max_length=7)),
                ("status", models.CharField(default="OPEN", max_length=9)),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "category",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                ("title", models.CharField(blank=True, default="", max_length=200)),
                ("note", models.TextField(blank=True, default="")),
                (
                    "opened_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("opened_at", models.DateTimeField()),
                (
                    "finished_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("finished_at", models.DateTimeField(null=True)),
                (
                    "cancelled_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("cancelled_at", models.DateTimeField(null=True)),
                ("cancel_reason", models.TextField(blank=True, default="")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "inventory_count",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "opened_at"], name="inv_count_status_at"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="inv_count_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("SPOT", "SESSION"))), name="inv_count_kind"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("status__in", ("OPEN", "FINISHED", "CANCELLED"))),
                        name="inv_count_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "SPOT"), _negated=True),
                            ("status", "FINISHED"),
                            _connector="OR",
                        ),
                        name="inv_count_spot_finished",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("category", ""), ("item__isnull", True), _connector="OR"
                        ),
                        name="inv_count_scope_one",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("variant__isnull", True), ("item__isnull", False), _connector="OR"
                        ),
                        name="inv_count_scope_variant",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("cancel_reason", ""),
                                ("cancelled_at__isnull", True),
                                ("cancelled_by__isnull", True),
                                ("finished_at__isnull", True),
                                ("finished_by__isnull", True),
                                ("status", "OPEN"),
                            ),
                            models.Q(
                                ("cancel_reason", ""),
                                ("cancelled_at__isnull", True),
                                ("cancelled_by__isnull", True),
                                ("finished_at__isnull", False),
                                ("finished_by__isnull", False),
                                ("status", "FINISHED"),
                            ),
                            models.Q(
                                ("cancel_reason__regex", "\\S"),
                                ("cancelled_at__isnull", False),
                                ("cancelled_by__isnull", False),
                                ("finished_at__isnull", True),
                                ("finished_by__isnull", True),
                                ("status", "CANCELLED"),
                            ),
                            _connector="OR",
                        ),
                        name="inv_count_closed",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_count_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountGroup",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="groups",
                        to="cya_inventory.inventorycount",
                    ),
                ),
                ("group_number", models.PositiveIntegerField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
            ],
            options={
                "db_table": "inventory_count_group",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_group_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("count", "group_number"), name="inv_count_group_number"
                    ),
                    models.UniqueConstraint(
                        fields=("count", "balance"), name="inv_count_group_balance"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("group_number__gte", 1)), name="inv_count_group_num_min"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorycount",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("counted_quantity", models.BigIntegerField()),
                ("finding", models.CharField(max_length=10)),
                (
                    "group",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorycountgroup",
                    ),
                ),
                (
                    "balance",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                (
                    "counter",
                    models.ForeignKey(
                        db_column="actor_user_id",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("counted_at", models.DateTimeField(db_column="recorded_at")),
                (
                    "replaces",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replaced_by",
                        to="cya_inventory.inventorycountline",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_count_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("count", "line_number"), name="inv_count_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)), name="inv_count_line_num_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("counted_quantity__gte", 0), ("counted_quantity__lte", 10000000)
                        ),
                        name="inv_count_line_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("finding__in", ("COUNTED", "UNEXPECTED", "NOT_FOUND"))),
                        name="inv_count_line_finding",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("finding", "NOT_FOUND"), _negated=True),
                            models.Q(("counted_quantity", 0), ("group__isnull", False)),
                            _connector="OR",
                        ),
                        name="inv_count_line_not_found",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("finding", "UNEXPECTED"), _negated=True),
                            ("group__isnull", True),
                            _connector="OR",
                        ),
                        name="inv_count_line_unexpected",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("replaces__isnull", True),
                            models.Q(("replaces", models.F("id")), _negated=True),
                            _connector="OR",
                        ),
                        name="inv_count_line_not_self",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="LedgerTransaction",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("transaction_type", models.CharField(max_length=20)),
                ("effective_at", models.DateTimeField()),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("destination", models.CharField(max_length=12, null=True)),
                ("destination_text", models.CharField(blank=True, default="", max_length=200)),
                ("reason", models.TextField(blank=True, default="")),
                ("line_count", models.PositiveIntegerField()),
                (
                    "corrects",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="corrections",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                (
                    "count_line",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="adjustment",
                        to="cya_inventory.inventorycountline",
                    ),
                ),
            ],
            options={
                "db_table": "ledger_transaction",
                "indexes": [
                    models.Index(fields=["organization", "recorded_at"], name="ledger_txn_recorded")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="ledger_txn_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "transaction_type__in",
                                (
                                    "RECEIPT",
                                    "OPENING_BALANCE",
                                    "RETURN",
                                    "WITHDRAWAL",
                                    "TRANSFER",
                                    "DISPOSITION",
                                    "TRANSIT_SHORTFALL",
                                    "PROPERTY_ASSIGN",
                                    "PROPERTY_RETURN",
                                    "CORRECTION",
                                    "COUNT_ADJUSTMENT",
                                ),
                            )
                        ),
                        name="ledger_txn_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effective_at__lte", models.F("recorded_at"))),
                        name="ledger_txn_not_future",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                (
                                    "destination__in",
                                    (
                                        "AMBULANCE",
                                        "TRAINING",
                                        "STATION",
                                        "EVENT",
                                        "DONATION",
                                        "CUSTOM",
                                        "OTHER",
                                    ),
                                ),
                                ("transaction_type", "WITHDRAWAL"),
                            ),
                            models.Q(
                                models.Q(("transaction_type", "WITHDRAWAL"), _negated=True),
                                ("destination__isnull", True),
                                ("destination_text", ""),
                            ),
                            _connector="OR",
                        ),
                        name="ledger_txn_destination",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("destination", "OTHER"), _negated=True),
                            ("destination_text__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="ledger_txn_other_explained",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_count__gte", 1)), name="ledger_txn_line_count"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("transaction_type", "DISPOSITION"), _negated=True),
                            ("reason__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="ledger_txn_disposal_reason",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("count_line__isnull", False),
                                ("effective_at", models.F("recorded_at")),
                                ("reason__regex", "\\S"),
                                ("transaction_type", "COUNT_ADJUSTMENT"),
                            ),
                            models.Q(
                                models.Q(("transaction_type", "COUNT_ADJUSTMENT"), _negated=True),
                                ("count_line__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="ledger_txn_count_adjustment",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="LedgerLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "ledger_transaction",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "counterpart_location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("base_quantity", models.BigIntegerField()),
                ("quantity", models.PositiveIntegerField()),
                ("unit", models.CharField(max_length=40)),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("base_per_unit", models.PositiveIntegerField()),
                ("effective_at", models.DateTimeField()),
                (
                    "property_assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="ledger_lines",
                        to="cya_inventory.propertyassignment",
                    ),
                ),
                (
                    "reverses_line",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reversals",
                        to="cya_inventory.ledgerline",
                    ),
                ),
            ],
            options={
                "db_table": "ledger_line",
                "indexes": [
                    models.Index(fields=["balance", "effective_at"], name="ledger_line_group_time")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="ledger_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("ledger_transaction", "line_number"), name="ledger_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)), name="ledger_line_number_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1), ("base_per_unit__gte", 1)),
                        name="ledger_line_entered",
                    ),
                    models.CheckConstraint(
                        condition=django.db.models.lookups.Exact(
                            django.db.models.functions.math.Abs("base_quantity"),
                            django.db.models.expressions.CombinedExpression(
                                models.F("quantity"), "*", models.F("base_per_unit")
                            ),
                        ),
                        name="ledger_line_conversion",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("unit__regex", "\\S")), name="ledger_line_unit"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="CostLayer",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="layers",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                (
                    "ledger_line",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="layer",
                        to="cya_inventory.ledgerline",
                    ),
                ),
                ("origin", models.CharField(max_length=15)),
                ("quantity", models.BigIntegerField()),
                (
                    "entered_unit_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                ("unit_cost", models.DecimalField(decimal_places=10, max_digits=24, null=True)),
            ],
            options={
                "db_table": "cost_layer",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="cost_layer_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("origin__in", ("RECEIPT", "OPENING_BALANCE", "RETURN"))
                        ),
                        name="cost_layer_origin",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gt", 0)), name="cost_layer_quantity"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("entered_unit_cost__isnull", True), ("unit_cost__isnull", True)
                            ),
                            models.Q(
                                ("entered_unit_cost__gte", 0),
                                ("unit_cost__gte", 0),
                                models.Q(("origin", "RETURN"), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="cost_layer_cost",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="CostCorrection",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "layer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="corrections",
                        to="cya_inventory.costlayer",
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "entered_unit_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                ("unit_cost", models.DecimalField(decimal_places=10, max_digits=24, null=True)),
                ("reason", models.TextField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "cost_correction",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="cost_correction_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("layer", "sequence"), name="cost_correction_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="cost_correction_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("entered_unit_cost__isnull", True), ("unit_cost__isnull", True)
                            ),
                            models.Q(("entered_unit_cost__gte", 0), ("unit_cost__gte", 0)),
                            _connector="OR",
                        ),
                        name="cost_correction_cost",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")), name="cost_correction_reason"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryReceipt",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("status", models.CharField(default="DRAFT", max_length=9)),
                ("source_type", models.CharField(max_length=8)),
                (
                    "supplier",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.supplier",
                    ),
                ),
                ("source_text", models.CharField(blank=True, default="", max_length=200)),
                (
                    "receipt_type",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.receipttype",
                    ),
                ),
                ("received_on", models.DateField()),
                ("reference", models.CharField(blank=True, default="", max_length=100)),
                ("notes", models.TextField(blank=True, default="")),
                (
                    "receiver",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "posted_transaction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("posted_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "inventory_receipt",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "created_at"],
                        name="inv_receipt_status_at",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_receipt_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("status__in", ("DRAFT", "POSTED", "DISCARDED"))),
                        name="inv_receipt_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("source_text", ""),
                                ("source_type", "SUPPLIER"),
                                ("supplier__isnull", False),
                            ),
                            models.Q(
                                ("source_text__regex", "\\S"),
                                ("source_type", "OTHER"),
                                ("supplier__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_receipt_source",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("posted_at__isnull", False),
                                ("posted_transaction__isnull", False),
                                ("status", "POSTED"),
                            ),
                            models.Q(
                                models.Q(("status", "POSTED"), _negated=True),
                                ("posted_at__isnull", True),
                                ("posted_transaction__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_receipt_posted",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_receipt_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryReceiptLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventoryreceipt",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("quantity", models.PositiveIntegerField()),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("unit_cost", models.DecimalField(decimal_places=4, max_digits=14, null=True)),
                (
                    "cost_author",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("cost_stale", models.BooleanField(default=False)),
            ],
            options={
                "db_table": "inventory_receipt_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_receipt_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("receipt", "line_number"), name="inv_receipt_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)), name="inv_receipt_line_num_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)), name="inv_receipt_line_quantity"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("unit_cost__isnull", True), ("unit_cost__gte", 0), _connector="OR"
                        ),
                        name="inv_receipt_line_cost",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("unit_cost__isnull", False),
                            models.Q(("cost_author__isnull", True), ("cost_stale", False)),
                            _connector="OR",
                        ),
                        name="inv_receipt_line_cost_author",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryReceiptEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventoryreceipt",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=9)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_receipt_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_receipt_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("receipt", "sequence"), name="inv_receipt_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command", "receipt", "event_type"),
                        name="inv_receipt_evt_command_receipt",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_receipt_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DISCARDED", "POSTED"))
                        ),
                        name="inv_receipt_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryWithdrawal",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("status", models.CharField(default="DRAFT", max_length=9)),
                ("destination", models.CharField(max_length=9)),
                (
                    "custom_destination",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydestination",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("destination_text", models.CharField(blank=True, default="", max_length=200)),
                ("notes", models.TextField(blank=True, default="")),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "posted_transaction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("posted_at", models.DateTimeField(null=True)),
                (
                    "deficiency_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
            ],
            options={
                "db_table": "inventory_withdrawal",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "created_at"],
                        name="inv_withdrawal_status_at",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_withdrawal_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("status__in", ("DRAFT", "POSTED", "DISCARDED"))),
                        name="inv_withdrawal_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "destination__in",
                                (
                                    "AMBULANCE",
                                    "TRAINING",
                                    "STATION",
                                    "EVENT",
                                    "DONATION",
                                    "CUSTOM",
                                    "OTHER",
                                ),
                            )
                        ),
                        name="inv_withdrawal_destination",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("custom_destination__isnull", False),
                                ("destination", "CUSTOM"),
                                ("destination_text", ""),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("destination", "AMBULANCE"),
                                ("destination_text", ""),
                                ("vehicle_id__isnull", False),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("destination", "AMBULANCE"),
                                ("destination_text__regex", "\\S"),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("destination", "OTHER"),
                                ("destination_text__regex", "\\S"),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("destination__in", ("TRAINING", "STATION", "EVENT", "DONATION")),
                                ("destination_text", ""),
                                ("vehicle_id__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_dest_detail",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("posted_at__isnull", False), ("status", "POSTED")),
                            models.Q(
                                models.Q(("status", "POSTED"), _negated=True),
                                ("posted_at__isnull", True),
                                ("posted_transaction__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_posted",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_withdrawal_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("deficiency_id__isnull", True),
                            models.Q(("destination", "AMBULANCE"), ("vehicle_id__isnull", False)),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_link_vehicle",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryWithdrawalEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "withdrawal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorywithdrawal",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=9)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_withdrawal_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_withdrawal_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("withdrawal", "sequence"), name="inv_withdrawal_evt_sequence"
                    ),
                    models.UniqueConstraint(fields=("command",), name="inv_withdrawal_evt_command"),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_withdrawal_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DISCARDED", "POSTED"))
                        ),
                        name="inv_withdrawal_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorycount",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=17)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_count_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("count", "sequence"), name="inv_count_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command", "count", "event_type"),
                        name="inv_count_evt_command_count",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_count_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "OPENED",
                                    "LINES_RECORDED",
                                    "FINISHED",
                                    "CANCELLED",
                                    "RECONCILED",
                                    "ADJUSTED",
                                    "RECOUNT_REQUESTED",
                                ),
                            )
                        ),
                        name="inv_count_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountReconciliation",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reconciliations",
                        to="cya_inventory.inventorycount",
                    ),
                ),
                ("run_number", models.PositiveIntegerField()),
                (
                    "command",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_count_reconciliation",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_rec_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("count", "run_number"), name="inv_count_rec_run"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("run_number__gte", 1)), name="inv_count_rec_run_min"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountRecountRequest",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorycount",
                    ),
                ),
                (
                    "line",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="recount_request",
                        to="cya_inventory.inventorycountline",
                    ),
                ),
                ("reason", models.TextField()),
                (
                    "command",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_count_recount_request",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_rcr_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")), name="inv_count_rcr_reason"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryReturn",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("source", models.CharField(max_length=9)),
                (
                    "custom_destination",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydestination",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("source_text", models.CharField(blank=True, default="", max_length=200)),
                ("notes", models.TextField(blank=True, default="")),
                (
                    "withdrawal",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="cya_inventory.inventorywithdrawal",
                    ),
                ),
                (
                    "posted_transaction",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                (
                    "posted_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("posted_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_return",
                "indexes": [
                    models.Index(fields=["organization", "posted_at"], name="inv_return_posted_at")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_return_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "source__in",
                                (
                                    "AMBULANCE",
                                    "TRAINING",
                                    "STATION",
                                    "EVENT",
                                    "DONATION",
                                    "CUSTOM",
                                    "OTHER",
                                ),
                            )
                        ),
                        name="inv_return_source",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("custom_destination__isnull", False),
                                ("source", "CUSTOM"),
                                ("source_text", ""),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("source", "AMBULANCE"),
                                ("source_text", ""),
                                ("vehicle_id__isnull", False),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("source", "AMBULANCE"),
                                ("source_text__regex", "\\S"),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("source", "OTHER"),
                                ("source_text__regex", "\\S"),
                                ("vehicle_id__isnull", True),
                            ),
                            models.Q(
                                ("custom_destination__isnull", True),
                                ("source__in", ("TRAINING", "STATION", "EVENT", "DONATION")),
                                ("source_text", ""),
                                ("vehicle_id__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_return_source_detail",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryReturnEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "inventory_return",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventoryreturn",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=6)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_return_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_return_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("inventory_return", "sequence"), name="inv_return_evt_sequence"
                    ),
                    models.UniqueConstraint(fields=("command",), name="inv_return_evt_command"),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_return_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("POSTED",))),
                        name="inv_return_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransfer",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("status", models.CharField(default="DRAFT", max_length=10)),
                ("mode", models.CharField(default="IMMEDIATE", max_length=9)),
                (
                    "source_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "destination_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("notes", models.TextField(blank=True, default="")),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "posted_transaction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("posted_at", models.DateTimeField(null=True)),
                (
                    "transit_location",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "dispatch_transaction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("dispatched_at", models.DateTimeField(null=True)),
                ("closed_at", models.DateTimeField(null=True)),
                ("close_reason", models.TextField(blank=True, default="")),
            ],
            options={
                "db_table": "inventory_transfer",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "created_at"],
                        name="inv_transfer_status_at",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "status__in",
                                (
                                    "DRAFT",
                                    "POSTED",
                                    "DISCARDED",
                                    "IN_TRANSIT",
                                    "RECEIVED",
                                    "CLOSED",
                                ),
                            )
                        ),
                        name="inv_transfer_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("source_location", models.F("destination_location")), _negated=True
                        ),
                        name="inv_transfer_two_locations",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("posted_at__isnull", False),
                                ("posted_transaction__isnull", False),
                                ("status", "POSTED"),
                            ),
                            models.Q(
                                models.Q(("status", "POSTED"), _negated=True),
                                ("posted_at__isnull", True),
                                ("posted_transaction__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_transfer_posted",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_transfer_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("mode__in", ("IMMEDIATE", "TWO_STAGE"))),
                        name="inv_transfer_mode",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                models.Q(
                                    ("status__in", ("IN_TRANSIT", "RECEIVED", "CLOSED")),
                                    _negated=True,
                                ),
                                ("mode", "TWO_STAGE"),
                                _connector="OR",
                            ),
                            models.Q(
                                models.Q(("status", "POSTED"), _negated=True),
                                ("mode", "IMMEDIATE"),
                                _connector="OR",
                            ),
                        ),
                        name="inv_transfer_mode_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("dispatch_transaction__isnull", False),
                                ("dispatched_at__isnull", False),
                                ("status__in", ("IN_TRANSIT", "RECEIVED", "CLOSED")),
                                ("transit_location__isnull", False),
                            ),
                            models.Q(
                                models.Q(
                                    ("status__in", ("IN_TRANSIT", "RECEIVED", "CLOSED")),
                                    _negated=True,
                                ),
                                ("dispatch_transaction__isnull", True),
                                ("dispatched_at__isnull", True),
                                ("transit_location__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_transfer_dispatched",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("closed_at__isnull", False), ("status__in", ("RECEIVED", "CLOSED"))
                            ),
                            models.Q(
                                models.Q(("status__in", ("RECEIVED", "CLOSED")), _negated=True),
                                ("closed_at__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_transfer_closed",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("close_reason__regex", "\\S"), ("status", "CLOSED")),
                            models.Q(
                                models.Q(("status", "CLOSED"), _negated=True), ("close_reason", "")
                            ),
                            _connector="OR",
                        ),
                        name="inv_transfer_close_reason",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorytransfer",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("quantity", models.PositiveIntegerField()),
                ("base_quantity", models.BigIntegerField()),
                ("physical_override", models.BooleanField(default=False)),
            ],
            options={
                "db_table": "inventory_transfer_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("transfer", "line_number"), name="inv_transfer_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)),
                        name="inv_transfer_line_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("base_quantity__gte", 1), ("quantity__gte", 1)),
                        name="inv_transfer_line_quantity",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferPick",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="picks",
                        to="cya_inventory.inventorytransferline",
                    ),
                ),
                ("pick_number", models.PositiveIntegerField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                ("quantity", models.BigIntegerField()),
            ],
            options={
                "db_table": "inventory_transfer_pick",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_pick_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "pick_number"), name="inv_transfer_pick_number"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "balance"), name="inv_transfer_pick_group"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("pick_number__gte", 1)),
                        name="inv_transfer_pick_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)), name="inv_transfer_pick_quantity"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorytransfer",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_transfer_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("transfer", "sequence"), name="inv_transfer_evt_sequence"
                    ),
                    models.UniqueConstraint(fields=("command",), name="inv_transfer_evt_command"),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_transfer_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "CREATED",
                                    "UPDATED",
                                    "DISCARDED",
                                    "POSTED",
                                    "DISPATCHED",
                                    "RECEIVED",
                                    "CLOSED",
                                ),
                            )
                        ),
                        name="inv_transfer_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferReceipt",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="receipts",
                        to="cya_inventory.inventorytransfer",
                    ),
                ),
                ("receipt_number", models.PositiveIntegerField()),
                (
                    "ledger_transaction",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("notes", models.TextField(blank=True, default="")),
            ],
            options={
                "db_table": "inventory_transfer_receipt",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_receipt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("transfer", "receipt_number"), name="inv_transfer_receipt_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("receipt_number__gte", 1)),
                        name="inv_transfer_receipt_num_min",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferReceiptLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorytransferreceipt",
                    ),
                ),
                (
                    "pick",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="received",
                        to="cya_inventory.inventorytransferpick",
                    ),
                ),
                ("quantity", models.BigIntegerField()),
            ],
            options={
                "db_table": "inventory_transfer_receipt_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_rcpt_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("receipt", "pick"), name="inv_transfer_rcpt_line_pick"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)),
                        name="inv_transfer_rcpt_line_quantity",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDisposition",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("status", models.CharField(default="DRAFT", max_length=9)),
                (
                    "reason",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydispositionreason",
                    ),
                ),
                (
                    "supplier",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.supplier",
                    ),
                ),
                ("notes", models.TextField(blank=True, default="")),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "posted_transaction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("posted_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "inventory_disposition",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "created_at"],
                        name="inv_disposition_status_at",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("status__in", ("DRAFT", "POSTED", "DISCARDED"))),
                        name="inv_disposition_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("posted_at__isnull", False),
                                ("posted_transaction__isnull", False),
                                ("status", "POSTED"),
                            ),
                            models.Q(
                                models.Q(("status", "POSTED"), _negated=True),
                                ("posted_at__isnull", True),
                                ("posted_transaction__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_disposition_posted",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_disposition_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryDispositionLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "disposition",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorydisposition",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("quantity", models.PositiveIntegerField()),
                ("base_quantity", models.BigIntegerField()),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("physical_override", models.BooleanField(default=False)),
                ("removed", models.BigIntegerField(null=True)),
            ],
            options={
                "db_table": "inventory_disposition_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("disposition", "line_number"), name="inv_disposition_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)),
                        name="inv_disposition_line_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("base_quantity__gte", 1), ("quantity__gte", 1)),
                        name="inv_disposition_line_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("removed__isnull", True),
                            models.Q(
                                ("removed__gte", 0), ("removed__lte", models.F("base_quantity"))
                            ),
                            _connector="OR",
                        ),
                        name="inv_disposition_line_removed",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDispositionPick",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="picks",
                        to="cya_inventory.inventorydispositionline",
                    ),
                ),
                ("pick_number", models.PositiveIntegerField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                ("quantity", models.BigIntegerField()),
                ("removed", models.BigIntegerField(null=True)),
            ],
            options={
                "db_table": "inventory_disposition_pick",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_pick_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "pick_number"), name="inv_disposition_pick_number"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "balance"), name="inv_disposition_pick_group"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("pick_number__gte", 1)),
                        name="inv_disposition_pick_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)),
                        name="inv_disposition_pick_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("removed__isnull", True),
                            models.Q(("removed__gte", 0), ("removed__lte", models.F("quantity"))),
                            _connector="OR",
                        ),
                        name="inv_disposition_pick_removed",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDispositionEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "disposition",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorydisposition",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=9)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_disposition_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disposition_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("disposition", "sequence"), name="inv_disposition_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("command",), name="inv_disposition_evt_command"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_disposition_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type__in", ("CREATED", "UPDATED", "DISCARDED", "POSTED"))
                        ),
                        name="inv_disposition_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="StockHold",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "batch_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("scope", models.CharField(max_length=8)),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("target_kind", models.CharField(max_length=8)),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("quantity", models.BigIntegerField(null=True)),
                (
                    "balance",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                ("reason", models.TextField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "stock_hold",
                "indexes": [
                    models.Index(fields=["organization", "batch_id"], name="stock_hold_batch"),
                    models.Index(
                        fields=["organization", "target_kind", "item", "variant", "lot"],
                        name="stock_hold_target",
                    ),
                    models.Index(fields=["organization", "balance"], name="stock_hold_balance"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="stock_hold_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("scope__in", ("AGENCY", "LOCATION"))),
                        name="stock_hold_scope",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("target_kind__in", ("ITEM", "LOT", "QUANTITY"))),
                        name="stock_hold_target_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("location__isnull", True), ("scope", "AGENCY")),
                            models.Q(("location__isnull", False), ("scope", "LOCATION")),
                            _connector="OR",
                        ),
                        name="stock_hold_scope_location",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("balance__isnull", True),
                                ("expiry__isnull", True),
                                ("lot", ""),
                                ("quantity__isnull", True),
                                ("target_kind", "ITEM"),
                            ),
                            models.Q(
                                ("balance__isnull", True),
                                ("expiry__isnull", True),
                                ("quantity__isnull", True),
                                ("target_kind", "LOT"),
                            ),
                            models.Q(
                                ("balance__isnull", False),
                                ("quantity__isnull", False),
                                ("target_kind", "QUANTITY"),
                            ),
                            _connector="OR",
                        ),
                        name="stock_hold_target_fields",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("quantity__isnull", True), ("quantity__gte", 1), _connector="OR"
                        ),
                        name="stock_hold_quantity_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")),
                        name="stock_hold_reason_required",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="StockHoldEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "hold",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.stockhold",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("quantity", models.BigIntegerField(null=True)),
                ("reason", models.TextField(blank=True, default="")),
                (
                    "restores_event",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="restorations",
                        to="cya_inventory.stockholdevent",
                    ),
                ),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "stock_hold_event",
                "indexes": [
                    models.Index(
                        fields=["organization", "hold", "sequence"], name="stock_hold_evt_order"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="stock_hold_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("hold", "sequence"), name="stock_hold_evt_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("hold", "command", "event_type"), name="stock_hold_evt_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="stock_hold_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                ("PLACED", "RELEASED", "DISPOSED", "RESTORED", "UNRESTORED"),
                            )
                        ),
                        name="stock_hold_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("quantity__isnull", True), ("quantity__gte", 1), _connector="OR"
                        ),
                        name="stock_hold_evt_quantity_min",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="StockThreshold",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("scope", models.CharField(db_collation="ascii_bin", max_length=8)),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "threshold_key",
                    models.GeneratedField(
                        db_persist=True,
                        expression=django.db.models.functions.text.Concat(
                            models.F("scope"),
                            models.Value(":"),
                            django.db.models.functions.comparison.Coalesce(
                                django.db.models.functions.text.RTrim(
                                    models.F("location"),
                                    output_field=models.CharField(
                                        db_collation="ascii_bin", max_length=128
                                    ),
                                ),
                                models.Value("-"),
                                output_field=models.CharField(
                                    db_collation="ascii_bin", max_length=128
                                ),
                            ),
                            models.Value(":"),
                            django.db.models.functions.text.RTrim(
                                models.F("item"),
                                output_field=models.CharField(
                                    db_collation="ascii_bin", max_length=128
                                ),
                            ),
                            models.Value(":"),
                            django.db.models.functions.comparison.Coalesce(
                                django.db.models.functions.text.RTrim(
                                    models.F("variant"),
                                    output_field=models.CharField(
                                        db_collation="ascii_bin", max_length=128
                                    ),
                                ),
                                models.Value("-"),
                                output_field=models.CharField(
                                    db_collation="ascii_bin", max_length=128
                                ),
                            ),
                            output_field=models.CharField(db_collation="ascii_bin", max_length=128),
                        ),
                        output_field=models.CharField(db_collation="ascii_bin", max_length=128),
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "stock_threshold",
                "indexes": [
                    models.Index(
                        fields=["organization", "item", "variant"], name="stock_threshold_item"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="stock_threshold_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "threshold_key"), name="stock_threshold_key"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("scope__in", ("DIRECT", "SUBTREE", "AGENCY"))),
                        name="stock_threshold_scope",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("location__isnull", True), ("scope", "AGENCY")),
                            models.Q(
                                ("location__isnull", False), ("scope__in", ("DIRECT", "SUBTREE"))
                            ),
                            _connector="OR",
                        ),
                        name="stock_threshold_scope_location",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="StockThresholdEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "threshold",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.stockthreshold",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=8)),
                ("minimum", models.BigIntegerField(null=True)),
                ("target", models.BigIntegerField(null=True)),
                ("maximum", models.BigIntegerField(null=True)),
                ("reason", models.TextField(blank=True, default="")),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "stock_threshold_event",
                "indexes": [
                    models.Index(
                        fields=["organization", "threshold", "sequence"],
                        name="stock_threshold_evt_order",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="stock_threshold_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("threshold", "sequence"), name="stock_threshold_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="stock_threshold_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("SET", "CLEARED"))),
                        name="stock_threshold_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("minimum__isnull", True), ("minimum__gte", 0), _connector="OR"
                            ),
                            models.Q(("target__isnull", True), ("target__gte", 0), _connector="OR"),
                            models.Q(
                                ("maximum__isnull", True), ("maximum__gte", 0), _connector="OR"
                            ),
                        ),
                        name="stock_threshold_evt_levels_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("minimum__isnull", True),
                                ("target__isnull", True),
                                ("minimum__lte", models.F("target")),
                                _connector="OR",
                            ),
                            models.Q(
                                ("target__isnull", True),
                                ("maximum__isnull", True),
                                ("target__lte", models.F("maximum")),
                                _connector="OR",
                            ),
                            models.Q(
                                ("minimum__isnull", True),
                                ("maximum__isnull", True),
                                ("minimum__lte", models.F("maximum")),
                                _connector="OR",
                            ),
                        ),
                        name="stock_threshold_evt_levels_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type", "SET"),
                                models.Q(
                                    ("minimum__isnull", False),
                                    ("target__isnull", False),
                                    ("maximum__isnull", False),
                                    _connector="OR",
                                ),
                            ),
                            models.Q(
                                ("event_type", "CLEARED"),
                                ("maximum__isnull", True),
                                ("minimum__isnull", True),
                                ("target__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="stock_threshold_evt_levels_set",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditSchedule",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "home_location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "category",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                (
                    "vehicle_text",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=200
                    ),
                ),
                (
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "responsible",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                ("title", models.CharField(blank=True, default="", max_length=200)),
                ("interval_unit", models.CharField(max_length=6)),
                ("interval_count", models.PositiveIntegerField()),
                ("anchor_on", models.DateField()),
                ("active", models.BooleanField(default=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_audit_schedule",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_sched_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("category", ""), _negated=True),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("location__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                ),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("custodian__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("responsible__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_sched_scope_one",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("vehicle_id__isnull", True), ("vehicle_text", ""), _connector="OR"
                        ),
                        name="prop_audit_sched_scope_vehicle",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("interval_unit__in", ("DAYS", "WEEKS", "MONTHS"))),
                        name="prop_audit_sched_unit",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("interval_count__gte", 1), ("interval_count__lte", 365)
                        ),
                        name="prop_audit_sched_count",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="prop_audit_sched_revision"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditScheduleEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "schedule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyauditschedule",
                    ),
                ),
                (
                    "command",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveIntegerField()),
                ("event_type", models.CharField(max_length=7)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_audit_schedule_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_sched_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("schedule", "sequence"), name="prop_audit_sched_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("SET", "STOPPED"))),
                        name="prop_audit_sched_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAudit",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "schedule",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="audits",
                        to="cya_inventory.propertyauditschedule",
                    ),
                ),
                ("due_on", models.DateField(null=True)),
                (
                    "home_location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "category",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                (
                    "vehicle_text",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=200
                    ),
                ),
                (
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "responsible",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                ("title", models.CharField(blank=True, default="", max_length=200)),
                ("status", models.CharField(default="OPEN", max_length=10)),
                (
                    "opened_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("opened_at", models.DateTimeField()),
                (
                    "finished_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("finished_at", models.DateTimeField(null=True)),
                (
                    "cancelled_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("cancelled_at", models.DateTimeField(null=True)),
                ("cancel_reason", models.TextField(blank=True, default="")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_audit",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "opened_at"], name="prop_audit_status_at"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("category", ""), _negated=True),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("location__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                ),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(("custodian__isnull", False), _negated=True),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("custodian__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("responsible__isnull", False), _negated=True),
                            ),
                            models.Q(
                                models.Q(("responsible__isnull", False)),
                                models.Q(("category", "")),
                                models.Q(("location__isnull", False), _negated=True),
                                models.Q(
                                    ("vehicle_id__isnull", False),
                                    models.Q(("vehicle_text", ""), _negated=True),
                                    _connector="OR",
                                    _negated=True,
                                ),
                                models.Q(("custodian__isnull", False), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_scope_one",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("vehicle_id__isnull", True), ("vehicle_text", ""), _connector="OR"
                        ),
                        name="prop_audit_scope_vehicle",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("status__in", ("OPEN", "FINISHED", "CANCELLED", "RECONCILED"))
                        ),
                        name="prop_audit_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("schedule__isnull", False), ("due_on__isnull", True), _connector="OR"
                        ),
                        name="prop_audit_due_schedule",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("cancel_reason", ""),
                                ("cancelled_at__isnull", True),
                                ("cancelled_by__isnull", True),
                                ("finished_at__isnull", True),
                                ("finished_by__isnull", True),
                                ("status", "OPEN"),
                            ),
                            models.Q(
                                ("cancel_reason", ""),
                                ("cancelled_at__isnull", True),
                                ("cancelled_by__isnull", True),
                                ("finished_at__isnull", False),
                                ("finished_by__isnull", False),
                                ("status__in", ("FINISHED", "RECONCILED")),
                            ),
                            models.Q(
                                ("cancel_reason__regex", "\\S"),
                                ("cancelled_at__isnull", False),
                                ("cancelled_by__isnull", False),
                                ("finished_at__isnull", True),
                                ("finished_by__isnull", True),
                                ("status", "CANCELLED"),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_closing",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="prop_audit_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditExpected",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "audit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="expected",
                        to="cya_inventory.propertyaudit",
                    ),
                ),
                ("entry_number", models.PositiveIntegerField()),
                (
                    "asset",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                (
                    "assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyassignment",
                    ),
                ),
                (
                    "home_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "responsible",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                (
                    "vehicle_text",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=200
                    ),
                ),
                (
                    "open_assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyassignment",
                    ),
                ),
                ("outstanding_quantity", models.BigIntegerField(null=True)),
            ],
            options={
                "db_table": "property_audit_expected",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_exp_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("audit", "entry_number"), name="prop_audit_exp_number"
                    ),
                    models.UniqueConstraint(fields=("audit", "asset"), name="prop_audit_exp_asset"),
                    models.UniqueConstraint(
                        fields=("audit", "assignment"), name="prop_audit_exp_assignment"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("asset__isnull", False),
                                ("assignment__isnull", True),
                                ("outstanding_quantity__isnull", True),
                            ),
                            models.Q(
                                ("asset__isnull", True),
                                ("assignment__isnull", False),
                                ("open_assignment__isnull", True),
                                ("outstanding_quantity__gt", 0),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_exp_subject",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("entry_number__gte", 1)),
                        name="prop_audit_exp_number_min",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditFinding",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "audit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="findings",
                        to="cya_inventory.propertyaudit",
                    ),
                ),
                ("finding_number", models.PositiveIntegerField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                (
                    "expected",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="findings",
                        to="cya_inventory.propertyauditexpected",
                    ),
                ),
                (
                    "asset",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyasset",
                    ),
                ),
                (
                    "assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyassignment",
                    ),
                ),
                (
                    "home_location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("kind", models.CharField(max_length=16)),
                ("counted_quantity", models.BigIntegerField(null=True)),
                (
                    "found_location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "found_recipient",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
                    ),
                ),
                (
                    "found_vehicle_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("damaged", models.BooleanField(default=False)),
                ("note", models.TextField(blank=True, default="")),
                (
                    "condition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertycondition",
                    ),
                ),
                (
                    "condition_event",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="audit_finding",
                        to="cya_inventory.propertyassetevent",
                    ),
                ),
                (
                    "replaces",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replaced_by",
                        to="cya_inventory.propertyauditfinding",
                    ),
                ),
            ],
            options={
                "db_table": "property_audit_finding",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_fnd_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("audit", "finding_number"), name="prop_audit_fnd_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "kind__in",
                                (
                                    "FOUND_OK",
                                    "UNEXPECTED",
                                    "DAMAGED",
                                    "WRONG_ASSIGNMENT",
                                    "QUANTITY_SHORT",
                                    "QUANTITY_OVER",
                                    "MISSING",
                                ),
                            )
                        ),
                        name="prop_audit_fnd_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("asset__isnull", False),
                                ("assignment__isnull", True),
                                ("counted_quantity__isnull", True),
                                models.Q(
                                    ("kind__in", ("QUANTITY_SHORT", "QUANTITY_OVER")), _negated=True
                                ),
                            ),
                            models.Q(
                                ("asset__isnull", True),
                                ("assignment__isnull", False),
                                ("condition__isnull", True),
                                models.Q(
                                    models.Q(
                                        ("counted_quantity__isnull", True), ("kind", "MISSING")
                                    ),
                                    ("counted_quantity__gte", 0),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_fnd_subject",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "UNEXPECTED"), ("expected__isnull", True)),
                            models.Q(
                                models.Q(("kind", "UNEXPECTED"), _negated=True),
                                ("expected__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_fnd_expected",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "MISSING"), _negated=True),
                            models.Q(
                                ("condition__isnull", True),
                                ("damaged", False),
                                ("found_location__isnull", True),
                                ("found_recipient__isnull", True),
                                ("found_vehicle_id__isnull", True),
                                ("replaces__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_fnd_missing",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("condition_event__isnull", True),
                            ("condition__isnull", False),
                            _connector="OR",
                        ),
                        name="prop_audit_fnd_condition",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("found_recipient__isnull", True),
                            ("found_vehicle_id__isnull", True),
                            _connector="OR",
                        ),
                        name="prop_audit_fnd_holder",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryDiscrepancy",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("kind", models.CharField(max_length=20)),
                ("status", models.CharField(default="OPEN", max_length=13)),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                ("quantity", models.BigIntegerField(null=True)),
                ("summary", models.CharField(max_length=200)),
                (
                    "source_transaction",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                (
                    "source_count_line",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="discrepancies",
                        to="cya_inventory.inventorycountline",
                    ),
                ),
                (
                    "source_audit_finding",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="discrepancies",
                        to="cya_inventory.propertyauditfinding",
                    ),
                ),
                (
                    "assignee",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("dismissal_reason", models.TextField(blank=True, default="")),
                ("opened_at", models.DateTimeField()),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "inventory_discrepancy",
                "indexes": [
                    models.Index(
                        fields=["organization", "status", "opened_at"],
                        name="inv_discrepancy_status_at",
                    ),
                    models.Index(fields=["location", "status"], name="inv_discrepancy_location"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_discrepancy_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "kind__in",
                                (
                                    "OVERDRAW",
                                    "TRANSFER_SHORT",
                                    "COUNT_DIFFERENCE",
                                    "REVERSAL_IMPOSSIBLE",
                                    "PROPERTY_FINDING",
                                ),
                            )
                        ),
                        name="inv_discrepancy_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("status__in", ("OPEN", "INVESTIGATING", "RESOLVED", "DISMISSED"))
                        ),
                        name="inv_discrepancy_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("variant__isnull", True), ("item__isnull", False), _connector="OR"
                        ),
                        name="inv_discrepancy_variant_item",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("quantity__isnull", True), ("quantity__gt", 0), _connector="OR"
                        ),
                        name="inv_discrepancy_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("summary__regex", "\\S")),
                        name="inv_discrepancy_summary",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("status", "DISMISSED"), ("dismissal_reason__regex", "\\S")),
                            models.Q(
                                models.Q(("status", "DISMISSED"), _negated=True),
                                ("dismissal_reason", ""),
                            ),
                            _connector="OR",
                        ),
                        name="inv_discrepancy_dismissal",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_discrepancy_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("source_transaction__isnull", True),
                            ("source_count_line__isnull", True),
                            _connector="OR",
                        ),
                        name="inv_discrepancy_one_source",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("kind", "PROPERTY_FINDING"),
                                ("source_audit_finding__isnull", False),
                                ("source_count_line__isnull", True),
                                ("source_transaction__isnull", True),
                            ),
                            models.Q(
                                models.Q(("kind", "PROPERTY_FINDING"), _negated=True),
                                ("source_audit_finding__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_discrepancy_audit_source",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("kind", "COUNT_DIFFERENCE"), ("source_count_line__isnull", False)
                            ),
                            models.Q(
                                models.Q(("kind", "COUNT_DIFFERENCE"), _negated=True),
                                ("source_count_line__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_discrepancy_count_source",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="InventoryDiscrepancyEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "discrepancy",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.inventorydiscrepancy",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=17)),
                ("status", models.CharField(max_length=13)),
                (
                    "assignee",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("note", models.TextField(blank=True, default="")),
                (
                    "correction_transaction",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_discrepancy_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_disc_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("discrepancy", "sequence"), name="inv_disc_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="inv_disc_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "OPENED",
                                    "STATUS_CHANGED",
                                    "ASSIGNED",
                                    "NOTE_ADDED",
                                    "CORRECTION_LINKED",
                                ),
                            )
                        ),
                        name="inv_disc_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("status__in", ("OPEN", "INVESTIGATING", "RESOLVED", "DISMISSED"))
                        ),
                        name="inv_disc_evt_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "NOTE_ADDED"), _negated=True),
                            ("note__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="inv_disc_evt_note",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type", "CORRECTION_LINKED"),
                                ("correction_transaction__isnull", False),
                            ),
                            models.Q(
                                models.Q(("event_type", "CORRECTION_LINKED"), _negated=True),
                                ("correction_transaction__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_disc_evt_correction",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryWithdrawalLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "withdrawal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventorywithdrawal",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("quantity", models.PositiveIntegerField()),
                ("base_quantity", models.BigIntegerField()),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                ("physical_override", models.BooleanField(default=False)),
                ("removed", models.BigIntegerField(null=True)),
                ("overdrawn", models.BigIntegerField(null=True)),
                (
                    "overdraw_discrepancy",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydiscrepancy",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_withdrawal_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_withdrawal_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("withdrawal", "line_number"), name="inv_withdrawal_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)),
                        name="inv_withdrawal_line_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("base_quantity__gte", 1), ("quantity__gte", 1)),
                        name="inv_withdrawal_line_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("overdrawn__isnull", True), ("removed__isnull", True)),
                            models.Q(
                                (
                                    "base_quantity",
                                    django.db.models.expressions.CombinedExpression(
                                        models.F("removed"), "+", models.F("overdrawn")
                                    ),
                                ),
                                ("overdrawn__gte", 0),
                                ("removed__gte", 0),
                            ),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_line_posted",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("overdraw_discrepancy__isnull", False), ("overdrawn__gt", 0)),
                            models.Q(
                                models.Q(("overdrawn__gt", 0), _negated=True),
                                ("overdraw_discrepancy__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_line_overdraw",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryWithdrawalPick",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="picks",
                        to="cya_inventory.inventorywithdrawalline",
                    ),
                ),
                ("pick_number", models.PositiveIntegerField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.stockbalance",
                    ),
                ),
                ("quantity", models.BigIntegerField()),
                ("removed", models.BigIntegerField(null=True)),
            ],
            options={
                "db_table": "inventory_withdrawal_pick",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_withdrawal_pick_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "pick_number"), name="inv_withdrawal_pick_number"
                    ),
                    models.UniqueConstraint(
                        fields=("line", "balance"), name="inv_withdrawal_pick_group"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("pick_number__gte", 1)),
                        name="inv_withdrawal_pick_num_min",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)),
                        name="inv_withdrawal_pick_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("removed__isnull", True),
                            models.Q(("removed__gte", 0), ("removed__lte", models.F("quantity"))),
                            _connector="OR",
                        ),
                        name="inv_withdrawal_pick_removed",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryCountLineResult",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "reconciliation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="results",
                        to="cya_inventory.inventorycountreconciliation",
                    ),
                ),
                (
                    "count",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorycount",
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="results",
                        to="cya_inventory.inventorycountline",
                    ),
                ),
                ("expected_quantity", models.BigIntegerField()),
                ("difference", models.BigIntegerField()),
                (
                    "discrepancy",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydiscrepancy",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_count_line_result",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_count_res_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("reconciliation", "line"), name="inv_count_res_line_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("discrepancy__isnull", True),
                            models.Q(("difference", 0), _negated=True),
                            _connector="OR",
                        ),
                        name="inv_count_res_discrepancy",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryTransferShortfall",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "transfer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="shortfalls",
                        to="cya_inventory.inventorytransfer",
                    ),
                ),
                (
                    "pick",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="shortfall",
                        to="cya_inventory.inventorytransferpick",
                    ),
                ),
                ("quantity", models.BigIntegerField()),
                (
                    "ledger_line",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgerline",
                    ),
                ),
                (
                    "discrepancy",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inventorydiscrepancy",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_transfer_shortfall",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_transfer_short_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("quantity__gte", 1)), name="inv_transfer_short_quantity"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryReturnLine",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "inventory_return",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="cya_inventory.inventoryreturn",
                    ),
                ),
                ("line_number", models.PositiveIntegerField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogitem",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.catalogvariant",
                    ),
                ),
                (
                    "unit_conversion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.unitconversion",
                    ),
                ),
                ("quantity", models.PositiveIntegerField()),
                ("base_quantity", models.BigIntegerField()),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "lot",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", default="", max_length=100
                    ),
                ),
                ("expiry", models.DateField(null=True)),
                (
                    "withdrawal_line",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="cya_inventory.inventorywithdrawalline",
                    ),
                ),
                (
                    "withdrawal_pick",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="cya_inventory.inventorywithdrawalpick",
                    ),
                ),
                (
                    "ledger_line",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgerline",
                    ),
                ),
                (
                    "transfer_shortfall",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="cya_inventory.inventorytransfershortfall",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_return_line",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_return_line_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("inventory_return", "line_number"), name="inv_return_line_number"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("line_number__gte", 1)), name="inv_return_line_num_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("base_quantity__gte", 1), ("quantity__gte", 1)),
                        name="inv_return_line_quantity",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("withdrawal_pick__isnull", True),
                            ("withdrawal_line__isnull", False),
                            _connector="OR",
                        ),
                        name="inv_return_line_pick_line",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("withdrawal_line__isnull", True),
                            ("transfer_shortfall__isnull", True),
                            _connector="OR",
                        ),
                        name="inv_return_line_one_source",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditResolution",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "audit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyaudit",
                    ),
                ),
                (
                    "finding",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="resolution",
                        to="cya_inventory.propertyauditfinding",
                    ),
                ),
                ("outcome", models.CharField(max_length=17)),
                ("reason", models.TextField(blank=True, default="")),
                (
                    "asset_event",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyassetevent",
                    ),
                ),
                (
                    "assignment_event",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyassignmentevent",
                    ),
                ),
                (
                    "incident",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.propertyincident",
                    ),
                ),
                (
                    "command",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_audit_resolution",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_res_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("outcome__in", ("CONFIRMED_RECORD", "RECORDS_CORRECTED", "NO_ACTION"))
                        ),
                        name="prop_audit_res_outcome",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("asset_event__isnull", False),
                                ("assignment_event__isnull", True),
                                ("incident__isnull", True),
                                ("outcome", "RECORDS_CORRECTED"),
                            ),
                            models.Q(
                                ("asset_event__isnull", True),
                                ("assignment_event__isnull", False),
                                ("incident__isnull", True),
                                ("outcome", "RECORDS_CORRECTED"),
                            ),
                            models.Q(
                                ("asset_event__isnull", True),
                                ("assignment_event__isnull", True),
                                ("incident__isnull", False),
                                ("outcome", "RECORDS_CORRECTED"),
                            ),
                            models.Q(
                                ("outcome__in", ("CONFIRMED_RECORD", "NO_ACTION")),
                                ("asset_event__isnull", True),
                                ("assignment_event__isnull", True),
                                ("incident__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="prop_audit_res_link",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("outcome", "NO_ACTION"), _negated=True),
                            ("reason__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="prop_audit_res_reason",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PropertyAuditEvent",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "audit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyaudit",
                    ),
                ),
                (
                    "command",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveIntegerField()),
                ("event_type", models.CharField(max_length=18)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_audit_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="prop_audit_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("audit", "sequence"), name="prop_audit_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "OPENED",
                                    "FINDINGS_RECORDED",
                                    "FINISHED",
                                    "CANCELLED",
                                    "FINDING_RECONCILED",
                                ),
                            )
                        ),
                        name="prop_audit_evt_type",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="InventoryImportRecord",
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
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("kind", models.CharField(max_length=32)),
                ("key", models.TextField()),
                ("key_digest", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("payload_digest", models.CharField(db_collation="ascii_bin", max_length=64)),
                (
                    "public_payload_digest",
                    models.CharField(
                        db_collation="ascii_bin",
                        default="0000000000000000000000000000000000000000000000000000000000000000",
                        max_length=64,
                    ),
                ),
                ("target_type", models.CharField(max_length=40)),
                (
                    "target_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "ledger_transaction",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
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
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_import_record",
                "indexes": [
                    models.Index(
                        fields=["organization", "target_type", "target_id"],
                        name="inv_import_record_target",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="inv_import_record_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "kind", "key_digest"), name="inv_import_record_key"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "kind__in",
                                (
                                    "catalog",
                                    "variants",
                                    "locations",
                                    "suppliers",
                                    "units",
                                    "barcodes",
                                    "opening_balances",
                                    "thresholds",
                                    "receipts",
                                    "counts",
                                    "supplier_prices",
                                ),
                            )
                        ),
                        name="inv_import_record_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("key_digest__regex", "^[0-9a-f]{64}$")),
                        name="inv_import_record_key_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("payload_digest__regex", "^[0-9a-f]{64}$")),
                        name="inv_import_record_payload",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("public_payload_digest__regex", "^[0-9a-f]{64}$")),
                        name="inv_import_record_public_payload",
                    ),
                ],
            },
        ),
        migrations.AddField(
            model_name="storagelocation",
            name="transfer",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.inventorytransfer",
            ),
        ),
        migrations.AddConstraint(
            model_name="storagelocation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("kind", "IN_TRANSIT"), ("transfer__isnull", False)),
                    models.Q(
                        models.Q(("kind", "IN_TRANSIT"), _negated=True), ("transfer__isnull", True)
                    ),
                    _connector="OR",
                ),
                name="storage_loc_transit_transfer",
            ),
        ),
    ]
