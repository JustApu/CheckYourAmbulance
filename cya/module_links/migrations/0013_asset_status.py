"""A check never counts for a due time that a retirement ended (SPEC EQC-13, issue #841).

After an asset is restored, what was due before that is not owed any more. Both ways in which a check
can satisfy an obligation refuse it: the link, and the completion of a check without one. The rule of
an asset's events is put in place again, because cya_inventory 0017 can have run before 0004 here.
"""

from importlib import import_module

from django.db import migrations

from cya.core.role_widening import replace_trigger

EVENTS = import_module("cya.inventory.migrations.0017_equipment_asset_status")
OBLIGATIONS = import_module("cya.module_links.migrations.0012_asset_obligations").TRIGGERS

LATE = "IF v_at>=v_next AND NOT EXISTS (SELECT 1 FROM equipment_check_schedule n\n"
RESTORED = (
    "IF EXISTS (SELECT 1 FROM property_asset_event n JOIN property_asset_event p\n"
    "  ON p.asset_id=n.asset_id AND p.sequence=n.sequence-1\n"
    " WHERE n.organization_id=NEW.organization_id AND n.asset_id=v_asset\n"
    " AND p.status IN ('RETIRED','WRITTEN_OFF') AND n.status NOT IN ('RETIRED','WRITTEN_OFF')\n"
    " AND n.recorded_at<=v_at AND n.recorded_at>(SELECT o.due_at FROM obligation o\n"
    "  WHERE o.id=NEW.obligation_id))\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT ="
    " 'check is for a due time from before the asset was restored'; END IF;\n"
)
NAMES = ("cya_obligation_determination_asset_bi", "cya_check_obligation_link_asset_bi")


def _with_restored(sql):
    if sql.count(LATE) != 1:
        raise RuntimeError("unexpected text in a rule of an asset's obligation")
    return sql.replace(LATE, RESTORED + LATE)


TRIGGERS = {name: _with_restored(OBLIGATIONS[name]) for name in NAMES}


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0017_equipment_asset_status"),
        ("cya_module_links", "0012_asset_obligations"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"DROP TRIGGER IF EXISTS `{EVENTS.NAME}`",
                EVENTS.with_status(EVENTS.before()[1]),
            ],
            # The undo of cya_inventory 0017 puts the earlier text back.
            reverse_sql=migrations.RunSQL.noop,
        ),
        *(replace_trigger(name, OBLIGATIONS[name], TRIGGERS[name]) for name in NAMES),
        # An undo starts here: cya_inventory 0017 refuses it too, but only after this one is undone.
        migrations.RunPython(migrations.RunPython.noop, EVENTS.refuse_reverse_with_events),
    ]
