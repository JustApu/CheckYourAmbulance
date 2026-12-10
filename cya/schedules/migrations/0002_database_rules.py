"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys and triggers. They were copied from a
database migrated through the old chain, and a database built from the new migrations was compared
with it (the PR for #501 records the comparison). The SPEC and design notes cited in the old
migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "schedule_rule",
        "schedule_actor_org",
        "ALTER TABLE `schedule_rule` ADD CONSTRAINT `schedule_actor_org` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "schedule_rule",
        "schedule_command_org",
        "ALTER TABLE `schedule_rule` ADD CONSTRAINT `schedule_command_org` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_schedule_rule_bd": "CREATE TRIGGER cya_schedule_rule_bd BEFORE DELETE ON schedule_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable schedule revision'",
    "cya_schedule_rule_bi": r"""CREATE TRIGGER cya_schedule_rule_bi BEFORE INSERT ON schedule_rule FOR EACH ROW
    BEGIN
      IF NEW.revision <> (SELECT COALESCE(MAX(s.revision),0)+1 FROM schedule_rule s
        WHERE s.organization_id=NEW.organization_id AND BINARY s.slot=BINARY NEW.slot)
        OR EXISTS (SELECT 1 FROM schedule_rule s WHERE s.organization_id=NEW.organization_id
          AND BINARY s.slot=BINARY NEW.slot AND s.effective_at >= NEW.effective_at)
      THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule revision order'; END IF;
      IF BINARY NEW.slot NOT REGEXP '^[a-z0-9][a-z0-9-]{0,99}$'
        OR BINARY NEW.id NOT REGEXP '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
        OR JSON_TYPE(NEW.actor_roles_at_time) <> 'ARRAY'
        OR JSON_LENGTH(NEW.actor_roles_at_time) > 4
        OR NOT JSON_CONTAINS('["CREW","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]', NEW.actor_roles_at_time)
        OR (NEW.actor_user_id IS NULL AND JSON_LENGTH(NEW.actor_roles_at_time) <> 0)
      THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid schedule identity'; END IF;
      IF BINARY NEW.recurrence NOT IN ('DAILY','WEEKDAY','WEEKEND','INTERVAL')
        OR NEW.wall_time < '00:00:00' OR NEW.wall_time >= '24:00:00'
        OR NEW.early_seconds > 2147483647 OR NEW.grace_seconds > 2147483647
        OR NEW.interval_days > 2147483647
      THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid schedule parameters'; END IF;
      IF NOT EXISTS (SELECT 1 FROM command_receipt c WHERE c.id=NEW.command_id
        AND c.organization_id=NEW.organization_id
        AND c.actor_user_id <=> NEW.actor_user_id
        AND c.recorded_at=NEW.recorded_at
        AND (c.command_type IN ('SCHEDULE_PUBLISH', 'SCHEDULE_SEED')
          OR (c.command_type = 'SCHEDULE_ZONE_CHANGE' AND c.actor_user_id IS NULL
            AND BINARY c.service_identity = 'operator.zone_change')))
      THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule evidence mismatch'; END IF;
      IF NOT EXISTS (SELECT 1 FROM organization o WHERE o.id=NEW.organization_id
        AND BINARY o.station_zone=BINARY NEW.zone)
      THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule station zone mismatch'; END IF;
    END""",
    "cya_schedule_rule_bu": "CREATE TRIGGER cya_schedule_rule_bu BEFORE UPDATE ON schedule_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable schedule revision'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_schedules's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_schedules").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_schedules while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_schedules", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
