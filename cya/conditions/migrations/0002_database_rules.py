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
        "conditional_rule",
        "cond_rule_actor_org_fk",
        "ALTER TABLE `conditional_rule` ADD CONSTRAINT `cond_rule_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "conditional_rule",
        "cond_rule_cmd_org_fk",
        "ALTER TABLE `conditional_rule` ADD CONSTRAINT `cond_rule_cmd_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_determination",
        "ob_det_actor_org_fk",
        "ALTER TABLE `obligation_determination` ADD CONSTRAINT `ob_det_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_determination",
        "ob_det_cmd_org_fk",
        "ALTER TABLE `obligation_determination` ADD CONSTRAINT `ob_det_cmd_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_determination",
        "ob_det_prior_org_fk",
        "ALTER TABLE `obligation_determination` ADD CONSTRAINT `ob_det_prior_org_fk` FOREIGN KEY (organization_id,prior_determination_id) REFERENCES `obligation_determination` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_determination",
        "ob_det_rule_org_fk",
        "ALTER TABLE `obligation_determination` ADD CONSTRAINT `ob_det_rule_org_fk` FOREIGN KEY (organization_id,rule_id) REFERENCES `conditional_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "roster_member",
        "roster_member_snap_org_fk",
        "ALTER TABLE `roster_member` ADD CONSTRAINT `roster_member_snap_org_fk` FOREIGN KEY (organization_id,snapshot_id) REFERENCES `roster_snapshot` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "roster_snapshot",
        "roster_snap_actor_org_fk",
        "ALTER TABLE `roster_snapshot` ADD CONSTRAINT `roster_snap_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "roster_snapshot",
        "roster_snap_cmd_org_fk",
        "ALTER TABLE `roster_snapshot` ADD CONSTRAINT `roster_snap_cmd_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_roster_correction",
        "sess_corr_actor_org_fk",
        "ALTER TABLE `session_roster_correction` ADD CONSTRAINT `sess_corr_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_roster_correction",
        "sess_corr_cmd_org_fk",
        "ALTER TABLE `session_roster_correction` ADD CONSTRAINT `sess_corr_cmd_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_roster_correction",
        "sess_corr_resolves_org_fk",
        "ALTER TABLE `session_roster_correction` ADD CONSTRAINT `sess_corr_resolves_org_fk` FOREIGN KEY (organization_id,resolves_correction_id) REFERENCES `session_roster_correction` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "session_roster_correction",
        "sess_corr_snap_org_fk",
        "ALTER TABLE `session_roster_correction` ADD CONSTRAINT `sess_corr_snap_org_fk` FOREIGN KEY (organization_id,snapshot_id) REFERENCES `roster_snapshot` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "conditional_rule",
        "conditional_rule_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "obligation_determination",
        "obligation_determination_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "roster_member",
        "roster_member_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "roster_snapshot",
        "roster_snapshot_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "session_roster_correction",
        "session_roster_correction_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_conditional_rule_bd": "CREATE TRIGGER `cya_conditional_rule_bd` BEFORE DELETE ON `conditional_rule` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_conditional_rule_bi": r"""CREATE TRIGGER cya_conditional_rule_bi BEFORE INSERT ON conditional_rule
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.actor_user_id IS NOT NULL
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type='CONDITIONAL_RULE_PUBLISH')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'conditional_rule receipt attribution mismatch'; END IF;
END""",
    "cya_conditional_rule_bu": "CREATE TRIGGER `cya_conditional_rule_bu` BEFORE UPDATE ON `conditional_rule` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_obligation_determination_bd": "CREATE TRIGGER `cya_obligation_determination_bd` BEFORE DELETE ON `obligation_determination` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_obligation_determination_bi": r"""CREATE TRIGGER cya_obligation_determination_bi BEFORE INSERT ON obligation_determination
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type IN (
  'RECORD_OBLIGATION_DETERMINATION',
  'INGEST_ROSTER_SNAPSHOT',
  'INGEST_ROSTER_UNAVAILABLE',
  'RECORD_SESSION_ROSTER_CORRECTION',
  'OBLIGATIONS_RECONCILE',
  'SUPERVISOR_COMPLETE_UNABLE',
  'SUPERVISOR_COMPLETION_INVALIDATION', 'CHECK_CORRECTION', 'CHECK_INVALIDATION', 'PAPER_ENTRY_BATCH_INVALIDATION', 'SCHEDULE_ZONE_CHANGE'
 ))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'obligation_determination receipt attribution mismatch'; END IF;
IF NEW.determination_type='SUPERVISOR_COMPLETED' AND (
 NEW.explanation IS NULL OR TRIM(NEW.explanation)='' OR NEW.actor_user_id IS NULL
 OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
  OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
 OR JSON_TYPE(JSON_EXTRACT(NEW.evaluated_inputs,'$.check_id')) IS NULL
 OR NOT EXISTS (SELECT 1 FROM obligation o JOIN check_record c
  ON c.organization_id=o.organization_id
  JOIN check_obligation_link l ON l.check_id=c.id AND l.obligation_id=NEW.obligation_id
   AND l.recorded_at<=NEW.recorded_at
  WHERE o.id=NEW.obligation_id AND o.organization_id=NEW.organization_id
   AND NEW.vehicle_id=o.vehicle_id AND NEW.due_at=o.due_at
   AND c.id=JSON_UNQUOTE(JSON_EXTRACT(NEW.evaluated_inputs,'$.check_id'))
   AND c.organization_id=NEW.organization_id AND c.outcome='UNABLE_TO_INSPECT'
   AND c.recorded_at<=NEW.recorded_at
   AND NOT EXISTS (SELECT 1 FROM check_record n WHERE n.predecessor_check_id=c.id
    AND n.recorded_at<=NEW.recorded_at)
   AND NOT EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=c.root_check_id
    AND e.event_type='INVALIDATION' AND e.recorded_at<=NEW.recorded_at))
 OR (NEW.prior_determination_id IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM obligation_determination p WHERE p.id=NEW.prior_determination_id
   AND p.organization_id=NEW.organization_id AND p.obligation_id=NEW.obligation_id
   AND (p.determination_type='INVALIDATED' OR (p.determination_type='SUPERSEDED'
 AND EXISTS (SELECT 1 FROM obligation_determination origin
  WHERE origin.id=p.prior_determination_id AND origin.organization_id=p.organization_id
   AND origin.obligation_id=p.obligation_id AND origin.determination_type='SUPERVISOR_COMPLETED'))))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='invalid supervisor completion'; END IF;
IF NEW.determination_type='INVALIDATED' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.command_type IN ('CHECK_INVALIDATION','PAPER_ENTRY_BATCH_INVALIDATION')) AND (
 NEW.explanation IS NULL OR TRIM(NEW.explanation)=''
 OR NOT EXISTS (SELECT 1 FROM obligation_determination p
  WHERE p.id=NEW.prior_determination_id AND p.organization_id=NEW.organization_id
   AND p.obligation_id=NEW.obligation_id AND p.determination_type='SUPERVISOR_COMPLETED'
   AND p.vehicle_id <=> NEW.vehicle_id AND p.due_at <=> NEW.due_at)
 OR NOT JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='invalid completion invalidation'; END IF;
IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type IN ('CHECK_CORRECTION','CHECK_INVALIDATION','PAPER_ENTRY_BATCH_INVALIDATION')) AND (
 NEW.explanation IS NULL OR TRIM(NEW.explanation)=''
 OR NOT EXISTS (
 SELECT 1 FROM obligation_determination p
 JOIN determination_check dc ON dc.determination_id=p.id
 JOIN check_record c ON c.id=dc.check_id
 JOIN check_event e ON e.root_check_id=c.root_check_id
 JOIN command_receipt r ON r.id=NEW.command_id
 WHERE p.id=NEW.prior_determination_id AND p.organization_id=NEW.organization_id
  AND p.obligation_id=NEW.obligation_id AND p.determination_type='SUPERVISOR_COMPLETED'
  AND p.vehicle_id <=> NEW.vehicle_id AND p.due_at <=> NEW.due_at
  AND p.recorded_at<=NEW.recorded_at
  AND dc.organization_id=NEW.organization_id AND c.organization_id=NEW.organization_id
  AND c.outcome='UNABLE_TO_INSPECT' AND e.organization_id=NEW.organization_id
  AND e.id=JSON_UNQUOTE(JSON_EXTRACT(NEW.evaluated_inputs,'$.check_event_id'))
  AND c.root_check_id=JSON_UNQUOTE(JSON_EXTRACT(NEW.evaluated_inputs,'$.root_check_id'))
  AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at
  AND e.actor_user_id=NEW.actor_user_id AND e.actor_roles_at_time=NEW.actor_roles_at_time
  AND NOT EXISTS (SELECT 1 FROM obligation_determination child
   WHERE child.prior_determination_id=p.id)
  AND ((r.command_type IN ('CHECK_INVALIDATION','PAPER_ENTRY_BATCH_INVALIDATION') AND e.event_type='INVALIDATION'
    AND NEW.determination_type='INVALIDATED')
   OR (r.command_type='CHECK_CORRECTION' AND e.event_type='CORRECTION'
    AND NEW.determination_type='SUPERSEDED' AND EXISTS (
     SELECT 1 FROM check_record replacement WHERE replacement.id=e.replacement_check_id
      AND replacement.outcome IN ('PASSED','FAILED'))))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='completion check event mismatch'; END IF;
IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type='SCHEDULE_ZONE_CHANGE') AND (
 NEW.determination_type <> 'SUPERSEDED' OR NEW.explanation IS NULL OR TRIM(NEW.explanation)=''
 OR NEW.prior_determination_id IS NOT NULL
 OR EXISTS (SELECT 1 FROM obligation_determination d
  WHERE d.organization_id=NEW.organization_id AND d.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM check_obligation_link l
  WHERE l.organization_id=NEW.organization_id AND l.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM seal_inspection_obligation s
  WHERE s.organization_id=NEW.organization_id AND s.obligation_id=NEW.obligation_id)
 OR EXISTS (SELECT 1 FROM seal_substitution_obligation s
  WHERE s.organization_id=NEW.organization_id AND s.obligation_id=NEW.obligation_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='invalid zone change retirement'; END IF;
END""",
    "cya_obligation_determination_bu": "CREATE TRIGGER `cya_obligation_determination_bu` BEFORE UPDATE ON `obligation_determination` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_roster_member_bd": "CREATE TRIGGER `cya_roster_member_bd` BEFORE DELETE ON `roster_member` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_roster_member_bu": "CREATE TRIGGER `cya_roster_member_bu` BEFORE UPDATE ON `roster_member` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_roster_snapshot_bd": "CREATE TRIGGER `cya_roster_snapshot_bd` BEFORE DELETE ON `roster_snapshot` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_roster_snapshot_bi": r"""CREATE TRIGGER cya_roster_snapshot_bi BEFORE INSERT ON roster_snapshot
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type IN ('INGEST_ROSTER_SNAPSHOT', 'INGEST_ROSTER_UNAVAILABLE', 'RECORD_SESSION_ROSTER_CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'roster_snapshot receipt attribution mismatch'; END IF;
END""",
    "cya_roster_snapshot_bu": "CREATE TRIGGER `cya_roster_snapshot_bu` BEFORE UPDATE ON `roster_snapshot` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_roster_correction_bd": "CREATE TRIGGER `cya_session_roster_correction_bd` BEFORE DELETE ON `session_roster_correction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_session_roster_correction_bi": r"""CREATE TRIGGER cya_session_roster_correction_bi BEFORE INSERT ON session_roster_correction
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.actor_user_id IS NOT NULL
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type='RECORD_SESSION_ROSTER_CORRECTION')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'session_roster_correction receipt attribution mismatch'; END IF;
END""",
    "cya_session_roster_correction_bu": "CREATE TRIGGER `cya_session_roster_correction_bu` BEFORE UPDATE ON `session_roster_correction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_conditions's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_conditions").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_conditions while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_conditions", "0001_initial"),
        ("cya_core", "0001_initial"),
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
