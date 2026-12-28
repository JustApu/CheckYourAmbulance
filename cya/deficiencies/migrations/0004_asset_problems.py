"""A problem is about a vehicle or about an asset: columns and row rules (SPEC EQC-11, #836)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

ID_TYPE = "char(36) CHARACTER SET ascii COLLATE ascii_bin"
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
TABLES = {
    "check_suspension": "checksusp",
    "deficiency": "def",
    "deficiency_affected_item": "defaffect",
    "deficiency_scope_expansion": "defexp",
    "verification_scope_row": "verscope",
}
COLUMNS = ("asset_id", "asset_item_id", "asset_item_version_id")


def _nullable(table, column, state):
    """AlterField would write the column without its collation, which its keys need."""
    return migrations.RunSQL(
        sql=f"ALTER TABLE `{table}` MODIFY `{column}` {ID_TYPE} NULL",
        reverse_sql=f"ALTER TABLE `{table}` MODIFY `{column}` {ID_TYPE} NOT NULL",
        state_operations=[state],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_deficiencies", "0003_maintenance_file_purge_delivery"),
        ("cya_kits", "0004_kit_movement"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="checksuspension",
            name="checksusp_content_source",
        ),
        migrations.RemoveConstraint(
            model_name="deficiencyaffecteditem",
            name="defaffect_content_source",
        ),
        migrations.RemoveConstraint(
            model_name="deficiencyscopeexpansion",
            name="defexp_content_source",
        ),
        migrations.RemoveConstraint(
            model_name="verificationscoperow",
            name="verscope_content_source",
        ),
        migrations.AddField(
            model_name="checksuspension",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checksuspension",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checksuspension",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiency",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiency",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiency",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyaffecteditem",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyaffecteditem",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyaffecteditem",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyscopeexpansion",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyscopeexpansion",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="deficiencyscopeexpansion",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="verificationscoperow",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="verificationscoperow",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="verificationscoperow",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        _nullable(
            "check_suspension",
            "item_id",
            migrations.AlterField(
                model_name="checksuspension",
                name="item",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.item",
                ),
            ),
        ),
        _nullable(
            "check_suspension",
            "vehicle_id",
            migrations.AlterField(
                model_name="checksuspension",
                name="vehicle",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.vehicle",
                ),
            ),
        ),
        _nullable(
            "deficiency",
            "vehicle_id",
            migrations.AlterField(
                model_name="deficiency",
                name="vehicle",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.vehicle",
                ),
            ),
        ),
        _nullable(
            "deficiency_affected_item",
            "item_id",
            migrations.AlterField(
                model_name="deficiencyaffecteditem",
                name="item",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.item",
                ),
            ),
        ),
        _nullable(
            "deficiency_scope_expansion",
            "item_id",
            migrations.AlterField(
                model_name="deficiencyscopeexpansion",
                name="item",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.item",
                ),
            ),
        ),
        _nullable(
            "verification_scope_row",
            "item_id",
            migrations.AlterField(
                model_name="verificationscoperow",
                name="item",
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to="cya_checklists.item",
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="checksuspension",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("definition__isnull", False),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", False),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    ("asset_id__isnull", False),
                    _connector="OR",
                ),
                name="checksusp_content_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="checksuspension",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("item__isnull", False),
                        ("vehicle__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("definition__isnull", True),
                        ("item__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", True),
                        ("kit_requirement__isnull", True),
                        ("vehicle__isnull", True),
                        ("instance_key", "00000000-0000-0000-0000-000000000000"),
                    ),
                    _connector="OR",
                ),
                name="checksusp_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="checksuspension",
            constraint=models.UniqueConstraint(
                fields=("deficiency_event", "asset_item_id"), name="checksusp_event_asset_item"
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiency",
            constraint=models.UniqueConstraint(
                fields=("organization", "id", "asset_id"), name="deficiency_org_id_asset"
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiency",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("vehicle__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("compartment__isnull", True),
                        ("item__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit__isnull", True),
                        ("vehicle__isnull", True),
                        models.Q(
                            models.Q(
                                ("asset_item_id__isnull", True),
                                ("asset_item_version_id__isnull", True),
                            ),
                            models.Q(
                                ("asset_item_id__isnull", False),
                                ("asset_item_version_id__isnull", False),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="deficiency_one_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyaffecteditem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("definition__isnull", False),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", False),
                    ),
                    ("asset_id__isnull", False),
                    _connector="OR",
                ),
                name="defaffect_content_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyaffecteditem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("item__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("definition__isnull", True),
                        ("item__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="defaffect_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyaffecteditem",
            constraint=models.UniqueConstraint(
                fields=("deficiency", "asset_item_id"), name="defaffect_asset_item"
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyscopeexpansion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("definition__isnull", False),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", False),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    ("asset_id__isnull", False),
                    _connector="OR",
                ),
                name="defexp_content_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyscopeexpansion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("item__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("definition__isnull", True),
                        ("item__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", True),
                        ("kit_requirement__isnull", True),
                        ("instance_key", "00000000-0000-0000-0000-000000000000"),
                    ),
                    _connector="OR",
                ),
                name="defexpansion_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="deficiencyscopeexpansion",
            constraint=models.UniqueConstraint(
                fields=("event", "asset_item_id"), name="defexpansion_event_asset_item"
            ),
        ),
        migrations.AddConstraint(
            model_name="verificationscoperow",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("definition__isnull", False),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", False),
                    ),
                    models.Q(
                        ("definition__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", False),
                        ("kit_requirement__isnull", True),
                    ),
                    ("asset_id__isnull", False),
                    _connector="OR",
                ),
                name="verscope_content_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="verificationscoperow",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("item__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("definition__isnull", True),
                        ("item__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_instance__isnull", True),
                        ("kit_requirement__isnull", True),
                        ("instance_key", "00000000-0000-0000-0000-000000000000"),
                    ),
                    _connector="OR",
                ),
                name="verscope_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="verificationscoperow",
            constraint=models.UniqueConstraint(
                fields=("deficiency", "scope_revision", "asset_item_id"),
                name="verscope_revision_asset_item",
            ),
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{prefix}_{column}_uuid` "
                f"CHECK (cast(`{column}` as char charset binary) regexp {UUID})"
                for table, prefix in TABLES.items()
                for column in COLUMNS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{prefix}_{column}_uuid`"
                for table, prefix in TABLES.items()
                for column in COLUMNS
            ],
        ),
    ]
