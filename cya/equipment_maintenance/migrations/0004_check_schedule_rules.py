"""Keys, revision order and append-only history of equipment check schedules (issue #834)."""

from django.db import migrations

TABLE = "equipment_check_schedule"
KEYS = (
    (
        "eq_sch_checklist_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "eq_sch_prior_fk",
        ("organization_id", "prior_id", "checklist_id"),
        TABLE,
        ("organization_id", "id", "checklist_id"),
    ),
)
# One line of revisions for each checklist, each in force later than the one before; an end
# follows a set schedule; nothing follows the end of the checklist; and each row belongs to the
# receipt of its own command.
INSERT_RULE = f"""CREATE TRIGGER `cya_{TABLE}_bi` BEFORE INSERT ON `{TABLE}` FOR EACH ROW
BEGIN
  DECLARE last_revision INT;
  SELECT COALESCE(MAX(s.revision),0) INTO last_revision FROM `{TABLE}` s
    WHERE s.organization_id=NEW.organization_id AND s.checklist_id=NEW.checklist_id;
  IF NEW.revision <> last_revision+1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'equipment check schedule revision mismatch';
  END IF;
  IF NEW.revision>1 AND NOT EXISTS (
    SELECT 1 FROM `{TABLE}` p
    WHERE p.id=NEW.prior_id AND p.organization_id=NEW.organization_id
      AND p.checklist_id=NEW.checklist_id AND p.revision=last_revision
      AND p.effective_at<NEW.effective_at
      AND (BINARY NEW.event=BINARY 'SET' OR BINARY p.event=BINARY 'SET')
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'equipment check schedule prior revision mismatch';
  END IF;
  IF EXISTS (
    SELECT 1 FROM `equipment_checklist_end` e
    WHERE e.organization_id=NEW.organization_id AND e.checklist_id=NEW.checklist_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an ended equipment checklist takes no schedule';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id
      AND r.organization_id=NEW.organization_id
      AND r.actor_user_id=NEW.actor_user_id
      AND r.recorded_at=NEW.recorded_at
      AND r.command_type=IF(BINARY NEW.event=BINARY 'SET',
        'EQUIPMENT_CHECK_SCHEDULE_SET', 'EQUIPMENT_CHECK_SCHEDULE_END')
      AND r.service_identity IS NULL AND r.job_key IS NULL
  ) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'equipment check schedule receipt attribution mismatch';
  END IF;
END"""
APPEND_ONLY = tuple(
    f"CREATE TRIGGER `cya_{TABLE}_{suffix}` BEFORE {event} ON `{TABLE}` FOR EACH ROW "
    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
)


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_equipment_maintenance", "EquipmentCheckSchedule")
    if model.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse equipment check schedules while the table contains data")


def _key(name, columns, target, target_columns):
    source = ",".join(f"`{column}`" for column in columns)
    destination = ",".join(f"`{column}`" for column in target_columns)
    return (
        f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{name}` FOREIGN KEY ({source}) "
        f"REFERENCES `{target}` ({destination}) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


class Migration(migrations.Migration):
    dependencies = [("cya_equipment_maintenance", "0003_check_schedule")]

    operations = [
        migrations.RunSQL(
            sql=[_key(*key) for key in KEYS],
            reverse_sql=[
                statement
                for name, _columns, _target, _target_columns in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{TABLE}`",
                )
            ],
        ),
        migrations.RunSQL(
            sql=(INSERT_RULE, *APPEND_ONLY),
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_{TABLE}_{suffix}`" for suffix in ("bd", "bu", "bi")
            ],
        ),
        # Reverse guard runs before removing the triggers and keys.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
