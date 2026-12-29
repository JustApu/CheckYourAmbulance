"""Let Equipment maintenance mark an asset out of service or back in service (SPEC EQC-12, #841).

The rule of an asset's events accepts the new command. There are two texts of that rule: this app's
own, and the one with vehicle places from cya_module_links 0004. This migration keeps the one that is
there. When it runs first, cya_module_links 0013 puts the new text in place after 0004.
"""

from importlib import import_module

from django.db import migrations, router

NAME = "cya_property_asset_evt_bi"
LINKED = "vehicle place is invalid"
RECEIPTS = "'EQUIPMENT_ASSET_RETIRE','EQUIPMENT_ASSET_RESTORE')"
ANCHOR = (
    "IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_ASSET_STATUS'\n"
    " AND NEW.status IN ('RETIRED','WRITTEN_OFF')\n"
)
GUARD = (
    "IF command_kind='EQUIPMENT_ASSET_STATUS' AND (NEW.reason NOT REGEXP '[^[:space:]]'\n"
    " OR NEW.status NOT IN ('IN_SERVICE','OUT_OF_SERVICE') OR NOT EXISTS (\n"
    "  SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id\n"
    "  AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE') AND a.status<>NEW.status))\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT ="
    " 'equipment maintenance puts an asset in or out of service with a reason'; END IF;\n"
)


def with_status(sql):
    """The rule with the new command, from its text before this migration."""
    for part in (RECEIPTS, ANCHOR):
        if sql.count(part) != 1:
            raise RuntimeError(f"unexpected text in {NAME}")
    return sql.replace(RECEIPTS, RECEIPTS[:-1] + ",'EQUIPMENT_ASSET_STATUS')").replace(
        ANCHOR, GUARD + ANCHOR
    )


def before():
    """(this app's rule, the rule with vehicle places) before this migration."""
    own = import_module("cya.inventory.migrations.0015_shared_asset_identity_and_places")
    links = import_module("cya.module_links.migrations.0004_shared_asset_vehicle_places")
    return own._asset_triggers()[NAME], links._asset_vehicle_triggers()[NAME]


def _replace(schema_editor, change):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_inventory"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT action_statement FROM information_schema.triggers"
            " WHERE trigger_schema=DATABASE() AND trigger_name=%s",
            [NAME],
        )
        linked = LINKED in cursor.fetchone()[0]
    text = change(before()[linked])
    schema_editor.execute(f"DROP TRIGGER `{NAME}`")
    schema_editor.execute(text, params=None)  # the text has a % of its own


def forward(apps, schema_editor):
    _replace(schema_editor, with_status)


def refuse_reverse_with_events(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_inventory"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM property_asset_event e JOIN command_receipt r"
            " ON r.id=e.command_id WHERE r.command_type='EQUIPMENT_ASSET_STATUS')"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse while Equipment maintenance set an asset's status (issue #841)"
            )


def backward(apps, schema_editor):
    refuse_reverse_with_events(apps, schema_editor)
    _replace(schema_editor, lambda sql: sql)


class Migration(migrations.Migration):
    # MariaDB commits each change of a trigger at once.
    atomic = False

    dependencies = [("cya_inventory", "0016_service_vendors")]

    operations = [migrations.RunPython(forward, backward)]
