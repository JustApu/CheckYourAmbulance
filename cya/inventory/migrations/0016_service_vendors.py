"""Suppliers marked as service vendors (SPEC 19.0.0 MVN-1, issue #809).

The mark is part of a supplier's complete record, so a change of it needs its event as every other
field does. The triggers are the text of 0002 with the fragments below replaced; events written
before this migration keep their twelve keys and say nothing about the mark.
"""

import importlib

from django.db import migrations, models, router

RULES = importlib.import_module("cya.inventory.migrations.0002_database_rules_reset")
KEY = "'$.service_vendor'"


def _edited(text, edits):
    for old, new, times in edits:
        if text.count(old) != times:
            raise RuntimeError(f"expected {times} of this trigger fragment: {old[:60]}")
        text = text.replace(old, new)
    return text


def _recorded(snapshot, row):
    """The snapshot holds the mark as a boolean equal to the row's."""
    return (
        f" AND IFNULL(json_type(json_extract({snapshot},{KEY}))='BOOLEAN' AND "
        f"BINARY json_unquote(json_extract({snapshot},{KEY})) = "
        f"BINARY IF({row}.service_vendor,'true','false'), FALSE)"
    )


def _triggers():
    before, after = "IFNULL(json_length({}) = 12, FALSE)", "IFNULL(json_length({}) = 13, FALSE)"
    updated = "WHEN 'UPDATED' THEN "
    old, new = before.format("NEW.snapshot"), after.format("NEW.snapshot")
    return {
        "cya_supplier_bu": _edited(
            RULES.TRIGGERS["cya_supplier_bu"],
            [
                (
                    " OR NOT (NEW.active <=> OLD.active)",
                    " OR NOT (NEW.service_vendor <=> OLD.service_vendor)\n"
                    " OR NOT (NEW.active <=> OLD.active)",
                    1,
                ),
                (
                    before.format("e.snapshot"),
                    after.format("e.snapshot") + _recorded("e.snapshot", "NEW"),
                    1,
                ),
            ],
        ),
        "cya_supplier_evt_bi": _edited(
            RULES.TRIGGERS["cya_supplier_evt_bi"],
            [
                # An update names the new mark; the row takes it in the next statement.
                (
                    updated + old,
                    updated
                    + new
                    + f"\n  AND IFNULL(json_type(json_extract(NEW.snapshot,{KEY}))='BOOLEAN', FALSE)",
                    1,
                ),
                # A new supplier, and one made active or inactive, has the mark the event names.
                (old, new + _recorded("NEW.snapshot", "s"), 3),
            ],
        ),
    }


TRIGGERS = _triggers()


def _install(triggers):
    return [
        statement
        for name in TRIGGERS
        for statement in (f"DROP TRIGGER IF EXISTS `{name}`", triggers[name])
    ]


def refuse_reverse_with_recorded_marks(apps, schema_editor):
    """The old rules know no mark, so a reversal would lose what suppliers and events say."""
    alias = schema_editor.connection.alias
    if not router.allow_migrate(alias, "cya_inventory"):
        return
    events = apps.get_model("cya_inventory", "SupplierEvent")._default_manager.using(alias)
    if events.filter(snapshot__has_key="service_vendor").exists():
        raise RuntimeError(
            "cannot reverse cya_inventory while a supplier's history records whether it is a "
            "service vendor (issue #809); restore a backup instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0015_shared_asset_identity_and_places")]

    operations = [
        migrations.AddField(
            model_name="supplier",
            name="service_vendor",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.RunSQL(sql=_install(TRIGGERS), reverse_sql=_install(RULES.TRIGGERS)),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_recorded_marks),
    ]
