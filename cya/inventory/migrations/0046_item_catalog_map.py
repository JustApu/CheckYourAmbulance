"""Inspection item to equivalent catalog item mappings: append-only revisions (SPEC 10.16 INT-1,
INT-2, §18 ``inspection_item_catalog_map``; issue #610). The database rules are 0040.

Renumbering note (#610): first written as placeholder 0035, then 0039 after 0038_transfer_rules;
renumbered to 0046 to follow 0045_property_quantity_rules (#613), after main's dispositions
(#594) and document creator rules (#684), with 0047_item_catalog_map_rules.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_inventory", "0045_property_quantity_rules"),
    ]

    operations = [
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
                ("variant_key", models.CharField(blank=True, default="", max_length=36)),
                ("effect", models.CharField(max_length=8)),
                ("revision", models.PositiveIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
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
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "inspection_item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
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
                    "prior_map",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.inspectionitemcatalogmap",
                    ),
                ),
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
                            "inspection_item",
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
            },
        ),
    ]
