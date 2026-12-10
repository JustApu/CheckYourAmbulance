"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, the removal of single-column indexes the
composite keys cover, CHECK constraints, and triggers. They were copied from a database migrated
through the old chain, and a database built from the new migrations was compared with it (the PR
for #501 records the comparison). The SPEC and design notes cited in the old migrations still
describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "inspection_session",
        "cya_sess_org_fk_01",
        "ALTER TABLE `inspection_session` ADD CONSTRAINT `cya_sess_org_fk_01` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_session",
        "cya_sess_org_fk_02",
        "ALTER TABLE `inspection_session` ADD CONSTRAINT `cya_sess_org_fk_02` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_session",
        "cya_sess_org_fk_03",
        "ALTER TABLE `inspection_session` ADD CONSTRAINT `cya_sess_org_fk_03` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_session",
        "cya_sess_org_fk_04",
        "ALTER TABLE `inspection_session` ADD CONSTRAINT `cya_sess_org_fk_04` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_org_fk_09",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_org_fk_09` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_org_fk_10",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_org_fk_10` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_org_fk_11",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_org_fk_11` FOREIGN KEY (organization_id,session_id) REFERENCES `inspection_session` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_org_fk_12",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_org_fk_12` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `session_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_org_fk_13",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_org_fk_13` FOREIGN KEY (organization_id,persisted_activity_command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_event",
        "cya_sess_prior_anchor_fk",
        "ALTER TABLE `session_event` ADD CONSTRAINT `cya_sess_prior_anchor_fk` FOREIGN KEY (prior_event_id,session_id) REFERENCES `session_event` (id,session_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_participant",
        "cya_sess_org_fk_05",
        "ALTER TABLE `session_participant` ADD CONSTRAINT `cya_sess_org_fk_05` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_participant",
        "cya_sess_org_fk_06",
        "ALTER TABLE `session_participant` ADD CONSTRAINT `cya_sess_org_fk_06` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_participant",
        "cya_sess_org_fk_07",
        "ALTER TABLE `session_participant` ADD CONSTRAINT `cya_sess_org_fk_07` FOREIGN KEY (organization_id,session_id) REFERENCES `inspection_session` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_participant",
        "cya_sess_org_fk_08",
        "ALTER TABLE `session_participant` ADD CONSTRAINT `cya_sess_org_fk_08` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_projection",
        "cya_sess_org_fk_14",
        "ALTER TABLE `session_projection` ADD CONSTRAINT `cya_sess_org_fk_14` FOREIGN KEY (organization_id,session_id) REFERENCES `inspection_session` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_projection",
        "cya_sess_org_fk_15",
        "ALTER TABLE `session_projection` ADD CONSTRAINT `cya_sess_org_fk_15` FOREIGN KEY (organization_id,last_activity_command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_projection",
        "cya_sess_org_fk_16",
        "ALTER TABLE `session_projection` ADD CONSTRAINT `cya_sess_org_fk_16` FOREIGN KEY (organization_id,last_applied_event_id) REFERENCES `session_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_projection",
        "cya_sess_projection_anchor_fk",
        "ALTER TABLE `session_projection` ADD CONSTRAINT `cya_sess_projection_anchor_fk` FOREIGN KEY (last_applied_event_id,session_id) REFERENCES `session_event` (id,session_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_resume_limit",
        "cya_sess_session_resume_limit_actor_user_id_org_fk",
        "ALTER TABLE `session_resume_limit` ADD CONSTRAINT `cya_sess_session_resume_limit_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_resume_limit",
        "cya_sess_session_resume_limit_command_id_org_fk",
        "ALTER TABLE `session_resume_limit` ADD CONSTRAINT `cya_sess_session_resume_limit_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that recreates it): the index InnoDB made for a Django
# single-column foreign key. A composite key above starts with the same column, and
# InnoDB drops such an index itself once that key exists, hence IF EXISTS.
REDUNDANT_INDEXES = [
    (
        "session_projection",
        "session_projection_last_applied_event_i_9df00915_fk_session_e",
        "CREATE INDEX IF NOT EXISTS `session_projection_last_applied_event_i_9df00915_fk_session_e` ON `session_projection` (`last_applied_event_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "inspection_session",
        "cya_sess_inspection_session_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inspection_session",
        "cya_sess_inspection_session_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "session_event",
        "cya_sess_session_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "session_event",
        "cya_sess_session_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "session_participant",
        "cya_sess_session_participant_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "session_participant",
        "cya_sess_session_participant_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "session_projection",
        "cya_sess_session_projection_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "session_resume_limit",
        "cya_sess_session_resume_limit_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "session_resume_limit",
        "cya_sess_session_resume_limit_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_inspection_session_bi": r"""CREATE TRIGGER cya_inspection_session_bi BEFORE INSERT ON inspection_session
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SESSION_OPEN_OR_JOIN') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session receipt attribution mismatch'; END IF;
IF NEW.opened_at > NEW.recorded_at THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session opened after recording'; END IF;
IF NOT EXISTS (SELECT 1 FROM checklist_publication p
 WHERE p.organization_id=NEW.organization_id AND p.checklist_version_id=NEW.checklist_version_id
 AND p.effective_at<=NEW.opened_at AND p.recorded_at<=NEW.opened_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session version is not published at open'; END IF;
IF NEW.resume_limit_hours <> COALESCE((SELECT l.hours FROM session_resume_limit l WHERE l.organization_id=NEW.organization_id ORDER BY l.revision DESC LIMIT 1), 6)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session resume limit is not the current limit'; END IF;
END""",
    "cya_inspection_session_immutable_bu": "CREATE TRIGGER cya_inspection_session_immutable_bu BEFORE UPDATE ON inspection_session FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) OR NOT (BINARY OLD.command_id <=> BINARY NEW.command_id) OR NOT (BINARY OLD.recorded_at <=> BINARY NEW.recorded_at) OR NOT (BINARY OLD.actor_user_id <=> BINARY NEW.actor_user_id) OR NOT (BINARY OLD.actor_roles_at_time <=> BINARY NEW.actor_roles_at_time) OR NOT (BINARY OLD.vehicle_id <=> BINARY NEW.vehicle_id) OR NOT (BINARY OLD.checklist_version_id <=> BINARY NEW.checklist_version_id) OR NOT (BINARY OLD.opened_at <=> BINARY NEW.opened_at) OR NOT (BINARY OLD.resume_limit_hours <=> BINARY NEW.resume_limit_hours) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable session header'; END IF; END",
    "cya_session_event_bd": "CREATE TRIGGER cya_session_event_bd BEFORE DELETE ON session_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_event_bi": r"""CREATE TRIGGER cya_session_event_bi BEFORE INSERT ON session_event
FOR EACH ROW BEGIN
DECLARE v_activity DATETIME(6);
DECLARE v_deadline DATETIME(6);
SET v_activity = GREATEST(
  COALESCE((SELECT MAX(a.effective_at) FROM session_event a WHERE a.session_id=NEW.session_id
   AND a.persisted_activity_command_id IS NOT NULL), '1000-01-01 00:00:00.000000'),
  COALESCE((SELECT MAX(c.recorded_at) FROM check_record c WHERE c.session_id=NEW.session_id),
   '1000-01-01 00:00:00.000000'));
SET v_deadline = GREATEST((SELECT s.opened_at + INTERVAL s.resume_limit_hours HOUR
 FROM inspection_session s WHERE s.id=NEW.session_id), v_activity);
IF NEW.event_type IN ('AUTO_INCOMPLETE','DEADLINE_INCOMPLETE') THEN
 IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id IS NULL
 AND r.service_identity='worker.session_auto_close' AND r.recorded_at=NEW.recorded_at
 AND r.command_type='SESSION_AUTO_CLOSE') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session event receipt mismatch'; END IF;
 IF NEW.event_type='AUTO_INCOMPLETE' AND (NEW.effective_at <> v_activity
  + INTERVAL 6 HOUR OR v_activity + INTERVAL 6 HOUR > v_deadline)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'auto-close instant is not the last activity plus the inactivity limit'; END IF;
 IF NEW.event_type='DEADLINE_INCOMPLETE' AND (NEW.effective_at <> v_deadline
  OR v_activity + INTERVAL 6 HOUR <= v_deadline)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deadline close instant is not the effective resume deadline'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type=CASE NEW.event_type WHEN 'OPEN' THEN 'SESSION_OPEN_OR_JOIN' WHEN 'JOIN' THEN 'SESSION_OPEN_OR_JOIN' WHEN 'REOPEN' THEN 'SESSION_REOPEN' WHEN 'END_CLOSED' THEN 'SESSION_END' WHEN 'END_INCOMPLETE' THEN 'SESSION_END' END) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session event receipt mismatch'; END IF;
 IF NOT EXISTS (SELECT 1 FROM session_participant p
  WHERE p.organization_id=NEW.organization_id AND p.session_id=NEW.session_id
  AND p.user_id=NEW.actor_user_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session actor is not a participant'; END IF;
END IF;
IF NEW.event_type IN ('JOIN','REOPEN') AND NEW.recorded_at >= v_deadline
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session has reached its resume deadline'; END IF;
IF NEW.event_type IN ('OPEN','REOPEN') THEN
 SELECT v.id INTO @cya_session_vehicle_lock FROM vehicle v
  WHERE v.id=(SELECT s.vehicle_id FROM inspection_session s WHERE s.id=NEW.session_id)
  FOR UPDATE;
 IF EXISTS (
 SELECT 1 FROM inspection_session me
 JOIN checklist_version mv ON mv.id=me.checklist_version_id
 JOIN inspection_session o ON o.organization_id=me.organization_id
  AND o.vehicle_id=me.vehicle_id AND o.id<>me.id
 JOIN checklist_version ov ON ov.id=o.checklist_version_id AND ov.template_id=mv.template_id
 WHERE me.id=NEW.session_id AND me.organization_id=NEW.organization_id
 AND (SELECT e.event_type FROM session_event e WHERE e.session_id=o.id
  ORDER BY e.sequence DESC LIMIT 1) IN ('OPEN','JOIN','REOPEN')
 AND NEW.recorded_at < LEAST(GREATEST(
  COALESCE((SELECT MAX(a.effective_at) FROM session_event a WHERE a.session_id=o.id
   AND a.persisted_activity_command_id IS NOT NULL), '1000-01-01 00:00:00.000000'),
  COALESCE((SELECT MAX(c.recorded_at) FROM check_record c WHERE c.session_id=o.id),
   '1000-01-01 00:00:00.000000')) + INTERVAL 6 HOUR,
  GREATEST(o.opened_at + INTERVAL o.resume_limit_hours HOUR, GREATEST(
  COALESCE((SELECT MAX(a.effective_at) FROM session_event a WHERE a.session_id=o.id
   AND a.persisted_activity_command_id IS NOT NULL), '1000-01-01 00:00:00.000000'),
  COALESCE((SELECT MAX(c.recorded_at) FROM check_record c WHERE c.session_id=o.id),
   '1000-01-01 00:00:00.000000')))))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'another session of this vehicle checklist is in progress'; END IF;
END IF;
IF NEW.effective_at > NEW.recorded_at THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session event is future dated'; END IF;
IF NEW.persisted_activity_command_id IS NOT NULL
 AND NEW.persisted_activity_command_id<>NEW.command_id
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session activity receipt mismatch'; END IF;
IF NEW.sequence=1 THEN
 IF NEW.event_type<>'OPEN' OR NEW.prior_event_id IS NOT NULL OR NOT EXISTS (
  SELECT 1 FROM inspection_session s WHERE s.id=NEW.session_id
  AND s.organization_id=NEW.organization_id AND s.command_id=NEW.command_id
  AND s.opened_at=NEW.effective_at)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first session event must open its header'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM session_event p WHERE p.id=NEW.prior_event_id
  AND p.organization_id=NEW.organization_id AND p.session_id=NEW.session_id
  AND p.sequence=NEW.sequence-1 AND p.effective_at<=NEW.effective_at
  AND p.recorded_at<=NEW.recorded_at
  AND ((NEW.event_type IN ('JOIN','END_CLOSED','END_INCOMPLETE','AUTO_INCOMPLETE','DEADLINE_INCOMPLETE')
    AND p.event_type IN ('OPEN','JOIN','REOPEN'))
   OR (NEW.event_type='REOPEN' AND p.event_type IN ('END_CLOSED','END_INCOMPLETE',
    'AUTO_INCOMPLETE','DEADLINE_INCOMPLETE'))))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session event transition mismatch'; END IF;
END IF;
END""",
    "cya_session_event_bu": "CREATE TRIGGER cya_session_event_bu BEFORE UPDATE ON session_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_participant_bd": "CREATE TRIGGER cya_session_participant_bd BEFORE DELETE ON session_participant FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_participant_bi": r"""CREATE TRIGGER cya_session_participant_bi BEFORE INSERT ON session_participant
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SESSION_OPEN_OR_JOIN') OR NEW.user_id<>NEW.actor_user_id
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'participant attribution mismatch'; END IF;
END""",
    "cya_session_participant_bu": "CREATE TRIGGER cya_session_participant_bu BEFORE UPDATE ON session_participant FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_projection_immutable_bu": "CREATE TRIGGER cya_session_projection_immutable_bu BEFORE UPDATE ON session_projection FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) OR NOT (BINARY OLD.session_id <=> BINARY NEW.session_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable projection anchor'; END IF; END",
    "cya_session_resume_limit_bd": "CREATE TRIGGER cya_session_resume_limit_bd BEFORE DELETE ON session_resume_limit FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_resume_limit_bi": r"""CREATE TRIGGER cya_session_resume_limit_bi BEFORE INSERT ON session_resume_limit
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SESSION_RESUME_LIMIT_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resume limit receipt attribution mismatch'; END IF;
IF NEW.revision <> 1 + (SELECT COUNT(*) FROM session_resume_limit l WHERE l.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resume limit revision mismatch'; END IF;
END""",
    "cya_session_resume_limit_bu": "CREATE TRIGGER cya_session_resume_limit_bu BEFORE UPDATE ON session_resume_limit FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_inspections's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_inspections").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_inspections while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_inspections", "0001_initial"),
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
                f"DROP INDEX IF EXISTS `{name}` ON `{table}`"
                for table, name, _sql in REDUNDANT_INDEXES
            ],
            reverse_sql=[sql for _table, _name, sql in reversed(REDUNDANT_INDEXES)],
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
