"""Keys from maintenance work to vehicles, readings and problems (SPEC 19.0.0 MWK-1, MWK-7, #808)."""

from django.db import migrations, router

KEYS = (
    ("maintenance_work", "maint_work_vehicle_org_fk", "vehicle_id", "vehicle"),
    ("maintenance_work_draft", "maint_work_d_vehicle_org_fk", "vehicle_id", "vehicle"),
    (
        "maintenance_work_version",
        "maint_work_v_odometer_org_fk",
        "odometer_reading_id",
        "odometer_entry",
    ),
    (
        "maintenance_work_version",
        "maint_work_v_hours_org_fk",
        "hours_reading_id",
        "engine_hours_entry",
    ),
    ("maintenance_work_problem_event", "maint_work_p_problem_org_fk", "problem_id", "deficiency"),
)


def _signal(condition, message):
    return (
        f"  IF {condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


def _not_the_works(table, column, target, *, reading):
    root = " AND e.root_entry_id=e.id" if reading else ""
    return (
        f"NEW.{column} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {target} e "
        "JOIN maintenance_work w ON w.id=NEW.work_id AND w.organization_id=NEW.organization_id "
        f"WHERE e.id=NEW.{column} AND e.organization_id=w.organization_id "
        f"AND e.vehicle_id=w.vehicle_id{root})"
    )


TRIGGERS = {
    "cya_maint_work_v_readings_bi": (
        "CREATE TRIGGER `cya_maint_work_v_readings_bi` BEFORE INSERT ON "
        "`maintenance_work_version`\nFOR EACH ROW BEGIN\n"
        + "".join(
            _signal(
                _not_the_works("maintenance_work_version", column, target, reading=True),
                "work names a reading of its own vehicle",
            )
            for column, target in (
                ("odometer_reading_id", "odometer_entry"),
                ("hours_reading_id", "engine_hours_entry"),
            )
        )
        + "END"
    ),
    "cya_maint_work_p_vehicle_bi": (
        "CREATE TRIGGER `cya_maint_work_p_vehicle_bi` BEFORE INSERT ON "
        "`maintenance_work_problem_event`\nFOR EACH ROW BEGIN\n"
        + _signal(
            _not_the_works(
                "maintenance_work_problem_event", "problem_id", "deficiency", reading=False
            ),
            "work links to problems of its own vehicle",
        )
        + "END"
    ),
}


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table in ("maintenance_work", "maintenance_work_draft"):
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}`)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {table} holds rows (issue #808)"
                )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0002_database_rules_reset"),
        ("cya_maintenance", "0006_maintenance_work_rules"),
        ("cya_module_links", "0002_maintenance_rule_vehicle"),
        ("cya_odometer", "0004_maintenance_readings"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name, column, target in KEYS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _column, _target in reversed(KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
