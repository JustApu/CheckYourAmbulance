"""A change of the agency's time zone writes revisions of check schedules (issue #839; TIME-5).

No user makes such a revision, and its instant may be before it was recorded, because a change
applied late still takes effect at its own instant. The trigger holds each one to the receipt of
that command, to the agency's new zone and to the values of the revision before it.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

TEMPLATES = importlib.import_module(
    "cya.equipment_maintenance.migrations.0006_check_template_rules"
)
TABLE = "equipment_check_schedule"
COLUMN = (
    f"ALTER TABLE `{TABLE}` MODIFY `actor_user_id` "
    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin {null}"
)
BEFORE = TEMPLATES.CHANGED_TRIGGERS[-1][1]
AFTER = TEMPLATES._replaced(
    TEMPLATES._replaced(
        BEFORE,
        """  IF NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id""",
        f"""  IF NEW.actor_user_id IS NULL AND NOT EXISTS (
    SELECT 1 FROM `{TABLE}` p
    JOIN `organization` o ON o.id=NEW.organization_id
    WHERE p.id=NEW.prior_id AND p.organization_id=NEW.organization_id
      AND BINARY p.event=BINARY 'SET' AND BINARY NEW.event=BINARY 'SET'
      AND BINARY o.station_zone=BINARY NEW.zone
      AND BINARY p.`repeat`=BINARY NEW.`repeat`
      AND p.weekdays<=>NEW.weekdays AND p.`every`<=>NEW.`every`
      AND p.first_date=NEW.first_date AND p.due_time=NEW.due_time
      AND p.window_seconds=NEW.window_seconds AND p.grace_seconds=NEW.grace_seconds
  ) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'equipment check schedule zone change mismatch';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id""",
    ),
    """      AND r.service_identity IS NULL AND r.job_key IS NULL
  ) THEN""",
    """      AND r.service_identity IS NULL AND r.job_key IS NULL
  ) AND NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id
      AND r.organization_id=NEW.organization_id
      AND r.actor_user_id IS NULL AND NEW.actor_user_id IS NULL
      AND r.recorded_at=NEW.recorded_at
      AND r.command_type='SCHEDULE_ZONE_CHANGE'
      AND BINARY r.service_identity=BINARY 'operator.zone_change'
  ) THEN""",
)


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_equipment_maintenance", "EquipmentCheckSchedule")
    rows = model.objects.using(schema_editor.connection.alias)
    if rows.filter(actor_user__isnull=True).exists():
        raise RuntimeError(
            "cannot reverse while an equipment check schedule has a revision of a time zone change"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_equipment_maintenance", "0006_check_template_rules")]

    operations = [
        # AlterField would write the column without its collation, which its keys need.
        migrations.RunSQL(
            sql=[COLUMN.format(null="NULL")],
            reverse_sql=[COLUMN.format(null="NOT NULL")],
            state_operations=[
                migrations.AlterField(
                    model_name="equipmentcheckschedule",
                    name="actor_user",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                )
            ],
        ),
        migrations.RemoveConstraint(model_name="equipmentcheckschedule", name="eq_sch_effective"),
        migrations.AddConstraint(
            model_name="equipmentcheckschedule",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("effective_at__gte", models.F("recorded_at")),
                    models.Q(("actor_user__isnull", True), ("event", "SET")),
                    _connector="OR",
                ),
                name="eq_sch_effective",
            ),
        ),
        migrations.RunSQL(
            sql=[TEMPLATES._or_replace(AFTER)], reverse_sql=[TEMPLATES._or_replace(BEFORE)]
        ),
        # Reverse guard runs before the older trigger, constraint and column go back.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
