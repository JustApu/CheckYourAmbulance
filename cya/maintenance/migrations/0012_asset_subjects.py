"""Rules, work and drafts of an asset instead of a vehicle (SPEC 19.0.0 MRL-1, MWK-1, #812)."""

import importlib

from django.db import migrations, models

import cya.accounts.fields

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")
WORK = importlib.import_module("cya.maintenance.migrations.0006_maintenance_work_rules")

# model: (table, constraint prefix)
SUBJECTS = {
    "maintenancerule": ("maintenance_rule", "maint_rule"),
    "maintenancework": ("maintenance_work", "maint_work"),
    "maintenanceworkdraft": ("maintenance_work_draft", "maint_work_d"),
}
ID_TYPE = "char(36) CHARACTER SET ascii COLLATE ascii_bin"
ONE_SUBJECT = models.Q(vehicle_id__isnull=False, asset_id__isnull=True) | models.Q(
    vehicle_id__isnull=True, asset_id__isnull=False
)


def _replaced(statement, old, new):
    """The same trigger with one condition changed; the rest stays as its migration wrote it."""
    if statement.count(old) != 1:
        raise RuntimeError("the trigger no longer holds the condition to change")
    return statement.replace(old, new)


RULE_VERSION = next(
    statement
    for statement in RULES.INSERT_TRIGGERS
    if "`cya_maintenance_rule_version_bi`" in statement
)
_VEHICLE_TEMPLATE = RULES._refuse(
    "NEW.source_template_id IS NOT NULL AND NOT EXISTS (SELECT 1 "
    "FROM maintenance_template t WHERE t.id=NEW.source_template_id "
    "AND t.organization_id=NEW.organization_id AND t.module='vehicle_maintenance')",
    "a vehicle rule needs a vehicle template",
)
_OWN_TEMPLATE = RULES._refuse(
    "NEW.source_template_id IS NOT NULL AND NOT EXISTS (SELECT 1 "
    "FROM maintenance_template t JOIN maintenance_rule m ON m.id=NEW.rule_id "
    "AND m.organization_id=NEW.organization_id WHERE t.id=NEW.source_template_id "
    "AND t.organization_id=NEW.organization_id AND BINARY t.module="
    "BINARY IF(m.asset_id IS NULL,'vehicle_maintenance','equipment_maintenance'))",
    "a rule needs a template of its own module",
) + RULES._refuse(
    # Assets have no readings (MRL-2). A margin without its interval is refused by a CHECK.
    "(NEW.distance_amount IS NOT NULL OR NEW.hours_amount IS NOT NULL "
    "OR NEW.start_odometer IS NOT NULL OR NEW.start_hours IS NOT NULL) "
    "AND EXISTS (SELECT 1 FROM maintenance_rule m WHERE m.id=NEW.rule_id "
    "AND m.organization_id=NEW.organization_id AND m.asset_id IS NOT NULL)",
    "an asset rule counts time only",
)
# One of the two ids is always NULL, so both comparisons have to treat NULL as a value.
TRIGGERS = {
    "cya_maintenance_rule_version_bi": (
        RULE_VERSION,
        _replaced(RULE_VERSION, _VEHICLE_TEMPLATE, _OWN_TEMPLATE),
    ),
    # Migration 0006 lists it as cya_maintenance_work_rule_bi; this is its name in the database.
    "cya_maintenance_completion_bi": (
        WORK.TRIGGERS["cya_maintenance_work_rule_bi"],
        _replaced(
            _replaced(
                WORK.TRIGGERS["cya_maintenance_work_rule_bi"],
                "m.vehicle_id=w.vehicle_id ",
                "m.vehicle_id<=>w.vehicle_id AND m.asset_id<=>w.asset_id ",
            ),
            "work completes rules of its own vehicle",
            "work completes rules of its own vehicle or asset",
        ),
    ),
    "cya_maintenance_work_draft_bu": (
        WORK.TRIGGERS["cya_maintenance_work_draft_bu"],
        _replaced(
            WORK.TRIGGERS["cya_maintenance_work_draft_bu"],
            "OR NEW.vehicle_id<>OLD.vehicle_id ",
            "OR NOT (NEW.vehicle_id<=>OLD.vehicle_id) OR NOT (NEW.asset_id<=>OLD.asset_id) ",
        ),
    ),
}


def refuse_reverse_with_assets(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model in SUBJECTS:
        rows = apps.get_model("cya_maintenance", model).objects.using(alias)
        if rows.filter(asset_id__isnull=False).exists():
            raise RuntimeError("cannot reverse asset maintenance while assets have records")


def _id(**options):
    return cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36, **options)


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0011_maintenance_alerts")]

    operations = [
        *(
            operation
            for model, (table, prefix) in SUBJECTS.items()
            for operation in (
                # AlterField would write the column without its collation, and the key to
                # the vehicle needs the same one on both sides.
                migrations.RunSQL(
                    sql=f"ALTER TABLE `{table}` MODIFY `vehicle_id` {ID_TYPE} NULL",
                    reverse_sql=f"ALTER TABLE `{table}` MODIFY `vehicle_id` {ID_TYPE} NOT NULL",
                    state_operations=[migrations.AlterField(model, "vehicle_id", _id(null=True))],
                ),
                migrations.AddField(model, "asset_id", _id(null=True)),
                migrations.AddConstraint(
                    model,
                    models.CheckConstraint(condition=ONE_SUBJECT, name=f"{prefix}_subject"),
                ),
            )
        ),
        migrations.AddConstraint(
            "maintenanceworkdraft",
            models.CheckConstraint(
                condition=models.Q(asset_id__isnull=True)
                | models.Q(odometer__isnull=True, hours__isnull=True),
                name="maint_work_d_asset_time",
            ),
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{prefix}_asset_id_uuid` "
                f"CHECK (cast(`asset_id` as char charset binary) regexp {RULES.UUID})"
                for table, prefix in SUBJECTS.values()
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{prefix}_asset_id_uuid`"
                for table, prefix in SUBJECTS.values()
            ],
        ),
        migrations.RunSQL(
            sql=[
                statement
                for name, (_before, after) in TRIGGERS.items()
                for statement in (f"DROP TRIGGER `{name}`", after)
            ],
            reverse_sql=[
                statement
                for name, (before, _after) in TRIGGERS.items()
                for statement in (f"DROP TRIGGER `{name}`", before)
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_assets),
    ]
