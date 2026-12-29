"""Checks of an asset support, verify and correct its problems (SPEC EQC-11, §8.6, issue #837).

Issue #836 kept the events that come from a check closed for an asset, because no check could be
about one. They now follow the vehicle's rules, with the asset's item in place of the vehicle's.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.deficiencies.migrations.0002_database_rules_reset")
BEFORE = importlib.import_module("cya.deficiencies.migrations.0005_asset_problem_rules")
_EVENT = "cya_deficiency_event_bi"
_EVIDENCE = "cya_deficiency_evidence_bi"
_NO_CHECKS = (
    "IF about_asset AND NEW.event_type IN ('VERIFICATION_CLOSED','VERIFICATION_FAILED',"
    "'VERIFICATION_REOPENED','REPORTED_IN_ERROR','CORRECTION_NOTICE','REOPENED')\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'a problem on an asset has no checks of a vehicle'; END IF;\n"
)


def _changed(name, text, *places):
    for old, new, times in places:
        if text.count(old) != times:
            raise RuntimeError(f"{name}: expected {times} of {old!r}")
        text = text.replace(old, new)
    return text


CHANGED = {
    _EVENT: (
        BEFORE.CHANGED[_EVENT],
        _changed(
            _EVENT,
            BEFORE.CHANGED[_EVENT],
            (_NO_CHECKS, "", 1),
            # Closing, and reopening when a Pass of the closing is lost.
            (
                "   AND q.item_id=s.item_id AND (",
                "   AND q.item_id<=>s.item_id AND q.asset_item_id<=>s.asset_item_id AND (",
                2,
            ),
            (
                "y.item_id=o.item_id\n",
                "y.item_id<=>o.item_id\n   AND y.asset_item_id<=>o.asset_item_id\n",
                1,
            ),
        ),
    ),
    _EVIDENCE: (
        RULES.TRIGGERS[_EVIDENCE],
        _changed(
            _EVIDENCE,
            RULES.TRIGGERS[_EVIDENCE],
            (
                "AND c.vehicle_id=d.vehicle_id\n",
                "AND c.vehicle_id<=>d.vehicle_id\n AND c.asset_id<=>d.asset_id\n",
                1,
            ),
        ),
    ),
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it changes anything, while a check is about an asset."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `check_record` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_deficiencies while a check is about an asset (issue #837)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checks", "0005_asset_checks"),
        ("cya_deficiencies", "0005_asset_problem_rules"),
    ]

    operations = [
        *(replace_trigger(name, old, new) for name, (old, new) in CHANGED.items()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
