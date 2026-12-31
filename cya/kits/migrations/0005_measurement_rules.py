"""Limits, step and choices of a kit's measurement item (SPEC 4.4 MSL-1, MSL-2, issue #880)."""

from django.db import migrations, models


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while kit contents have such rules."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `kit_definition_item`"
            " WHERE `measurement_rules` IS NOT NULL)"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_kits while kit contents have measurement limits, a step or "
                "choices (issue #880)"
            )


class Migration(migrations.Migration):
    dependencies = [("cya_kits", "0004_kit_movement")]

    operations = [
        migrations.AddField(
            model_name="kitdefinitionitem",
            name="measurement_rules",
            field=models.JSONField(null=True),
        ),
        migrations.AddConstraint(
            model_name="kitdefinitionitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("measurement_rules__isnull", True), ("kind", "MEASUREMENT"), _connector="OR"
                ),
                name="kitdefitem_measurement_rules_kind",
            ),
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
