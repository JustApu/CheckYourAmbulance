"""The link rule of a vehicle's check leaves an asset's check to its own rule (issue #838).

That rule is in cya_module_links 0012, because it reads the asset's checklist and schedule.

Who may complete an asset's *Unable to Inspect* is a policy (*manage checks*, MAZ-6), so the command
decides it; the test of the built-in roles stays for the check of a vehicle.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.checks.migrations.0003_database_rules")
NAME = "cya_check_obligation_link_bi"
_SCOPE = "BEGIN IF NOT EXISTS (SELECT 1 FROM check_record c JOIN obligation o"
# Of every link, also one of an asset. verify_audit_schema wants a guard of its own for the receipt.
_RECEIPT = """BEGIN IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at
 AND r.actor_user_id=NEW.actor_user_id AND r.command_type IN ('CHECK_RECORD','CHECK_CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check obligation link scope mismatch'; END IF;
"""


def _changed():
    text = RULES.TRIGGERS[NAME]
    if text.count(_SCOPE) != 1:
        raise RuntimeError(f"{NAME}: expected one {_SCOPE!r}")
    # A check that does not exist has no asset either, so it stays refused here.
    return text.replace(
        _SCOPE,
        _SCOPE.replace(
            "BEGIN IF NOT",
            _RECEIPT
            + "IF (SELECT a.asset_id FROM check_record a WHERE a.id=NEW.check_id) IS NULL AND NOT",
        ),
    )


COMPLETION = "cya_determination_check_bi"
_ROLES = "  AND (JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPERVISOR\"')"


_LINK = " JOIN check_obligation_link l ON l.check_id=c.id AND l.obligation_id=d.obligation_id\n"
# A check of an asset can be older than the obligation that it was made for (asset_links.made_before).
_COUNTS = """ JOIN check_record root ON root.id=c.root_check_id
 JOIN obligation o ON o.id=d.obligation_id AND (EXISTS (SELECT 1 FROM check_obligation_link l
   WHERE l.check_id=c.id AND l.obligation_id=o.id)
  OR o.asset_id=c.asset_id AND o.asset_item_id=c.asset_item_id
   AND root.recorded_at>=o.early_at AND root.recorded_at<o.recorded_at
   AND NOT EXISTS (SELECT 1 FROM check_obligation_link l WHERE l.check_id=root.id))
"""


def _completion():
    text = RULES.TRIGGERS[COMPLETION]
    for old, new in (
        (_LINK, _COUNTS),
        (_ROLES, _ROLES.replace("AND (", "AND (c.asset_id IS NOT NULL OR ")),
    ):
        if text.count(old) != 1:
            raise RuntimeError(f"{COMPLETION}: expected one {old!r}")
        text = text.replace(old, new)
    return text


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo while a check of an asset is linked to its obligation."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `check_obligation_link` l "
            "JOIN `check_record` c ON c.`id`=l.`check_id` WHERE c.`asset_id` IS NOT NULL)"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_checks while a link is about an asset (issue #838)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checks", "0005_asset_checks"),
        ("cya_obligations", "0004_asset_obligations"),
    ]

    operations = [
        replace_trigger(NAME, RULES.TRIGGERS[NAME], _changed()),
        replace_trigger(COMPLETION, RULES.TRIGGERS[COMPLETION], _completion()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
