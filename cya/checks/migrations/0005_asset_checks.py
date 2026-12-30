"""A check is about a vehicle's item or an asset's item: columns and rules (SPEC EQC-1, #837).

What reads the asset or its checklist is in cya_module_links 0011: those tables belong to other
modules. The trigger on check_event keeps its text: only the author corrects a check and only an
Administrator invalidates one, for both kinds (MAZ-6).
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.checks.migrations.0003_database_rules")
NAME = "cya_check_record_bi"
ID_TYPE = "char(36) CHARACTER SET ascii COLLATE ascii_bin"
IDS = (
    "asset_id",
    "asset_item_id",
    "asset_item_version_id",
    "place_location_id",
    "place_vehicle_id",
)
# What a check of an asset keeps through its corrections, a name to the letter.
PINNED = (*IDS, "place_kind", "place_name")
_CONTENT = (
    "IF NEW.item_def_id IS NOT NULL THEN\nIF NOT EXISTS (SELECT 1 FROM checklist_item_def d "
    "WHERE d.id=NEW.item_def_id\n"
)
_KIT = (
    "IF NEW.item_def_id IS NOT NULL THEN\nIF NEW.kit_id IS NULL AND EXISTS "
    "(SELECT 1 FROM checklist_item_def d\n"
)
_SAME_ITEM = "AND b.vehicle_id=NEW.vehicle_id\n AND b.item_id=NEW.item_id AND"


def _asset_first(start):
    """An asset's item has no content source of a vehicle's checklist, so nothing is asked here."""
    return (start, "IF NEW.asset_id IS NOT NULL THEN BEGIN END;\nELSE" + start, 1)


def _changed(*places):
    text = RULES.TRIGGERS[NAME]
    for old, new, times in places:
        if text.count(old) != times:
            raise RuntimeError(f"{NAME}: expected {times} of {old!r}")
        text = text.replace(old, new)
    return text


CHANGED = _changed(
    _asset_first(_CONTENT),
    _asset_first(_KIT),
    (
        "AND s.vehicle_id=NEW.vehicle_id\n AND s.checklist_version_id=NEW.checklist_version_id)",
        "AND s.vehicle_id<=>NEW.vehicle_id\n"
        " AND s.checklist_version_id<=>NEW.checklist_version_id AND s.asset_id<=>NEW.asset_id\n"
        " AND s.equipment_version_id<=>NEW.asset_item_version_id)",
        1,
    ),
    # The basis and the acknowledged check: the same item, also from another version (EQC-5).
    (
        _SAME_ITEM,
        "AND b.vehicle_id<=>NEW.vehicle_id\n AND b.asset_id<=>NEW.asset_id"
        " AND b.asset_item_id<=>NEW.asset_item_id\n AND b.item_id<=>NEW.item_id AND",
        2,
    ),
    (
        " AND p.vehicle_id=NEW.vehicle_id AND p.item_id=NEW.item_id\n",
        " AND p.vehicle_id<=>NEW.vehicle_id AND p.item_id<=>NEW.item_id\n"
        + "".join(f" AND BINARY p.{column}<=>BINARY NEW.{column}\n" for column in PINNED),
        1,
    ),
    (
        "AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id)",
        "AND d.organization_id=NEW.organization_id AND d.vehicle_id<=>NEW.vehicle_id\n"
        "  AND d.asset_id<=>NEW.asset_id)",
        1,
    ),
    (
        "  AND s.item_id=NEW.item_id AND (",
        "  AND s.item_id<=>NEW.item_id AND s.asset_item_id<=>NEW.asset_item_id AND (",
        1,
    ),
)


def _nullable(column, target):
    """AlterField would write the column without its collation, which its keys need."""
    return migrations.RunSQL(
        sql=f"ALTER TABLE `check_record` MODIFY `{column}_id` {ID_TYPE} NULL",
        reverse_sql=f"ALTER TABLE `check_record` MODIFY `{column}_id` {ID_TYPE} NOT NULL",
        state_operations=[
            migrations.AlterField(
                model_name="checkrecord",
                name=column,
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to=target,
                ),
            )
        ],
    )


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while a check is about an asset."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `check_record` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_checks while a check is about an asset (issue #837)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_checks", "0004_vehicle_officer_roles"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_deficiencies", "0005_asset_problem_rules"),
        ("cya_inspections", "0004_asset_sessions"),
        ("cya_kits", "0004_kit_movement"),
        ("cya_paper", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="checkrecord",
            name="check_standalone_presence_shape",
        ),
        migrations.RemoveConstraint(
            model_name="checkrecord",
            name="check_content_source",
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="observed_date",
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="place_kind",
            field=models.CharField(max_length=12, null=True),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="place_location_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="place_name",
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name="checkrecord",
            name="place_vehicle_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        _nullable("item", "cya_checklists.item"),
        _nullable("vehicle", "cya_checklists.vehicle"),
        migrations.AddIndex(
            model_name="checkrecord",
            index=models.Index(
                fields=["organization", "asset_id", "asset_item_id", "recorded_at"],
                name="check_asset_item_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="checkrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("asset_id__isnull", False),
                    ("checklist_version__isnull", False),
                    models.Q(
                        ("checklist_version__isnull", True),
                        ("kit_requirement__isnull", False),
                        ("purpose", "ROUTINE"),
                        ("session__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="check_standalone_presence_shape",
            ),
        ),
        migrations.AddConstraint(
            model_name="checkrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("asset_id__isnull", False),
                    models.Q(
                        ("item_def__isnull", False),
                        ("kit_assignment_event__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_presence", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("item_def__isnull", True),
                        ("kit__isnull", False),
                        ("kit_assignment_event__isnull", True),
                        ("kit_definition_item__isnull", False),
                        ("kit_presence", False),
                        ("kit_requirement__isnull", True),
                    ),
                    models.Q(
                        ("item_def__isnull", True),
                        ("kit__isnull", True),
                        ("kit_assignment_event__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_presence", False),
                        ("kit_requirement__isnull", False),
                    ),
                    models.Q(
                        ("item_def__isnull", True),
                        ("kit__isnull", False),
                        ("kit_definition_item__isnull", True),
                        ("kit_presence", True),
                        ("kit_requirement__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="check_content_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="checkrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("item__isnull", False),
                        ("vehicle__isnull", False),
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                        ("observed_date__isnull", True),
                        ("place_kind__isnull", True),
                        ("place_location_id__isnull", True),
                        ("place_name__isnull", True),
                        ("place_vehicle_id__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("place_kind__isnull", False),
                        ("checklist_version__isnull", True),
                        ("item__isnull", True),
                        ("item_def__isnull", True),
                        ("item_requirement_version__isnull", True),
                        ("kit__isnull", True),
                        ("kit_assignment_event__isnull", True),
                        ("kit_definition_item__isnull", True),
                        ("kit_requirement__isnull", True),
                        ("paper_entry_batch__isnull", True),
                        ("performed_at__isnull", True),
                        ("vehicle__isnull", True),
                        ("kit_presence", False),
                        models.Q(("outcome", "NOT_APPLICABLE"), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="check_one_subject",
            ),
        ),
        replace_trigger(NAME, RULES.TRIGGERS[NAME], CHANGED),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
