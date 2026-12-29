"""Rules of checklist templates, and the receipts that applying and copying write (issue #835).

Applying a template is one command that writes whole checklists with their schedules, a copy
writes the first draft, and publishing that draft writes its schedule. So the triggers of those
tables accept these commands too. Everything else in them stays as its migration wrote it.
"""

import importlib

from django.db import migrations

CHECKLISTS = importlib.import_module("cya.equipment_maintenance.migrations.0002_database_rules")
SCHEDULES = importlib.import_module(
    "cya.equipment_maintenance.migrations.0004_check_schedule_rules"
)
TABLE = "equipment_check_template"


def _replaced(statement, old, new):
    if statement.count(old) != 1:
        raise RuntimeError("the trigger no longer holds the condition to change")
    return statement.replace(old, new)


def _with_receipts(table, first, *others):
    """(the insert trigger as it is, the same one that accepts the other commands as well)."""
    before = CHECKLISTS._receipt_guard(table, first, "bi", "INSERT")
    names = ",".join(f"'{name}'" for name in (first, *others))
    return before, _replaced(before, f"r.command_type='{first}'", f"r.command_type IN ({names})")


CHANGED_TRIGGERS = (
    *(
        _with_receipts(table, "EQUIPMENT_CHECKLIST_PUBLISH", "EQUIPMENT_CHECK_TEMPLATE_APPLY")
        for table in (
            "equipment_checklist",
            "equipment_checklist_open",
            "equipment_checklist_item",
            "equipment_checklist_version",
            "equipment_checklist_version_publication",
        )
    ),
    _with_receipts(
        "equipment_checklist_draft", "EQUIPMENT_CHECKLIST_DRAFT_SAVE", "EQUIPMENT_CHECKLIST_COPY"
    ),
    (
        SCHEDULES.INSERT_RULE,
        # Only a checklist's first revision comes with its first version.
        _replaced(
            SCHEDULES.INSERT_RULE,
            """AND r.command_type=IF(BINARY NEW.event=BINARY 'SET',
        'EQUIPMENT_CHECK_SCHEDULE_SET', 'EQUIPMENT_CHECK_SCHEDULE_END')""",
            """AND (r.command_type=IF(BINARY NEW.event=BINARY 'SET',
        'EQUIPMENT_CHECK_SCHEDULE_SET', 'EQUIPMENT_CHECK_SCHEDULE_END')
        OR (NEW.revision=1 AND r.command_type IN
          ('EQUIPMENT_CHECKLIST_PUBLISH', 'EQUIPMENT_CHECK_TEMPLATE_APPLY')))""",
        ),
    ),
)
INSERT_RULE = f"""CREATE TRIGGER `cya_{TABLE}_bi` BEFORE INSERT ON `{TABLE}` FOR EACH ROW
BEGIN
  IF NEW.revision <> (
    SELECT COALESCE(MAX(t.revision),0)+1 FROM `{TABLE}` t
    WHERE t.organization_id=NEW.organization_id AND t.template_key=NEW.template_key
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'equipment check template revision mismatch';
  END IF;
  IF COALESCE(JSON_TYPE(NEW.items),'')<>'ARRAY' OR JSON_LENGTH(NEW.items)=0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'equipment check template needs an item';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id
      AND r.organization_id=NEW.organization_id
      AND r.actor_user_id=NEW.actor_user_id
      AND r.recorded_at=NEW.recorded_at
      AND r.command_type IN ('EQUIPMENT_CHECK_TEMPLATE_SAVE', 'EQUIPMENT_CHECK_TEMPLATE_SET_ACTIVE')
      AND r.service_identity IS NULL AND r.job_key IS NULL
  ) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'equipment check template receipt attribution mismatch';
  END IF;
END"""
APPEND_ONLY = tuple(
    f"CREATE TRIGGER `cya_{TABLE}_{suffix}` BEFORE {event} ON `{TABLE}` FOR EACH ROW "
    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
)


def _or_replace(statement):
    return _replaced(statement, "CREATE TRIGGER", "CREATE OR REPLACE TRIGGER")


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    templates = apps.get_model("cya_equipment_maintenance", "EquipmentCheckTemplate")
    drafts = apps.get_model("cya_equipment_maintenance", "EquipmentChecklistDraft")
    if (
        templates.objects.using(alias).exists()
        or drafts.objects.using(alias).filter(schedule__isnull=False).exists()
    ):
        raise RuntimeError(
            "cannot reverse equipment check templates while a template or a draft's schedule exists"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_equipment_maintenance", "0005_check_templates")]

    operations = [
        migrations.RunSQL(
            sql=[_or_replace(after) for _before, after in CHANGED_TRIGGERS],
            reverse_sql=[_or_replace(before) for before, _after in CHANGED_TRIGGERS],
        ),
        migrations.RunSQL(
            sql=(INSERT_RULE, *APPEND_ONLY),
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_{TABLE}_{suffix}`" for suffix in ("bd", "bu", "bi")
            ],
        ),
        # Reverse guard runs before the older triggers and the table's go back.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
