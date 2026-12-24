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
        "check_event",
        "cya_check_event_actor_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_actor_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_event",
        "cya_check_event_receipt_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_receipt_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_event",
        "cya_check_event_replacement_batch_org_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_replacement_batch_org_fk` FOREIGN KEY (organization_id,replacement_paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_event",
        "cya_check_event_replacement_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_replacement_fk` FOREIGN KEY (organization_id,replacement_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_event",
        "cya_check_event_root_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_root_fk` FOREIGN KEY (organization_id,root_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_event",
        "cya_check_event_selected_fk",
        "ALTER TABLE `check_event` ADD CONSTRAINT `cya_check_event_selected_fk` FOREIGN KEY (organization_id,selected_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_obligation_link",
        "cya_check_link_actor_fk",
        "ALTER TABLE `check_obligation_link` ADD CONSTRAINT `cya_check_link_actor_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_obligation_link",
        "cya_check_link_check_fk",
        "ALTER TABLE `check_obligation_link` ADD CONSTRAINT `cya_check_link_check_fk` FOREIGN KEY (organization_id,check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_obligation_link",
        "cya_check_link_obligation_fk",
        "ALTER TABLE `check_obligation_link` ADD CONSTRAINT `cya_check_link_obligation_fk` FOREIGN KEY (organization_id,obligation_id) REFERENCES `obligation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_obligation_link",
        "cya_check_link_receipt_fk",
        "ALTER TABLE `check_obligation_link` ADD CONSTRAINT `cya_check_link_receipt_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_obligation_link",
        "cya_check_link_rule_fk",
        "ALTER TABLE `check_obligation_link` ADD CONSTRAINT `cya_check_link_rule_fk` FOREIGN KEY (organization_id,shared_rule_id) REFERENCES `shared_satisfaction_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_acknowledges_check_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_acknowledges_check_id_org_fk` FOREIGN KEY (organization_id,acknowledges_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_actor_user_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_basis_check_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_basis_check_id_org_fk` FOREIGN KEY (organization_id,basis_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_checklist_version_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_checklist_version_id_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_command_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_item_def_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_item_def_id_org_fk` FOREIGN KEY (organization_id,item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_item_def_pair_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_item_def_pair_fk` FOREIGN KEY (item_def_id,item_id) REFERENCES `checklist_item_def` (id,item_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_item_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_kit_event_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_kit_event_org_fk` FOREIGN KEY (organization_id,kit_assignment_event_id) REFERENCES `kit_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_kit_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_kitdefitem_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_kitdefitem_org_fk` FOREIGN KEY (organization_id,kit_definition_item_id) REFERENCES `kit_definition_item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_kitdefitem_pair_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_kitdefitem_pair_fk` FOREIGN KEY (kit_definition_item_id,item_id) REFERENCES `kit_definition_item` (id,item_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_kitreq_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_kitreq_org_fk` FOREIGN KEY (organization_id,kit_requirement_id) REFERENCES `vehicle_kit_requirement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_paper_batch_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_paper_batch_org_fk` FOREIGN KEY (organization_id,paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_predecessor_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_predecessor_org_fk` FOREIGN KEY (organization_id,predecessor_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_root_check_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_root_check_id_org_fk` FOREIGN KEY (organization_id,root_check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_session_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_session_id_org_fk` FOREIGN KEY (organization_id,session_id) REFERENCES `inspection_session` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_vehicle_id_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_record",
        "cya_check_record_verification_deficiency_org_fk",
        "ALTER TABLE `check_record` ADD CONSTRAINT `cya_check_record_verification_deficiency_org_fk` FOREIGN KEY (organization_id,verification_for_deficiency_id) REFERENCES `deficiency` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "determination_check",
        "cya_detcheck_check_org_fk",
        "ALTER TABLE `determination_check` ADD CONSTRAINT `cya_detcheck_check_org_fk` FOREIGN KEY (organization_id,check_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "determination_check",
        "cya_detcheck_det_org_fk",
        "ALTER TABLE `determination_check` ADD CONSTRAINT `cya_detcheck_det_org_fk` FOREIGN KEY (organization_id,determination_id) REFERENCES `obligation_determination` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "determination_check",
        "cya_detcheck_user_org_fk",
        "ALTER TABLE `determination_check` ADD CONSTRAINT `cya_detcheck_user_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_lock",
        "cya_item_lock_item_org_fk",
        "ALTER TABLE `item_lock` ADD CONSTRAINT `cya_item_lock_item_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_lock",
        "cya_item_lock_vehicle_org_fk",
        "ALTER TABLE `item_lock` ADD CONSTRAINT `cya_item_lock_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that recreates it): the index InnoDB made for a Django
