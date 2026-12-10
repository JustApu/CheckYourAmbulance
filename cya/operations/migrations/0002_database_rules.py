"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, CHECK constraints, and triggers. They were
copied from a database migrated through the old chain, and a database built from the new migrations
was compared with it (the PR for #501 records the comparison). The SPEC and design notes cited in
the old migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "status_request",
        "cya_ops_status_request_actor_user_id_org_fk",
        "ALTER TABLE `status_request` ADD CONSTRAINT `cya_ops_status_request_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "status_request",
        "cya_ops_status_request_command_id_org_fk",
        "ALTER TABLE `status_request` ADD CONSTRAINT `cya_ops_status_request_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "status_request",
        "cya_ops_status_request_request_id_org_fk",
        "ALTER TABLE `status_request` ADD CONSTRAINT `cya_ops_status_request_request_id_org_fk` FOREIGN KEY (organization_id,request_id) REFERENCES `status_request` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "status_request",
        "cya_ops_status_request_vehicle_id_org_fk",
        "ALTER TABLE `status_request` ADD CONSTRAINT `cya_ops_status_request_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_activity_event` ADD CONSTRAINT `cya_ops_vehicle_activity_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_command_id_org_fk",
        "ALTER TABLE `vehicle_activity_event` ADD CONSTRAINT `cya_ops_vehicle_activity_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_prior_event_id_org_fk",
        "ALTER TABLE `vehicle_activity_event` ADD CONSTRAINT `cya_ops_vehicle_activity_event_prior_event_id_org_fk` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `vehicle_activity_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_activity_event` ADD CONSTRAINT `cya_ops_vehicle_activity_event_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_command_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_from_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_from_vehicle_id_org_fk` FOREIGN KEY (organization_id,from_vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_person_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_person_id_org_fk` FOREIGN KEY (organization_id,person_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_prior_event_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_prior_event_id_org_fk` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `vehicle_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_assignment_event` ADD CONSTRAINT `cya_ops_vehicle_assignment_event_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_limit",
        "cya_ops_vehicle_assignment_limit_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_assignment_limit` ADD CONSTRAINT `cya_ops_vehicle_assignment_limit_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_assignment_limit",
        "cya_ops_vehicle_assignment_limit_command_id_org_fk",
        "ALTER TABLE `vehicle_assignment_limit` ADD CONSTRAINT `cya_ops_vehicle_assignment_limit_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_status_event` ADD CONSTRAINT `cya_ops_vehicle_status_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_command_id_org_fk",
        "ALTER TABLE `vehicle_status_event` ADD CONSTRAINT `cya_ops_vehicle_status_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_prior_event_id_org_fk",
        "ALTER TABLE `vehicle_status_event` ADD CONSTRAINT `cya_ops_vehicle_status_event_prior_event_id_org_fk` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `vehicle_status_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_status_event` ADD CONSTRAINT `cya_ops_vehicle_status_event_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "status_request",
        "cya_ops_status_request_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "status_request",
        "cya_ops_status_request_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_activity_event",
        "cya_ops_vehicle_activity_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_assignment_event",
        "cya_ops_vehicle_assignment_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_assignment_limit",
        "cya_ops_vehicle_assignment_limit_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_assignment_limit",
        "cya_ops_vehicle_assignment_limit_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_status_event",
        "cya_ops_vehicle_status_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_status_request_bd": "CREATE TRIGGER cya_status_request_bd BEFORE DELETE ON status_request FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_status_request_bi": r"""CREATE TRIGGER cya_status_request_bi BEFORE INSERT ON status_request
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('STATUS_REQUEST', 'STATUS_REQUEST_DECIDE')) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'request receipt attribution mismatch';
END IF;
IF NEW.request_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM status_request q WHERE q.id=NEW.request_id AND q.organization_id=NEW.organization_id
 AND q.vehicle_id=NEW.vehicle_id AND q.action='REQUEST'
 AND q.requested_status=NEW.requested_status AND q.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'request decision mismatch'; END IF;
IF NEW.action='APPROVE' AND NOT EXISTS (
 SELECT 1 FROM vehicle_status_event e WHERE e.command_id=NEW.command_id
 AND e.vehicle_id=NEW.vehicle_id AND e.status=NEW.requested_status)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'approval without matching status event'; END IF;
END""",
    "cya_status_request_bu": "CREATE TRIGGER cya_status_request_bu BEFORE UPDATE ON status_request FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_activity_event_bd": "CREATE TRIGGER cya_vehicle_activity_event_bd BEFORE DELETE ON vehicle_activity_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_activity_event_bi": r"""CREATE TRIGGER cya_vehicle_activity_event_bi BEFORE INSERT ON vehicle_activity_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND ((NEW.basis='CHANGE' AND r.command_type IN ('VEHICLE_CREATE','VEHICLE_IMPORT','VEHICLE_ACTIVE_SET','VEHICLE_DUPLICATE'))
  OR (NEW.basis='BASELINE' AND r.command_type='VEHICLE_ACTIVITY_BASELINE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'activity receipt attribution mismatch'; END IF;
IF NEW.basis='BASELINE' AND EXISTS (
 SELECT 1 FROM vehicle_activity_event e WHERE e.organization_id=NEW.organization_id AND e.vehicle_id=NEW.vehicle_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'activity baseline after events'; END IF;
IF NEW.prior_event_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM vehicle_activity_event e WHERE e.id=NEW.prior_event_id AND e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND e.sequence=NEW.sequence-1 AND e.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'activity chain mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM vehicle v WHERE v.id=NEW.vehicle_id AND v.organization_id=NEW.organization_id
 AND v.active=NEW.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'activity disagrees with the vehicle'; END IF;
END""",
    "cya_vehicle_activity_event_bu": "CREATE TRIGGER cya_vehicle_activity_event_bu BEFORE UPDATE ON vehicle_activity_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_assignment_event_bd": "CREATE TRIGGER cya_vehicle_assignment_event_bd BEFORE DELETE ON vehicle_assignment_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_assignment_event_bi": r"""CREATE TRIGGER cya_vehicle_assignment_event_bi BEFORE INSERT ON vehicle_assignment_event
FOR EACH ROW BEGIN
DECLARE p_action VARCHAR(10);
DECLARE p_vehicle CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;
DECLARE p_ends DATETIME(6);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND ((NEW.action IN ('ASSIGN','MOVE') AND r.command_type='VEHICLE_ASSIGN')
  OR (NEW.action='EXTEND' AND r.command_type='VEHICLE_ASSIGNMENT_EXTEND')
  OR (NEW.action='END' AND NEW.end_reason='ENDED' AND r.command_type='VEHICLE_ASSIGNMENT_END')
  OR (NEW.action='END' AND NEW.end_reason='VEHICLE_INACTIVE'
   AND r.command_type='VEHICLE_ACTIVE_SET')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment receipt attribution mismatch'; END IF;
IF (NEW.source='SELF') <> (NEW.actor_user_id=NEW.person_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment source mismatch'; END IF;
IF NEW.prior_event_id IS NULL THEN
 IF EXISTS (SELECT 1 FROM vehicle_assignment_event e WHERE e.person_id=NEW.person_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment chain mismatch'; END IF;
ELSE
 SELECT e.action, e.vehicle_id, e.ends_at INTO p_action, p_vehicle, p_ends FROM vehicle_assignment_event e
  WHERE e.id=NEW.prior_event_id AND e.organization_id=NEW.organization_id AND e.person_id=NEW.person_id
  AND e.sequence=NEW.sequence-1 AND e.recorded_at<=NEW.recorded_at;
 IF p_action IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment chain mismatch'; END IF;
END IF;
IF NEW.action='ASSIGN' AND p_action IS NOT NULL AND p_action<>'END'
 AND p_ends>NEW.recorded_at
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'person already has a current assignment'; END IF;
IF NEW.action<>'ASSIGN' AND (p_action IS NULL OR p_action='END' OR p_ends<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'person has no current assignment'; END IF;
IF NEW.action='MOVE' AND NOT (NEW.from_vehicle_id <=> p_vehicle)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'move does not leave the current vehicle'; END IF;
IF NEW.action IN ('EXTEND','END') AND NOT (NEW.vehicle_id <=> p_vehicle)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment vehicle mismatch'; END IF;
IF NEW.action='EXTEND' AND NEW.ends_at<=p_ends
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'extension does not end later'; END IF;
IF NEW.action<>'END' AND NOT EXISTS (SELECT 1 FROM vehicle v WHERE v.id=NEW.vehicle_id
 AND v.organization_id=NEW.organization_id AND v.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment to an inactive vehicle'; END IF;
IF NEW.end_reason='VEHICLE_INACTIVE' AND NOT EXISTS (SELECT 1 FROM vehicle v
 WHERE v.id=NEW.vehicle_id AND v.organization_id=NEW.organization_id AND NOT v.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deactivation end on an active vehicle'; END IF;
END""",
    "cya_vehicle_assignment_event_bu": "CREATE TRIGGER cya_vehicle_assignment_event_bu BEFORE UPDATE ON vehicle_assignment_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_assignment_limit_bd": "CREATE TRIGGER cya_vehicle_assignment_limit_bd BEFORE DELETE ON vehicle_assignment_limit FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_assignment_limit_bi": r"""CREATE TRIGGER cya_vehicle_assignment_limit_bi BEFORE INSERT ON vehicle_assignment_limit
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='VEHICLE_ASSIGNMENT_LIMIT_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment limit receipt attribution mismatch'; END IF;
IF NEW.revision <> 1 + (SELECT COUNT(*) FROM vehicle_assignment_limit l WHERE l.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment limit revision mismatch'; END IF;
END""",
    "cya_vehicle_assignment_limit_bu": "CREATE TRIGGER cya_vehicle_assignment_limit_bu BEFORE UPDATE ON vehicle_assignment_limit FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_status_event_bd": "CREATE TRIGGER cya_vehicle_status_event_bd BEFORE DELETE ON vehicle_status_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_status_event_bi": r"""CREATE TRIGGER cya_vehicle_status_event_bi BEFORE INSERT ON vehicle_status_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('VEHICLE_STATUS_SET', 'STATUS_REQUEST_DECIDE')) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'status receipt attribution mismatch';
END IF;
IF NEW.prior_event_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM vehicle_status_event e WHERE e.id=NEW.prior_event_id AND e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND e.sequence=NEW.sequence-1 AND e.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'status chain mismatch'; END IF;
END""",
    "cya_vehicle_status_event_bu": "CREATE TRIGGER cya_vehicle_status_event_bu BEFORE UPDATE ON vehicle_status_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_operations's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_operations").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_operations while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_operations", "0001_initial"),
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
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
