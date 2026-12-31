"""Limits, step and choices of a measurement item (SPEC 4.4 MSL-1, MSL-2, issue #880).

An item row and the vehicle item requirement version published with it must agree on them, as on
every other requirement field, so the trigger on item_requirement_map compares them too.
"""

import importlib

from django.db import migrations, models

from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.checklists.migrations.0002_database_rules")
NAME = "cya_item_requirement_map_bi"
TABLES = ("checklist_item_def", "vehicle_item_requirement_version")
_OLD = "AND JSON_EQUALS(v.allowed_outcomes, d.allowed_outcomes)\n"
_NEW = (
    _OLD + "  AND (v.measurement_rules IS NULL)=(d.measurement_rules IS NULL)\n"
    "  AND (v.measurement_rules IS NULL OR JSON_EQUALS(v.measurement_rules, d.measurement_rules))\n"
)


def _changed():
    text = RULES.TRIGGERS[NAME]
    if text.count(_OLD) != 1:
        raise RuntimeError(f"{NAME}: the comparison of allowed outcomes has moved")
    return text.replace(_OLD, _NEW)


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while an item has limits, a step or choices."""
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            cursor.execute(
                f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `measurement_rules` IS NOT NULL)"
            )
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    "cannot reverse cya_checklists while an item has measurement limits, a step "
                    "or choices (issue #880)"
                )


def _measurement_only(model, name):
    return migrations.AddConstraint(
        model_name=model,
        constraint=models.CheckConstraint(
            condition=models.Q(
                ("measurement_rules__isnull", True), ("kind", "MEASUREMENT"), _connector="OR"
            ),
            name=name,
        ),
    )


class Migration(migrations.Migration):
    dependencies = [("cya_checklists", "0004_vehicle_officer_roles")]

    operations = [
        migrations.AddField(
            model_name="checklistitemdef",
            name="measurement_rules",
            field=models.JSONField(null=True),
        ),
        migrations.AddField(
            model_name="vehicleitemrequirementversion",
            name="measurement_rules",
            field=models.JSONField(null=True),
        ),
        _measurement_only("checklistitemdef", "itemdef_measurement_rules_kind"),
        _measurement_only("vehicleitemrequirementversion", "itemreqver_measurement_rules_kind"),
        replace_trigger(NAME, RULES.TRIGGERS[NAME], _changed()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
