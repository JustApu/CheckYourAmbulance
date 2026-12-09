"""Let a time-zone change retire obligations (SPEC 15.1.0 TIME-5; issue #481).

The operator's zone-change command (receipt type SCHEDULE_ZONE_CHANGE, cya.schedules.zone_change)
retires, in the agency's transaction, each obligation due after the change's instant that no one
has acted on, as generation retires one (cya.obligations.generation): a SUPERSEDED determination of
the obligation, then a RETIRE selection naming it as the supersession. Two insert triggers accept
that command, and only for those rows:

- cya_obligation_selection_bi (last written by 0006) accepts a SCHEDULE_ZONE_CHANGE receipt for a
  RETIRE selection only; the trigger's own rules still require the SUPERSEDED determination of the
  retired obligation by the same command.
- cya_obligation_determination_bi (last written by cya_checks 0023) accepts it for a SUPERSEDED
  determination with an explanation, and refuses one for an obligation anyone has acted on: one
  with any determination already, or any check, seal-inspection or seal-substitution link.

A later migration that rewrites either trigger must start from this one's text.
"""

from importlib import import_module

from django.db import migrations

ad_hoc = import_module("cya.obligations.migrations.0006_ad_hoc_obligations")
paper = import_module("cya.checks.migrations.0023_paper_invalidation")

COMMAND = "SCHEDULE_ZONE_CHANGE"

SELECTION_ANCHOR = "AND r.recorded_at=NEW.recorded_at AND r.command_type = 'OBLIGATIONS_RECONCILE')"
SELECTION_REPLACEMENT = (
    "AND r.recorded_at=NEW.recorded_at AND (r.command_type = 'OBLIGATIONS_RECONCILE'\n"
    f" OR (r.command_type = '{COMMAND}' AND NEW.selection_type = 'RETIRE'"
    " AND NEW.selected_obligation_id IS NULL)))"
)

DETERMINATION_ANCHOR = (
    "'SUPERVISOR_COMPLETION_INVALIDATION', 'CHECK_CORRECTION', 'CHECK_INVALIDATION',"
    " 'PAPER_ENTRY_BATCH_INVALIDATION'\n ))"
)
DETERMINATION_REPLACEMENT = (
    "'SUPERVISOR_COMPLETION_INVALIDATION', 'CHECK_CORRECTION', 'CHECK_INVALIDATION',"
    f" 'PAPER_ENTRY_BATCH_INVALIDATION', '{COMMAND}'\n ))"
)
# Only a SUPERSEDED determination, explained, of an obligation no one has acted on.
ZONE_RETIREMENT = f"""IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type='{COMMAND}') AND (
 NEW.determination_type <> 'SUPERSEDED' OR NEW.explanation IS NULL OR TRIM(NEW.explanation)=''
 OR NEW.prior_determination_id IS NOT NULL
 OR EXISTS (SELECT 1 FROM obligation_determination d
  WHERE d.organization_id=NEW.organization_id AND d.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM check_obligation_link l
  WHERE l.organization_id=NEW.organization_id AND l.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM seal_inspection_obligation s
  WHERE s.organization_id=NEW.organization_id AND s.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM seal_substitution_obligation s
  WHERE s.organization_id=NEW.organization_id AND s.obligation_id=NEW.obligation_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='invalid zone change retirement'; END IF;
"""


def _replace_once(sql, anchor, replacement):
    if sql.count(anchor) != 1:
        raise ValueError(f"obligation guard anchor moved: {anchor[:60]}")
    return sql.replace(anchor, replacement)


def selection_trigger():
    return _replace_once(ad_hoc.SELECTION_INSERT, SELECTION_ANCHOR, SELECTION_REPLACEMENT)


def determination_trigger():
    sql = _replace_once(
        paper.determination_trigger(), DETERMINATION_ANCHOR, DETERMINATION_REPLACEMENT
    )
    if not sql.endswith("END"):
        raise ValueError("determination trigger no longer ends with END")
    return sql[: -len("END")] + ZONE_RETIREMENT + "END"


class Migration(migrations.Migration):
    dependencies = [
        ("cya_obligations", "0020_physical_kit_presence"),
        ("cya_checks", "0025_save_path_ordered_ids"),
        ("cya_seals", "0011_paper_invalidation"),
        ("cya_schedules", "0004_schedule_zone_change_guard"),
    ]

    operations = [
        migrations.RunSQL(
            [
                "DROP TRIGGER cya_obligation_selection_bi",
                selection_trigger(),
                "DROP TRIGGER cya_obligation_determination_bi",
                determination_trigger(),
            ],
            reverse_sql=[
                "DROP TRIGGER cya_obligation_determination_bi",
                paper.determination_trigger(),
                "DROP TRIGGER cya_obligation_selection_bi",
                ad_hoc.SELECTION_INSERT,
            ],
        ),
    ]
