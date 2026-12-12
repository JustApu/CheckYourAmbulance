"""Add active state to immutable deficiency category revisions (issue #526)."""

from django.db import migrations, models


def refuse_reverse_after_retirement(apps, schema_editor):
    """Keep the active-state history if any category revision has been retired."""
    Category = apps.get_model("cya_deficiencies", "DeficiencyCategory")
    if Category.objects.using(schema_editor.connection.alias).filter(active=False).exists():
        raise RuntimeError(
            "cannot reverse cya_deficiencies 0004 after a category has been retired; "
            "the active-state history would be lost"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0003_default_categories")]

    operations = [
        migrations.AddField(
            model_name="deficiencycategory",
            name="active",
            field=models.BooleanField(default=True),
        ),
        migrations.AddConstraint(
            model_name="deficiencycategory",
            constraint=models.CheckConstraint(
                condition=models.Q(active__in=[True, False]), name="defcat_active_bool"
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_after_retirement),
    ]
