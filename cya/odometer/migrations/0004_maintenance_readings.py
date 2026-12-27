"""Readings entered in Vehicle maintenance, and their replacement (SPEC 19.0.0 MTR-1 to MTR-3, #808).

A maintenance reading is one with ``performed_at`` (its taken-at time) and no paper batch. Only
the maintenance commands may write one, and those commands may write nothing else here. A wrong
taken-at time is fixed by a new root that names the root it replaces; from that statement on, the
replaced chain is left out of the vehicle's sequence and accepts no further event.

The triggers are the text of 0002 with the fragments below replaced. Each fragment must occur
exactly as often as stated, so a miss fails here instead of leaving a rule out.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models, router

RULES = importlib.import_module("cya.odometer.migrations.0002_database_rules")
READINGS = {"odometer_entry": "root_odometer_id", "engine_hours_entry": "root_hours_id"}
RECORD_COMMANDS = (
    "'MAINTENANCE_READING_RECORD','MAINTENANCE_READING_REPLACE',"
    "'MAINTENANCE_WORK_POST','MAINTENANCE_WORK_CORRECT'"
)
REPLACE_COMMANDS = "'MAINTENANCE_READING_REPLACE','MAINTENANCE_WORK_CORRECT'"


def _edited(text, edits):
    for old, new, times in edits:
        if text.count(old) != times:
            raise RuntimeError(f"expected {times} of this trigger fragment: {old[:60]}")
        text = text.replace(old, new)
    return text


def _reading_trigger(table):
    root = READINGS[table]
    invalidated = (
        f" AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.{root}=e.root_entry_id\n"
        "  AND x.event_type='INVALIDATION')\n"
    )
    chain_invalidated = (
        f"  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.{root}=root.id\n"
        "   AND x.event_type='INVALIDATION'))\n"
    )
    batch_rule = (
        "IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'paper reading needs its batch and performance time'; END IF;\n"
    )
    replacement_rule = (
        "IF NEW.paper_entry_batch_id IS NOT NULL AND NEW.performed_at IS NULL\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'paper reading needs its batch and performance time'; END IF;\n"
        "IF NEW.paper_entry_batch_id IS NULL AND NEW.performed_at>NEW.recorded_at\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'a reading cannot be taken in the future'; END IF;\n"
        "IF NEW.replaces_entry_id IS NULL AND EXISTS (SELECT 1 FROM command_receipt r\n"
        " WHERE r.id=NEW.command_id AND r.command_type='MAINTENANCE_READING_REPLACE')\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'a replacement names the reading it replaces'; END IF;\n"
        "IF NEW.replaces_entry_id IS NOT NULL AND (NEW.predecessor_entry_id IS NOT NULL\n"
        " OR NEW.performed_at IS NULL OR NEW.paper_entry_batch_id IS NOT NULL\n"
        " OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n"
        f"  AND r.command_type IN ({REPLACE_COMMANDS}))\n"
        f" OR NOT EXISTS (SELECT 1 FROM {table} was WHERE was.id=NEW.replaces_entry_id\n"
        "  AND was.root_entry_id=was.id AND was.organization_id=NEW.organization_id\n"
        "  AND was.vehicle_id=NEW.vehicle_id AND was.unit=NEW.unit\n"
        "  AND was.actor_user_id=NEW.actor_user_id\n"
        "  AND was.performed_at IS NOT NULL AND was.paper_entry_batch_id IS NULL\n"
        f"  AND NOT EXISTS (SELECT 1 FROM {table} other WHERE other.replaces_entry_id=was.id)\n"
        f"  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.{root}=was.id\n"
        "   AND x.event_type='INVALIDATION')))\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'reading replacement scope mismatch'; END IF;\n"
    )
    return _edited(
        RULES.TRIGGERS[f"cya_{table}_bi"],
        [
            (
                " AND r.command_type=IF(NEW.predecessor_entry_id IS NULL,"
                "'ODOMETER_RECORD','READING_CORRECTION'))\n",
                " AND IF(NEW.performed_at IS NOT NULL AND NEW.paper_entry_batch_id IS NULL,\n"
                "  IF(NEW.predecessor_entry_id IS NULL,\n"
                f"   r.command_type IN ({RECORD_COMMANDS}),\n"
                "   r.command_type='MAINTENANCE_READING_CORRECT'),\n"
                "  r.command_type=IF(NEW.predecessor_entry_id IS NULL,"
                "'ODOMETER_RECORD','READING_CORRECTION')))\n",
                1,
            ),
            (batch_rule, replacement_rule, 1),
            # Both neighbors leave out replaced chains, and the chain this row replaces.
            (
                invalidated,
                invalidated
                + f" AND NOT EXISTS (SELECT 1 FROM {table} n "
                + "WHERE n.replaces_entry_id=e.root_entry_id)\n"
                + " AND NOT (e.root_entry_id<=>NEW.replaces_entry_id)\n",
                2,
            ),
            (
                chain_invalidated,
                chain_invalidated.removesuffix(")\n")
                + f"\n  AND NOT EXISTS (SELECT 1 FROM {table} n WHERE n.replaces_entry_id=root.id))\n",
                1,
            ),
        ],
    )


def _event_trigger():
    edits = [
        (
            " AND (r.command_type=IF(NEW.event_type='CORRECTION',"
            "'READING_CORRECTION','READING_INVALIDATION')\n",
            " AND ((NEW.event_type='CORRECTION' AND r.command_type IN "
            "('READING_CORRECTION','MAINTENANCE_READING_CORRECT'))\n"
            f"  OR (NEW.event_type='REPLACEMENT' AND r.command_type IN ({REPLACE_COMMANDS}))\n"
            "  OR (NEW.event_type='INVALIDATION' AND r.command_type='READING_INVALIDATION')\n",
            1,
        ),
        (
            "IF NEW.event_type='INVALIDATION' AND\n (NEW.explanation IS NULL",
            "IF NEW.event_type='REPLACEMENT' AND NEW.explanation IS NULL\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'a reading replacement needs a reason'; END IF;\n"
            "IF NEW.event_type<>'REPLACEMENT' AND (\n"
            " EXISTS (SELECT 1 FROM odometer_entry n WHERE n.replaces_entry_id=NEW.root_odometer_id)\n"
            " OR EXISTS (SELECT 1 FROM engine_hours_entry n "
            "WHERE n.replaces_entry_id=NEW.root_hours_id))\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'reading chain already replaced'; END IF;\n"
            "IF NEW.event_type='INVALIDATION' AND\n (NEW.explanation IS NULL",
            1,
        ),
    ]
    for table, kind in (("odometer_entry", "odometer"), ("engine_hours_entry", "hours")):
        invalidation = (
            f"   OR (NEW.event_type='INVALIDATION' AND NEW.replacement_{kind}_id IS NULL\n"
        )
        edits.append(
            (
                invalidation,
                f"   OR (NEW.event_type='REPLACEMENT' AND EXISTS (SELECT 1 FROM {table} replacement\n"
                f"    WHERE replacement.id=NEW.replacement_{kind}_id\n"
                "    AND replacement.root_entry_id=replacement.id\n"
                "    AND replacement.replaces_entry_id=root.id\n"
                "    AND replacement.command_id=NEW.command_id\n"
                "    AND replacement.recorded_at=NEW.recorded_at\n"
                "    AND replacement.actor_user_id=NEW.actor_user_id)\n"
                f"    AND NOT EXISTS (SELECT 1 FROM {table} c WHERE c.predecessor_entry_id=selected.id))\n"
                + invalidation,
                1,
            )
        )
    return _edited(RULES.TRIGGERS["cya_reading_event_bi"], edits)


TRIGGERS = {
    **{f"cya_{table}_bi": _reading_trigger(table) for table in READINGS},
    "cya_reading_event_bi": _event_trigger(),
}


def _install(triggers):
    return [
        statement
        for name in TRIGGERS
        for statement in (f"DROP TRIGGER IF EXISTS `{name}`", triggers[name])
    ]


def refuse_reverse_with_maintenance_readings(apps, schema_editor):
    """The old rules cannot hold these rows, so a reversal would lose what they say."""
    alias = schema_editor.connection.alias
    if not router.allow_migrate(alias, "cya_odometer"):
        return
    for name in ("OdometerEntry", "EngineHoursEntry"):
        rows = apps.get_model("cya_odometer", name)._default_manager.using(alias)
        if rows.filter(performed_at__isnull=False, paper_entry_batch__isnull=True).exists():
            raise RuntimeError(
                "cannot reverse cya_odometer while it holds readings entered in Vehicle "
                "maintenance (issue #808); restore a backup instead"
            )


def _replacement_key(table):
    name = f"cya_{table}_replaces_org_fk"
    return migrations.RunSQL(
        sql=[
            f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` "
            f"FOREIGN KEY (organization_id,replaces_entry_id) REFERENCES `{table}` "
            "(organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
        ],
        reverse_sql=[f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"],
    )


class Migration(migrations.Migration):
    dependencies = [("cya_odometer", "0003_vehicle_officer_roles")]

    operations = [
        migrations.AddField(
            model_name="odometerentry",
            name="replaces_entry",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="replaced_by_entry",
                to="cya_odometer.odometerentry",
            ),
        ),
        migrations.AddField(
            model_name="enginehoursentry",
            name="replaces_entry",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="replaced_by_entry",
                to="cya_odometer.enginehoursentry",
            ),
        ),
        *(_replacement_key(table) for table in READINGS),
        migrations.RemoveConstraint(model_name="readingevent", name="reading_event_type"),
        migrations.AddConstraint(
            model_name="readingevent",
            constraint=models.CheckConstraint(
                condition=models.Q(event_type__in=("CORRECTION", "INVALIDATION", "REPLACEMENT")),
                name="reading_event_type",
            ),
        ),
        migrations.RemoveConstraint(model_name="readingevent", name="reading_event_replacement"),
        migrations.AddConstraint(
            model_name="readingevent",
            constraint=models.CheckConstraint(
                condition=(
                    (
                        models.Q(event_type__in=("CORRECTION", "REPLACEMENT"))
                        & (
                            models.Q(replacement_odometer__isnull=False)
                            | models.Q(replacement_hours__isnull=False)
                        )
                    )
                    | models.Q(
                        event_type="INVALIDATION",
                        replacement_odometer__isnull=True,
                        replacement_hours__isnull=True,
                    )
                ),
                name="reading_event_replacement",
            ),
        ),
        migrations.RunSQL(sql=_install(TRIGGERS), reverse_sql=_install(RULES.TRIGGERS)),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_maintenance_readings),
    ]