# single-column foreign key. A composite key above starts with the same column, and
# InnoDB drops such an index itself once that key exists, hence IF EXISTS.
REDUNDANT_INDEXES = [
    (
        "check_record",
        "check_record_item_def_id_97d6b8a1_fk_checklist_item_def_id",
        "CREATE INDEX IF NOT EXISTS `check_record_item_def_id_97d6b8a1_fk_checklist_item_def_id` ON `check_record` (`item_def_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "check_event",
        "cya_check_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "check_event",
        "cya_check_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "check_obligation_link",
        "cya_check_link_identity",
        'cast(`id` as char charset binary) regexp \'^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$\' and json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "check_record",
        "cya_check_record_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "check_record",
        "cya_check_record_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "determination_check",
        "cya_detcheck_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "determination_check",
        "cya_detcheck_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "item_lock",
        "cya_item_lock_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_check_event_bd": "CREATE TRIGGER cya_check_event_bd BEFORE DELETE ON check_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_event_bi": r"""CREATE TRIGGER cya_check_event_bi BEFORE INSERT ON check_event FOR EACH ROW BEGIN
IF NEW.event_type='CORRECTION' THEN
IF EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=NEW.root_check_id
 AND e.event_type='INVALIDATION')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check chain is invalidated'; END IF;
IF NEW.event_type<>'CORRECTION' OR NEW.replacement_check_id IS NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'unsupported check event'; END IF;
IF NOT EXISTS (SELECT 1 FROM check_record root JOIN check_record selected
 ON selected.id=NEW.selected_check_id JOIN check_record replacement
 ON replacement.id=NEW.replacement_check_id JOIN command_receipt r ON r.id=NEW.command_id
 WHERE root.id=NEW.root_check_id AND root.id=selected.root_check_id
 AND root.id=replacement.root_check_id AND replacement.predecessor_check_id=selected.id
 AND root.organization_id=NEW.organization_id AND selected.organization_id=NEW.organization_id
 AND replacement.organization_id=NEW.organization_id AND root.actor_user_id=NEW.actor_user_id
 AND selected.actor_user_id=NEW.actor_user_id AND replacement.actor_user_id=NEW.actor_user_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECK_CORRECTION'
 AND replacement.command_id=NEW.command_id AND replacement.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check event scope mismatch'; END IF;
ELSEIF NEW.event_type='INVALIDATION' THEN
IF NEW.replacement_check_id IS NOT NULL OR NEW.explanation IS NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid invalidation event'; END IF;
IF EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=NEW.root_check_id
 AND e.event_type='INVALIDATION')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check chain is already invalidated'; END IF;
IF NOT EXISTS (SELECT 1 FROM check_record root JOIN check_record selected
 ON selected.id=NEW.selected_check_id JOIN command_receipt r ON r.id=NEW.command_id
 WHERE root.id=NEW.root_check_id AND root.id=selected.root_check_id
 AND root.organization_id=NEW.organization_id AND selected.organization_id=NEW.organization_id
 AND NOT EXISTS (SELECT 1 FROM check_record c WHERE c.predecessor_check_id=selected.id)
 AND (JSON_CONTAINS(NEW.actor_roles_at_time, '"ADMINISTRATOR"')
  OR ((NEW.replacement_paper_entry_batch_id IS NOT NULL OR r.command_type='PAPER_ENTRY_BATCH_INVALIDATION')
   AND JSON_CONTAINS(NEW.actor_roles_at_time, '"SUPERVISOR"')))
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (r.command_type='CHECK_INVALIDATION'
  OR (r.command_type='PAPER_ENTRY_BATCH_INVALIDATION' AND NEW.replacement_paper_entry_batch_id IS NULL
   AND root.paper_entry_batch_id=JSON_VALUE(r.response_body,'$.batch_id')
   AND EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=root.paper_entry_batch_id
    AND b.actor_user_id<>NEW.actor_user_id))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check event scope mismatch'; END IF;
IF NEW.replacement_paper_entry_batch_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM check_record root JOIN command_receipt r ON r.id=NEW.command_id
 JOIN paper_entry_batch b ON b.id=NEW.replacement_paper_entry_batch_id
 WHERE root.id=NEW.root_check_id AND r.command_type='CHECK_INVALIDATION'
 AND root.paper_entry_batch_id IS NULL AND root.purpose='ROUTINE'
 AND root.actor_user_id<>NEW.actor_user_id
 AND b.organization_id=NEW.organization_id AND b.vehicle_id=root.vehicle_id
 AND b.performed_at<=root.recorded_at
 AND NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=b.id)
 AND EXISTS (SELECT 1 FROM check_record p WHERE p.organization_id=b.organization_id
  AND p.paper_entry_batch_id=b.id AND p.item_id=root.item_id AND p.kit_id<=>root.kit_id
  AND p.kit_requirement_id<=>root.kit_requirement_id AND p.kit_presence=root.kit_presence
  AND (SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=p.item_requirement_version_id)<=>(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=root.item_requirement_version_id)
  AND NOT EXISTS (SELECT 1 FROM check_event pe WHERE pe.root_check_id=p.root_check_id
   AND pe.event_type='INVALIDATION')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'mistaken normal check replacement mismatch'; END IF;
ELSE
SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'unsupported check event';
END IF;
END""",
    "cya_check_event_bu": "CREATE TRIGGER cya_check_event_bu BEFORE UPDATE ON check_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_obligation_link_bd": "CREATE TRIGGER cya_check_obligation_link_bd BEFORE DELETE ON check_obligation_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_obligation_link_bi": "CREATE TRIGGER cya_check_obligation_link_bi BEFORE INSERT ON check_obligation_link FOR EACH ROW BEGIN IF NOT EXISTS (SELECT 1 FROM check_record c JOIN obligation o ON o.id=NEW.obligation_id JOIN command_receipt r ON r.id=NEW.command_id WHERE c.id=NEW.check_id AND c.organization_id=NEW.organization_id AND o.organization_id=NEW.organization_id AND c.command_id=NEW.command_id AND c.recorded_at=NEW.recorded_at AND c.actor_user_id=NEW.actor_user_id AND o.vehicle_id=c.vehicle_id AND o.item_id=c.item_id AND (c.kit_requirement_id IS NULL AND (c.item_requirement_version_id IS NULL AND o.kit_key=COALESCE(c.kit_id,'00000000-0000-0000-0000-000000000000') OR c.item_requirement_version_id IS NOT NULL AND c.kit_id IS NULL AND (o.kit_key=(SELECT cv.requirement_id FROM vehicle_item_requirement_version cv WHERE cv.id=c.item_requirement_version_id) OR o.kit_key='00000000-0000-0000-0000-000000000000' AND COALESCE(c.performed_at,NEW.recorded_at)<=o.late_limit_at AND EXISTS (SELECT 1 FROM requirement_version ov JOIN vehicle_item_requirement_version cv ON cv.id=c.item_requirement_version_id WHERE ov.id=o.requirement_version_id AND ov.item_def_id IS NOT NULL AND cv.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=ov.item_def_id)))) OR c.kit_requirement_id IS NOT NULL AND EXISTS (SELECT 1 FROM requirement_version lv WHERE lv.id=o.requirement_version_id AND lv.kit_requirement_id=c.kit_requirement_id)) AND (o.routine=0 AND o.recorded_at<=(SELECT root.recorded_at FROM check_record c JOIN check_record root ON root.id=c.root_check_id WHERE c.id=NEW.check_id) OR EXISTS (SELECT 1 FROM obligation_selection s WHERE s.selected_obligation_id=o.id AND s.organization_id=o.organization_id AND s.vehicle_id=o.vehicle_id AND s.item_id=o.item_id AND s.kit_key=o.kit_key AND s.due_at=o.due_at AND s.recorded_at<=(SELECT root.recorded_at FROM check_record c JOIN check_record root ON root.id=c.root_check_id WHERE c.id=NEW.check_id) AND s.sequence=(SELECT MAX(x.sequence) FROM obligation_selection x WHERE x.organization_id=s.organization_id AND x.vehicle_id=s.vehicle_id AND x.item_id=s.item_id AND x.kit_key=s.kit_key AND x.due_at=s.due_at AND x.recorded_at<=(SELECT root.recorded_at FROM check_record c JOIN check_record root ON root.id=c.root_check_id WHERE c.id=NEW.check_id)))) AND r.command_type IN ('CHECK_RECORD','CHECK_CORRECTION') AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at AND r.actor_user_id=NEW.actor_user_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check obligation link scope mismatch'; END IF; IF NEW.ordinal=0 AND EXISTS (SELECT 1 FROM check_obligation_link x WHERE x.check_id=NEW.check_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'primary link must be inserted first'; END IF; IF NEW.ordinal>0 AND NOT EXISTS (SELECT 1 FROM check_obligation_link x WHERE x.check_id=NEW.check_id AND x.ordinal=0) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'primary link must be inserted first'; END IF; IF NEW.shared_rule_id IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'shared-satisfaction rules are history only'; END IF; IF EXISTS (SELECT 1 FROM check_record pc JOIN obligation po ON po.id=NEW.obligation_id WHERE pc.id=NEW.check_id AND pc.performed_at IS NOT NULL AND NOT (po.early_at<=pc.performed_at AND pc.performed_at<=po.late_limit_at)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper check link outside the obligation window'; END IF; END",
    "cya_check_obligation_link_bu": "CREATE TRIGGER cya_check_obligation_link_bu BEFORE UPDATE ON check_obligation_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_record_bd": "CREATE TRIGGER cya_check_record_bd BEFORE DELETE ON check_record FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_record_bi": r"""CREATE TRIGGER cya_check_record_bi BEFORE INSERT ON check_record
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type=IF(NEW.predecessor_check_id IS NULL,'CHECK_RECORD','CHECK_CORRECTION')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check receipt attribution mismatch'; END IF;
IF NEW.checklist_version_id IS NOT NULL THEN
IF NOT EXISTS (SELECT 1 FROM checklist_publication p WHERE p.organization_id=NEW.organization_id
 AND p.checklist_version_id=NEW.checklist_version_id AND p.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check names an unpublished checklist version'; END IF;
END IF;
IF NEW.item_def_id IS NOT NULL THEN
IF NOT EXISTS (SELECT 1 FROM checklist_item_def d WHERE d.id=NEW.item_def_id
 AND d.organization_id=NEW.organization_id AND (d.checklist_version_id=NEW.checklist_version_id
  OR EXISTS (SELECT 1 FROM vehicle_override_version o WHERE o.id=d.override_version_id
   AND o.organization_id=NEW.organization_id AND o.vehicle_id=NEW.vehicle_id
   AND o.template_version_id=NEW.checklist_version_id
   AND EXISTS (SELECT 1 FROM checklist_publication op WHERE op.organization_id=NEW.organization_id
    AND op.override_version_id=o.id AND op.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check definition does not belong to the version'; END IF;
ELSEIF NEW.kit_requirement_id IS NULL THEN
IF NEW.kit_presence THEN
IF NOT EXISTS (
 SELECT 1 FROM kit_instance_definition kd
 JOIN checklist_kit_placement pl ON pl.definition_id=kd.definition_id
 JOIN kit_definition d ON d.id=kd.definition_id
 JOIN kit_assignment_event e ON e.id=NEW.kit_assignment_event_id
 WHERE kd.kit_id=NEW.kit_id AND kd.organization_id=NEW.organization_id
 AND pl.organization_id=NEW.organization_id AND d.organization_id=NEW.organization_id
 AND e.organization_id=NEW.organization_id AND e.kit_id=NEW.kit_id
 AND pl.checklist_version_id=NEW.checklist_version_id
 AND d.presence_item_id=NEW.item_id AND e.vehicle_id=NEW.vehicle_id
 AND e.active=1 AND e.compartment_id IS NOT NULL
 AND e.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at) AND e.recorded_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM kit_assignment_event newer
  WHERE newer.organization_id=e.organization_id AND newer.kit_id=e.kit_id
  AND newer.sequence>e.sequence AND newer.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)
  AND newer.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='physical kit presence check does not match'; END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM kit_definition_item i
 JOIN kit_definition_version kv ON kv.id=i.version_id
 JOIN kit_definition_publication kp ON kp.version_id=kv.id AND kp.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)
 JOIN checklist_kit_placement pl ON pl.definition_id=kv.definition_id
  AND pl.checklist_version_id=NEW.checklist_version_id
 WHERE i.id=NEW.kit_definition_item_id AND i.organization_id=NEW.organization_id AND i.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check kit content does not belong to a kit the version places'; END IF;
END IF;
ELSE
IF NEW.checklist_version_id IS NULL THEN
IF NEW.item_def_id IS NOT NULL OR NEW.kit_definition_item_id IS NOT NULL
 OR NEW.kit_requirement_id IS NULL OR NEW.kit_id IS NOT NULL OR NEW.session_id IS NOT NULL
 OR NEW.purpose<>'ROUTINE' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid standalone presence check'; END IF;
IF NOT EXISTS (SELECT 1 FROM vehicle_kit_requirement line
 JOIN vehicle_kit_list_version list ON list.id=line.version_id
 JOIN vehicle_kit_list_publication publication ON publication.version_id=list.id
 JOIN kit_definition definition ON definition.id=line.definition_id
 JOIN compartment position ON position.id=line.compartment_id
 WHERE line.id=NEW.kit_requirement_id AND line.organization_id=NEW.organization_id
 AND list.organization_id=NEW.organization_id AND list.vehicle_id=NEW.vehicle_id
 AND definition.organization_id=NEW.organization_id AND definition.presence_item_id=NEW.item_id
 AND publication.organization_id=NEW.organization_id AND publication.effective_at<=IF(NEW.predecessor_check_id IS NULL,NEW.recorded_at,(SELECT r.recorded_at FROM check_record r WHERE r.id=NEW.root_check_id))
 AND publication.recorded_at<=IF(NEW.predecessor_check_id IS NULL,NEW.recorded_at,(SELECT r.recorded_at FROM check_record r WHERE r.id=NEW.root_check_id))
 AND NOT EXISTS (SELECT 1 FROM vehicle_kit_list_publication later
  JOIN vehicle_kit_list_version later_list ON later_list.id=later.version_id
  WHERE later.organization_id=NEW.organization_id AND later_list.vehicle_id=NEW.vehicle_id
  AND later.effective_at<=IF(NEW.predecessor_check_id IS NULL,NEW.recorded_at,(SELECT r.recorded_at FROM check_record r WHERE r.id=NEW.root_check_id)) AND later.recorded_at<=IF(NEW.predecessor_check_id IS NULL,NEW.recorded_at,(SELECT r.recorded_at FROM check_record r WHERE r.id=NEW.root_check_id))
  AND later.effective_at>publication.effective_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'standalone kit line is not current'; END IF;
IF NEW.predecessor_check_id IS NULL AND NOT EXISTS
 (SELECT 1 FROM command_receipt receipt JOIN command_receipt started
 ON started.organization_id=receipt.organization_id
 AND started.operation_id=JSON_UNQUOTE(JSON_EXTRACT(receipt.response_body,'$.inspection_start_operation_id'))
 JOIN vehicle_kit_requirement line ON line.id=NEW.kit_requirement_id
 JOIN compartment position ON position.id=line.compartment_id
 WHERE receipt.id=NEW.command_id AND started.command_type='SEAL_INSPECTION_START'
 AND started.actor_user_id=NEW.actor_user_id AND started.recorded_at<NEW.recorded_at
 AND JSON_CONTAINS(started.response_body, JSON_OBJECT('vehicle_id',NEW.vehicle_id,
  'kit_id',NULL,'slot_id',position.stable_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'standalone count needs inspection start'; END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM vehicle_kit_requirement l
 JOIN vehicle_kit_list_version v ON v.id=l.version_id
 JOIN kit_definition d ON d.id=l.definition_id
 JOIN checklist_kit_placement pl ON pl.definition_id=l.definition_id
  AND pl.checklist_version_id=NEW.checklist_version_id
 WHERE l.id=NEW.kit_requirement_id AND l.organization_id=NEW.organization_id AND v.vehicle_id=NEW.vehicle_id
 AND d.presence_item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check kit presence line does not match'; END IF;
END IF;
END IF;
IF NEW.item_def_id IS NOT NULL THEN
IF NEW.kit_id IS NULL AND EXISTS (SELECT 1 FROM checklist_item_def d
 WHERE d.id=NEW.item_def_id AND d.kit_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check on a kit item must name the kit'; END IF;
IF NEW.kit_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_instance k
 JOIN compartment kc ON kc.id=k.compartment_id
 JOIN checklist_item_def d ON d.id=NEW.item_def_id
 JOIN kit_instance dk ON dk.id=d.kit_id
 JOIN compartment dc ON dc.id=dk.compartment_id
 WHERE k.id=NEW.kit_id AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id
 AND kc.stable_slot_id=dc.stable_slot_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check kit is not a kit of the vehicle for the item'; END IF;
ELSEIF NEW.kit_requirement_id IS NULL THEN
IF NEW.kit_presence THEN
IF NEW.kit_presence AND NEW.kit_id IS NULL THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='physical kit presence check must name a kit';
END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM kit_instance k
 JOIN kit_instance_definition kd ON kd.kit_id=k.id
 JOIN kit_definition_item i ON i.id=NEW.kit_definition_item_id
 JOIN kit_definition_version kv ON kv.id=i.version_id AND kv.definition_id=kd.definition_id
 JOIN checklist_kit_placement pl ON pl.checklist_version_id=NEW.checklist_version_id
  AND pl.definition_id=kd.definition_id
 WHERE k.id=NEW.kit_id AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id
 AND k.compartment_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check kit does not have the placed definition on the vehicle'; END IF;
END IF;
ELSE
IF NEW.kit_id IS NOT NULL THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit presence check names no kit';
END IF;
END IF;
IF NEW.session_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inspection_session s
 WHERE s.id=NEW.session_id AND s.organization_id=NEW.organization_id AND s.vehicle_id=NEW.vehicle_id
 AND s.checklist_version_id=NEW.checklist_version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check session is not this vehicle and version'; END IF;
IF NEW.session_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM session_participant p
 WHERE p.session_id=NEW.session_id AND p.organization_id=NEW.organization_id AND p.user_id=NEW.actor_user_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check actor is not a participant of the session'; END IF;
IF NEW.session_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM session_event e
 WHERE e.session_id=NEW.session_id AND e.event_type IN ('OPEN','JOIN','REOPEN')
 AND e.sequence=(SELECT MAX(x.sequence) FROM session_event x WHERE x.session_id=NEW.session_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check session is not open'; END IF;
IF NEW.session_id IS NOT NULL AND NEW.recorded_at >= (SELECT GREATEST(
 COALESCE((SELECT MAX(a.effective_at) FROM session_event a WHERE a.session_id=NEW.session_id
  AND a.persisted_activity_command_id IS NOT NULL), '1000-01-01 00:00:00.000000'),
 COALESCE((SELECT MAX(c.recorded_at) FROM check_record c WHERE c.session_id=NEW.session_id),
  '1000-01-01 00:00:00.000000')) + INTERVAL 6 HOUR)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check session has been idle for the inactivity limit'; END IF;
IF NEW.session_id IS NOT NULL AND NEW.recorded_at >= (SELECT GREATEST(
 s.opened_at + INTERVAL s.resume_limit_hours HOUR,
 COALESCE((SELECT MAX(a.effective_at) FROM session_event a WHERE a.session_id=NEW.session_id
  AND a.persisted_activity_command_id IS NOT NULL), '1000-01-01 00:00:00.000000'),
 COALESCE((SELECT MAX(c.recorded_at) FROM check_record c WHERE c.session_id=NEW.session_id),
  '1000-01-01 00:00:00.000000')) FROM inspection_session s WHERE s.id=NEW.session_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check session has passed its resume deadline'; END IF;
IF NEW.basis_check_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM check_record b
 WHERE b.id=NEW.basis_check_id AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
 AND b.item_id=NEW.item_id AND b.kit_id <=> NEW.kit_id AND b.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check basis is not an earlier check of this item'; END IF;
IF NEW.acknowledges_check_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM check_record b
 WHERE b.id=NEW.acknowledges_check_id AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
 AND b.item_id=NEW.item_id AND b.kit_id <=> NEW.kit_id AND b.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledged check is not an earlier check of this item'; END IF;
IF NEW.predecessor_check_id IS NULL AND NEW.root_check_id<>NEW.id
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first check must be its root'; END IF;
IF NEW.predecessor_check_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM check_record p
 JOIN check_record root ON root.id=NEW.root_check_id WHERE p.id=NEW.predecessor_check_id
 AND p.organization_id=NEW.organization_id AND p.root_check_id=NEW.root_check_id
 AND p.vehicle_id=NEW.vehicle_id AND p.item_id=NEW.item_id
 AND p.actor_user_id=NEW.actor_user_id AND root.actor_user_id=NEW.actor_user_id
 AND p.checklist_version_id<=>NEW.checklist_version_id AND p.item_requirement_version_id<=>NEW.item_requirement_version_id AND p.item_def_id<=>NEW.item_def_id AND p.kit_definition_item_id<=>NEW.kit_definition_item_id AND p.kit_requirement_id<=>NEW.kit_requirement_id AND p.kit_presence=NEW.kit_presence
 AND p.kit_id<=>NEW.kit_id AND p.session_id<=>NEW.session_id AND p.purpose=NEW.purpose AND p.paper_entry_batch_id<=>NEW.paper_entry_batch_id AND p.performed_at<=>NEW.performed_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check predecessor scope mismatch'; END IF;
IF NEW.predecessor_check_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM check_record p
 WHERE p.id=NEW.predecessor_check_id AND p.organization_id=NEW.organization_id
 AND p.verification_for_deficiency_id <=> NEW.verification_for_deficiency_id
 AND p.verification_scope_revision <=> NEW.verification_scope_revision)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check correction must keep its verification target'; END IF;
IF NEW.predecessor_check_id IS NULL AND NEW.verification_for_deficiency_id IS NOT NULL AND (
 NEW.outcome NOT IN ('PASSED','FAILED')
 OR NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.verification_for_deficiency_id
  AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id)
 OR IFNULL((SELECT e.to_status FROM deficiency_event e
  WHERE e.deficiency_id=NEW.verification_for_deficiency_id ORDER BY e.sequence DESC LIMIT 1),'')
  <>'PENDING_VERIFICATION'
 OR NOT EXISTS (SELECT 1 FROM verification_scope_row s
  WHERE s.deficiency_id=NEW.verification_for_deficiency_id AND s.organization_id=NEW.organization_id
  AND s.item_id=NEW.item_id AND (BINARY s.instance_key=BINARY COALESCE(NEW.kit_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=NEW.item_requirement_version_id),'00000000-0000-0000-0000-000000000000') OR (NEW.kit_id IS NULL AND s.item_requirement_version_id IS NULL AND BINARY s.instance_key=BINARY '00000000-0000-0000-0000-000000000000'))
  AND s.scope_revision=NEW.verification_scope_revision
  AND s.scope_revision=(SELECT MAX(x.scope_revision) FROM verification_scope_row x
   WHERE x.deficiency_id=s.deficiency_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification check is not for a pending scope item of this vehicle'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.kit_id IS NOT NULL
 OR NEW.kit_requirement_id IS NOT NULL OR NEW.item_def_id IS NULL
 OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.vehicle_id=NEW.vehicle_id
  AND v.item_id=NEW.item_id
  AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.item_def_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check names another item requirement'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper check needs its batch and performance time'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND (NEW.session_id IS NOT NULL
 OR NEW.purpose<>'ROUTINE' OR NEW.checklist_version_id IS NULL
 OR NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.checklist_version_id=NEW.checklist_version_id AND b.actor_user_id=NEW.actor_user_id
  AND b.performed_at=NEW.performed_at AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper check does not match its batch'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND NEW.kit_definition_item_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM kit_definition_item i
  JOIN paper_entry_kit_version pk ON pk.kit_definition_version_id=i.version_id
  WHERE i.id=NEW.kit_definition_item_id AND pk.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper kit check needs its printed kit version'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
END""",
    "cya_check_record_bu": "CREATE TRIGGER cya_check_record_bu BEFORE UPDATE ON check_record FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_determination_check_bd": "CREATE TRIGGER `cya_determination_check_bd` BEFORE DELETE ON `determination_check` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_determination_check_bi": r"""CREATE TRIGGER cya_determination_check_bi BEFORE INSERT ON determination_check
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r
 JOIN obligation_determination d ON d.id=NEW.determination_id
 JOIN check_record c ON c.id=NEW.check_id
 JOIN check_obligation_link l ON l.check_id=c.id AND l.obligation_id=d.obligation_id
 WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id
  AND r.command_type='SUPERVISOR_COMPLETE_UNABLE'
  AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at
  AND d.organization_id=NEW.organization_id AND d.command_id=NEW.command_id
  AND d.actor_user_id=NEW.actor_user_id AND d.recorded_at=NEW.recorded_at
  AND d.actor_roles_at_time=NEW.actor_roles_at_time
  AND d.determination_type='SUPERVISOR_COMPLETED'
  AND d.explanation IS NOT NULL AND TRIM(d.explanation)<>''
  AND c.organization_id=NEW.organization_id AND c.recorded_at<=NEW.recorded_at
  AND c.outcome='UNABLE_TO_INSPECT'
  AND JSON_UNQUOTE(JSON_EXTRACT(d.evaluated_inputs,'$.check_id'))=c.id
  AND NOT EXISTS (SELECT 1 FROM check_record n WHERE n.predecessor_check_id=c.id
   AND n.recorded_at<=NEW.recorded_at)
  AND NOT EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=c.root_check_id
   AND e.event_type='INVALIDATION' AND e.recorded_at<=NEW.recorded_at)
  AND (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
   OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='determination check scope mismatch'; END IF;
END""",
    "cya_determination_check_bu": "CREATE TRIGGER `cya_determination_check_bu` BEFORE UPDATE ON `determination_check` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_lock_bd": "CREATE TRIGGER cya_item_lock_bd BEFORE DELETE ON item_lock FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item lock is permanent'",
    "cya_item_lock_immutable_bu": "CREATE TRIGGER `cya_item_lock_immutable_bu` BEFORE UPDATE ON `item_lock` FOR EACH ROW BEGIN IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) OR NOT (BINARY OLD.`organization_id` <=> BINARY NEW.`organization_id`) OR NOT (BINARY OLD.`vehicle_id` <=> BINARY NEW.`vehicle_id`) OR NOT (BINARY OLD.`item_id` <=> BINARY NEW.`item_id`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; END IF; END",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_checks's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_checks").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_checks while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_checks", "0002_initial"),
        ("cya_conditions", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_deficiencies", "0001_initial_reset"),
        ("cya_inspections", "0001_initial"),
        ("cya_kits", "0001_initial"),
        ("cya_obligations", "0001_initial"),
        ("cya_paper", "0001_initial"),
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
