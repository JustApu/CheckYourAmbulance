# Generated for issue #611 in the form makemigrations writes; reviewed by hand.

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0004_expiry_warning_setting"),
        ("cya_inventory", "0023_receipt_rules"),
    ]

    operations = [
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
                ("asset_tag", models.CharField(max_length=64)),
                ("serial_number", models.CharField(blank=True, default="", max_length=100)),
                ("make", models.CharField(blank=True, default="", max_length=100)),
                ("model_name", models.CharField(blank=True, default="", max_length=100)),
                (
                    "barcode",
                    models.CharField(db_collation="ascii_bin", max_length=128, null=True),
                ),
                (
                    "acquisition_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                ("acquired_on", models.DateField(null=True)),
                ("condition", models.CharField(blank=True, default="", max_length=100)),
                ("status", models.CharField(default="IN_SERVICE", max_length=20)),
                ("revision", models.PositiveIntegerField(default=1)),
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
                        related_name="assets",
                        to="cya_inventory.catalogitem",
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
                        related_name="attached",
                        to="cya_inventory.propertyasset",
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
                    "variant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assets",
                        to="cya_inventory.catalogvariant",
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
            ],
            options={
                "db_table": "property_asset",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=24)),
                ("status", models.CharField(max_length=20)),
                (
                    "acquisition_cost",
                    models.DecimalField(decimal_places=4, max_digits=14, null=True),
                ),
                ("snapshot", models.JSONField()),
                ("reason", models.TextField(blank=True, default="")),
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
                    "custodian",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.recipient",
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
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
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
                        to="cya_inventory.propertyasset",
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
            ],
            options={
                "db_table": "property_asset_event",
            },
        ),
        migrations.AddIndex(
            model_name="propertyasset",
            index=models.Index(
                fields=["organization", "serial_number"], name="property_asset_serial"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_asset_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.UniqueConstraint(
                fields=("organization", "asset_tag"), name="property_asset_tag"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.UniqueConstraint(
                fields=("organization", "barcode"), name="property_asset_barcode"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(("asset_tag__regex", "\\S")), name="property_asset_tag_text"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("barcode__isnull", True), ("barcode__regex", "^[!-~]+$"), _connector="OR"
                ),
                name="property_asset_barcode_code",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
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
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("acquisition_cost__isnull", True),
                    ("acquisition_cost__gte", 0),
                    _connector="OR",
                ),
                name="property_asset_cost",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("status", "PERMANENTLY_ISSUED"), _negated=True),
                    ("custodian__isnull", False),
                    _connector="OR",
                ),
                name="property_asset_permanent_custodian",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(("parent", models.F("id")), _negated=True),
                name="property_asset_not_own_parent",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="property_asset_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_asset_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.UniqueConstraint(
                fields=("asset", "sequence"), name="property_asset_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.UniqueConstraint(
                fields=("command",), name="property_asset_evt_command"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="property_asset_evt_seq_min"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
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
                        ),
                    )
                ),
                name="property_asset_evt_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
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
        ),
    ]
