"""A determination may be about an asset's obligation (SPEC EQC-9, MAZ-6, issue #838).

It has no vehicle. Who may complete an asset's *Unable to Inspect* is a policy (*manage checks*),
so the command decides it; the test of the built-in roles stays for a vehicle's.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.conditions.migrations.0002_database_rules")
NAME = "cya_obligation_determination_bi"
PLACES = (
    (
        "  'OBLIGATIONS_RECONCILE',\n",
        "  'OBLIGATIONS_RECONCILE',\n  'ASSET_OBLIGATIONS_RECONCILE',\n",
    ),
    (
        " OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPERVISOR\"')",
        " OR NEW.vehicle_id IS NOT NULL AND NOT"
        " (JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPERVISOR\"')",
    ),
    ("AND NEW.vehicle_id=o.vehicle_id", "AND NEW.vehicle_id<=>o.vehicle_id"),
    # An asset's obligation that was replaced may apply again, and then be completed.
    (
        " OR (p.determination_type='SUPERSEDED'\n",
        " OR NEW.vehicle_id IS NULL AND p.determination_type='SUPERSEDED'"
        " OR (p.determination_type='SUPERSEDED'\n",
    ),
)


def _changed():
    text = RULES.TRIGGERS[NAME]
    for old, new in PLACES:
        if text.count(old) != 1:
            raise RuntimeError(f"{NAME}: expected one {old!r}")
        text = text.replace(old, new)
    return text


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo while a determination is about an asset's obligation."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `obligation_determination` d "
            "JOIN `obligation` o ON o.`id`=d.`obligation_id` WHERE o.`asset_id` IS NOT NULL)"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_conditions while a determination is about an asset (issue #838)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_conditions", "0002_database_rules"),
        ("cya_obligations", "0004_asset_obligations"),
    ]

    operations = [
        replace_trigger(NAME, RULES.TRIGGERS[NAME], _changed()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
