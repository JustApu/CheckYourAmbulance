"""A session is about a vehicle or about an asset: columns and rules (SPEC §11.12 EQC-1, #837).

The rules that read an asset or its checklist are in cya_module_links 0011: those tables belong to
other modules. The trigger on session_event keeps its text. Its last-activity and deadline parts
read by session only, and its "another session" part compares vehicles, so it never matches an
asset's session.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.inspections.migrations.0002_database_rules")
ID_TYPE = "char(36) CHARACTER SET ascii COLLATE ascii_bin"
COLUMNS = ("asset_id", "equipment_checklist_id", "equipment_version_id")
_PUBLISHED = "IF NOT EXISTS (SELECT 1 FROM checklist_publication p\n"
_LAST_COLUMN = "OR NOT (BINARY OLD.resume_limit_hours <=> BINARY NEW.resume_limit_hours)"


def _once(name, old, new):
    text = RULES.TRIGGERS[name]
    if text.count(old) != 1:
        raise RuntimeError(f"{name}: expected one {old!r}")
    return text.replace(old, new)


CHANGED = {
    "cya_inspection_session_bi": _once(
        "cya_inspection_session_bi",
        _PUBLISHED,
        _PUBLISHED.replace("IF ", "IF NEW.asset_id IS NULL AND ", 1),
    ),
    "cya_inspection_session_immutable_bu": _once(
        "cya_inspection_session_immutable_bu",
        _LAST_COLUMN,
        _LAST_COLUMN
        + "".join(f" OR NOT (BINARY OLD.{name} <=> BINARY NEW.{name})" for name in COLUMNS),
    ),
}


def _nullable(column, field, target):
    """AlterField would write the column without its collation, which its keys need."""
    return migrations.RunSQL(
        sql=f"ALTER TABLE `inspection_session` MODIFY `{column}` {ID_TYPE} NULL",
        reverse_sql=f"ALTER TABLE `inspection_session` MODIFY `{column}` {ID_TYPE} NOT NULL",
        state_operations=[
            migrations.AlterField(
                model_name="inspectionsession",
                name=field,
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
    """Refuse the undo, before it drops anything, while a session is about an asset."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `inspection_session` WHERE `asset_id` IS NOT NULL)"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_inspections while a session is about an asset (issue #837)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_inspections", "0003_vehicle_officer_roles"),
    ]

    operations = [
        *(
            migrations.AddField(
                model_name="inspectionsession",
                name=name,
                field=cya.accounts.fields.IdentityIDField(
                    db_collation="ascii_bin", max_length=36, null=True
                ),
            )
            for name in COLUMNS
        ),
        _nullable("vehicle_id", "vehicle", "cya_checklists.vehicle"),
        _nullable("checklist_version_id", "checklist_version", "cya_checklists.checklistversion"),
        migrations.AddConstraint(
            model_name="inspectionsession",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("asset_id__isnull", True),
                        ("checklist_version__isnull", False),
                        ("equipment_checklist_id__isnull", True),
                        ("equipment_version_id__isnull", True),
                        ("vehicle__isnull", False),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("checklist_version__isnull", True),
                        ("equipment_checklist_id__isnull", False),
                        ("equipment_version_id__isnull", False),
                        ("vehicle__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="session_one_subject",
            ),
        ),
        *(replace_trigger(name, RULES.TRIGGERS[name], text) for name, text in CHANGED.items()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
