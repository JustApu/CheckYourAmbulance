"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: keys, organization-pair foreign keys, CHECK constraints, and triggers. They
were copied from a database migrated through the old chain, and a database built from the new
migrations was compared with it (the PR for #501 records the comparison). The SPEC and design notes
cited in the old migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, index, statement)
KEYS = [
    (
        "odometer_obligation_link",
        "odometer_obligation_link_obligation_id_a2a80fb2",
        "CREATE INDEX `odometer_obligation_link_obligation_id_a2a80fb2` ON `odometer_obligation_link` (`obligation_id`)",
    ),
]

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_actor_user_id_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_command_id_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_paper_batch_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_paper_batch_org_fk` FOREIGN KEY (organization_id,paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_predecessor_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_predecessor_org_fk` FOREIGN KEY (organization_id,predecessor_entry_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_prior_entry_id_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_prior_entry_id_org_fk` FOREIGN KEY (organization_id,prior_entry_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_root_entry_id_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_root_entry_id_org_fk` FOREIGN KEY (organization_id,root_entry_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_vehicle_id_org_fk",
        "ALTER TABLE `engine_hours_entry` ADD CONSTRAINT `cya_engine_hours_entry_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_actor_user_id_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_command_id_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_paper_batch_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_paper_batch_org_fk` FOREIGN KEY (organization_id,paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_predecessor_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_predecessor_org_fk` FOREIGN KEY (organization_id,predecessor_entry_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_prior_entry_id_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_prior_entry_id_org_fk` FOREIGN KEY (organization_id,prior_entry_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_root_entry_id_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_root_entry_id_org_fk` FOREIGN KEY (organization_id,root_entry_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_vehicle_id_org_fk",
        "ALTER TABLE `odometer_entry` ADD CONSTRAINT `cya_odometer_entry_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_actor_user_id_org_fk",
        "ALTER TABLE `odometer_obligation_link` ADD CONSTRAINT `cya_odometer_obligation_link_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_command_id_org_fk",
        "ALTER TABLE `odometer_obligation_link` ADD CONSTRAINT `cya_odometer_obligation_link_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_entry_id_org_fk",
        "ALTER TABLE `odometer_obligation_link` ADD CONSTRAINT `cya_odometer_obligation_link_entry_id_org_fk` FOREIGN KEY (organization_id,entry_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_obligation_id_org_fk",
        "ALTER TABLE `odometer_obligation_link` ADD CONSTRAINT `cya_odometer_obligation_link_obligation_id_org_fk` FOREIGN KEY (organization_id,obligation_id) REFERENCES `odometer_obligation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_threshold",
        "cya_odometer_threshold_actor_user_id_org_fk",
        "ALTER TABLE `odometer_threshold` ADD CONSTRAINT `cya_odometer_threshold_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_threshold",
        "cya_odometer_threshold_command_id_org_fk",
        "ALTER TABLE `odometer_threshold` ADD CONSTRAINT `cya_odometer_threshold_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_actor_user_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_command_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_replacement_hours_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_replacement_hours_id_org_fk` FOREIGN KEY (organization_id,replacement_hours_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_replacement_odometer_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_replacement_odometer_id_org_fk` FOREIGN KEY (organization_id,replacement_odometer_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_root_hours_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_root_hours_id_org_fk` FOREIGN KEY (organization_id,root_hours_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_root_odometer_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_root_odometer_id_org_fk` FOREIGN KEY (organization_id,root_odometer_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_selected_hours_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_selected_hours_id_org_fk` FOREIGN KEY (organization_id,selected_hours_id) REFERENCES `engine_hours_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "reading_event",
        "cya_reading_event_selected_odometer_id_org_fk",
        "ALTER TABLE `reading_event` ADD CONSTRAINT `cya_reading_event_selected_odometer_id_org_fk` FOREIGN KEY (organization_id,selected_odometer_id) REFERENCES `odometer_entry` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "engine_hours_entry",
        "cya_engine_hours_entry_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "odometer_entry",
        "cya_odometer_entry_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "odometer_obligation_link",
        "cya_odometer_obligation_link_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "odometer_threshold",
        "cya_odometer_threshold_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "odometer_threshold",
        "cya_odometer_threshold_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "reading_event",
        "cya_reading_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "reading_event",
        "cya_reading_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_engine_hours_entry_bd": "CREATE TRIGGER cya_engine_hours_entry_bd BEFORE DELETE ON engine_hours_entry FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_engine_hours_entry_bi": r"""CREATE TRIGGER cya_engine_hours_entry_bi BEFORE INSERT ON engine_hours_entry FOR EACH ROW BEGIN
DECLARE prior_value DECIMAL(10,1);
DECLARE prior_unit VARCHAR(2);
DECLARE next_value DECIMAL(10,1);
DECLARE next_unit VARCHAR(2);
DECLARE next_entry VARCHAR(36);
DECLARE max_up DECIMAL(10,1);
DECLARE expected_prior VARCHAR(36);
DECLARE key_at DATETIME(6);
DECLARE key_rec DATETIME(6);
DECLARE key_id VARCHAR(36);
DECLARE anomalous BOOLEAN DEFAULT 0;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type=IF(NEW.predecessor_entry_id IS NULL,'ODOMETER_RECORD','READING_CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading receipt attribution mismatch'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper reading needs its batch and performance time'; END IF;
IF NEW.predecessor_entry_id IS NULL AND NEW.paper_entry_batch_id IS NOT NULL AND (
 NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.actor_user_id=NEW.actor_user_id AND b.performed_at=NEW.performed_at
  AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper reading does not match its batch'; END IF;
IF NEW.predecessor_entry_id IS NOT NULL THEN
 SELECT COALESCE(root.performed_at,root.recorded_at),root.recorded_at INTO key_at,key_rec
  FROM engine_hours_entry root WHERE root.id=NEW.root_entry_id AND root.root_entry_id=root.id;
 SET key_id = NEW.root_entry_id;
ELSE
 SET key_at = COALESCE(NEW.performed_at,NEW.recorded_at);
 SET key_rec = NEW.recorded_at;
 SET key_id = NEW.id;
END IF;
SET expected_prior = (SELECT e.id FROM engine_hours_entry e JOIN engine_hours_entry candidate_root
 ON candidate_root.id=e.root_entry_id WHERE e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)<key_at OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at<key_rec) OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at=key_rec AND candidate_root.id<key_id))
 AND NOT EXISTS (SELECT 1 FROM engine_hours_entry c WHERE c.predecessor_entry_id=e.id)
 AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_hours_id=e.root_entry_id
  AND x.event_type='INVALIDATION')
 ORDER BY COALESCE(candidate_root.performed_at,candidate_root.recorded_at) DESC,
  candidate_root.recorded_at DESC,candidate_root.id DESC LIMIT 1);
IF NOT (NEW.prior_entry_id <=> expected_prior)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'previous reading is not the latest valid reading'; END IF;
IF NEW.predecessor_entry_id IS NULL THEN
 IF NEW.root_entry_id<>NEW.id THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first reading must be root'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM engine_hours_entry p JOIN engine_hours_entry root ON root.id=NEW.root_entry_id
  WHERE p.id=NEW.predecessor_entry_id AND p.root_entry_id=root.id
  AND p.organization_id=NEW.organization_id AND root.organization_id=NEW.organization_id
  AND p.vehicle_id=NEW.vehicle_id AND p.actor_user_id=NEW.actor_user_id
  AND root.actor_user_id=NEW.actor_user_id AND p.unit=NEW.unit AND root.unit=NEW.unit
  AND p.paper_entry_batch_id<=>NEW.paper_entry_batch_id AND p.performed_at<=>NEW.performed_at
  AND NOT EXISTS (SELECT 1 FROM engine_hours_entry c WHERE c.predecessor_entry_id=p.id)
  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_hours_id=root.id
   AND x.event_type='INVALIDATION'))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading predecessor scope mismatch'; END IF;
END IF;
SET max_up = NULL;
IF NEW.prior_entry_id IS NOT NULL THEN
 SELECT e.value,e.unit INTO prior_value,prior_unit FROM engine_hours_entry e WHERE e.id=NEW.prior_entry_id;
 IF prior_unit<>NEW.unit THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading unit differs from prior'; END IF;
 SET anomalous = NEW.value < prior_value OR IFNULL(NEW.value - prior_value > max_up, 0);
END IF;
SET next_entry = (SELECT e.id FROM engine_hours_entry e JOIN engine_hours_entry candidate_root
 ON candidate_root.id=e.root_entry_id WHERE e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)>key_at OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at>key_rec) OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at=key_rec AND candidate_root.id>key_id))
 AND NOT EXISTS (SELECT 1 FROM engine_hours_entry c WHERE c.predecessor_entry_id=e.id)
 AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_hours_id=e.root_entry_id
  AND x.event_type='INVALIDATION')
 ORDER BY COALESCE(candidate_root.performed_at,candidate_root.recorded_at) ASC,
  candidate_root.recorded_at ASC,candidate_root.id ASC LIMIT 1);
IF next_entry IS NOT NULL THEN
 SELECT e.value,e.unit INTO next_value,next_unit FROM engine_hours_entry e WHERE e.id=next_entry;
 IF next_unit<>NEW.unit THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading unit differs from next'; END IF;
 SET anomalous = anomalous OR (NEW.value > next_value);
 IF NEW.predecessor_entry_id IS NULL THEN
  SET anomalous = anomalous OR IFNULL(next_value - NEW.value > max_up, 0);
 END IF;
END IF;
IF anomalous AND NOT NEW.anomaly_confirmed
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'anomalous reading needs confirmation'; END IF;
IF NEW.anomaly_confirmed AND NOT anomalous
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'confirmation without an anomaly'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
END""",
    "cya_engine_hours_entry_bu": "CREATE TRIGGER cya_engine_hours_entry_bu BEFORE UPDATE ON engine_hours_entry FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_entry_bd": "CREATE TRIGGER cya_odometer_entry_bd BEFORE DELETE ON odometer_entry FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_entry_bi": r"""CREATE TRIGGER cya_odometer_entry_bi BEFORE INSERT ON odometer_entry FOR EACH ROW BEGIN
DECLARE prior_value DECIMAL(10,1);
DECLARE prior_unit VARCHAR(2);
DECLARE next_value DECIMAL(10,1);
DECLARE next_unit VARCHAR(2);
DECLARE next_entry VARCHAR(36);
DECLARE max_up DECIMAL(10,1);
DECLARE expected_prior VARCHAR(36);
DECLARE key_at DATETIME(6);
DECLARE key_rec DATETIME(6);
DECLARE key_id VARCHAR(36);
DECLARE anomalous BOOLEAN DEFAULT 0;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type=IF(NEW.predecessor_entry_id IS NULL,'ODOMETER_RECORD','READING_CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading receipt attribution mismatch'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper reading needs its batch and performance time'; END IF;
IF NEW.predecessor_entry_id IS NULL AND NEW.paper_entry_batch_id IS NOT NULL AND (
 NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.actor_user_id=NEW.actor_user_id AND b.performed_at=NEW.performed_at
  AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper reading does not match its batch'; END IF;
IF NEW.predecessor_entry_id IS NOT NULL THEN
 SELECT COALESCE(root.performed_at,root.recorded_at),root.recorded_at INTO key_at,key_rec
  FROM odometer_entry root WHERE root.id=NEW.root_entry_id AND root.root_entry_id=root.id;
 SET key_id = NEW.root_entry_id;
ELSE
 SET key_at = COALESCE(NEW.performed_at,NEW.recorded_at);
 SET key_rec = NEW.recorded_at;
 SET key_id = NEW.id;
END IF;
SET expected_prior = (SELECT e.id FROM odometer_entry e JOIN odometer_entry candidate_root
 ON candidate_root.id=e.root_entry_id WHERE e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)<key_at OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at<key_rec) OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at=key_rec AND candidate_root.id<key_id))
 AND NOT EXISTS (SELECT 1 FROM odometer_entry c WHERE c.predecessor_entry_id=e.id)
 AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_odometer_id=e.root_entry_id
  AND x.event_type='INVALIDATION')
 ORDER BY COALESCE(candidate_root.performed_at,candidate_root.recorded_at) DESC,
  candidate_root.recorded_at DESC,candidate_root.id DESC LIMIT 1);
IF NOT (NEW.prior_entry_id <=> expected_prior)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'previous reading is not the latest valid reading'; END IF;
IF NEW.predecessor_entry_id IS NULL THEN
 IF NEW.root_entry_id<>NEW.id THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first reading must be root'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM odometer_entry p JOIN odometer_entry root ON root.id=NEW.root_entry_id
  WHERE p.id=NEW.predecessor_entry_id AND p.root_entry_id=root.id
  AND p.organization_id=NEW.organization_id AND root.organization_id=NEW.organization_id
  AND p.vehicle_id=NEW.vehicle_id AND p.actor_user_id=NEW.actor_user_id
  AND root.actor_user_id=NEW.actor_user_id AND p.unit=NEW.unit AND root.unit=NEW.unit
  AND p.paper_entry_batch_id<=>NEW.paper_entry_batch_id AND p.performed_at<=>NEW.performed_at
  AND NOT EXISTS (SELECT 1 FROM odometer_entry c WHERE c.predecessor_entry_id=p.id)
  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_odometer_id=root.id
   AND x.event_type='INVALIDATION'))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading predecessor scope mismatch'; END IF;
END IF;
SET max_up = IFNULL((SELECT t.max_increase FROM odometer_threshold t
 WHERE t.organization_id=NEW.organization_id AND t.unit=NEW.unit
 ORDER BY t.revision DESC LIMIT 1), CASE NEW.unit WHEN 'mi' THEN 1000 ELSE 1600 END);
IF NEW.prior_entry_id IS NOT NULL THEN
 SELECT e.value,e.unit INTO prior_value,prior_unit FROM odometer_entry e WHERE e.id=NEW.prior_entry_id;
 IF prior_unit<>NEW.unit THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading unit differs from prior'; END IF;
 SET anomalous = NEW.value < prior_value OR IFNULL(NEW.value - prior_value > max_up, 0);
END IF;
SET next_entry = (SELECT e.id FROM odometer_entry e JOIN odometer_entry candidate_root
 ON candidate_root.id=e.root_entry_id WHERE e.organization_id=NEW.organization_id
 AND e.vehicle_id=NEW.vehicle_id AND (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)>key_at OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at>key_rec) OR (COALESCE(candidate_root.performed_at,candidate_root.recorded_at)=key_at AND candidate_root.recorded_at=key_rec AND candidate_root.id>key_id))
 AND NOT EXISTS (SELECT 1 FROM odometer_entry c WHERE c.predecessor_entry_id=e.id)
 AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_odometer_id=e.root_entry_id
  AND x.event_type='INVALIDATION')
 ORDER BY COALESCE(candidate_root.performed_at,candidate_root.recorded_at) ASC,
  candidate_root.recorded_at ASC,candidate_root.id ASC LIMIT 1);
IF next_entry IS NOT NULL THEN
 SELECT e.value,e.unit INTO next_value,next_unit FROM odometer_entry e WHERE e.id=next_entry;
 IF next_unit<>NEW.unit THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading unit differs from next'; END IF;
 SET anomalous = anomalous OR (NEW.value > next_value);
 IF NEW.predecessor_entry_id IS NULL THEN
  SET anomalous = anomalous OR IFNULL(next_value - NEW.value > max_up, 0);
 END IF;
END IF;
IF anomalous AND NOT NEW.anomaly_confirmed
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'anomalous reading needs confirmation'; END IF;
IF NEW.anomaly_confirmed AND NOT anomalous
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'confirmation without an anomaly'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
END""",
    "cya_odometer_entry_bu": "CREATE TRIGGER cya_odometer_entry_bu BEFORE UPDATE ON odometer_entry FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_obligation_link_bd": "CREATE TRIGGER cya_odometer_obligation_link_bd BEFORE DELETE ON odometer_obligation_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_obligation_link_bi": r"""CREATE TRIGGER cya_odometer_obligation_link_bi BEFORE INSERT ON odometer_obligation_link
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='ODOMETER_RECORD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'odometer link receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM odometer_entry e JOIN odometer_obligation o
  ON o.id=NEW.obligation_id AND o.organization_id=NEW.organization_id AND o.vehicle_id=e.vehicle_id
 WHERE e.id=NEW.entry_id AND e.organization_id=NEW.organization_id AND e.command_id=NEW.command_id
 AND e.recorded_at=NEW.recorded_at AND o.early_at<=COALESCE(e.performed_at,e.recorded_at) AND (e.performed_at IS NULL OR e.performed_at<=o.late_limit_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'odometer link does not match its entry and obligation'; END IF;
IF EXISTS (SELECT 1 FROM odometer_obligation_link l JOIN odometer_entry e
 ON e.id=l.entry_id WHERE l.obligation_id=NEW.obligation_id
 AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_odometer_id=e.root_entry_id
  AND x.event_type='INVALIDATION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'odometer obligation already has valid evidence'; END IF;
END""",
    "cya_odometer_obligation_link_bu": "CREATE TRIGGER cya_odometer_obligation_link_bu BEFORE UPDATE ON odometer_obligation_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_threshold_bd": "CREATE TRIGGER cya_odometer_threshold_bd BEFORE DELETE ON odometer_threshold FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_threshold_bi": r"""CREATE TRIGGER cya_odometer_threshold_bi BEFORE INSERT ON odometer_threshold
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND r.command_type='ODOMETER_THRESHOLD_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'threshold receipt attribution mismatch'; END IF;
IF NEW.revision <> IFNULL((SELECT MAX(t.revision) FROM odometer_threshold t
 WHERE t.organization_id=NEW.organization_id AND t.unit=NEW.unit), 0) + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'threshold revision is not the next one'; END IF;
END""",
    "cya_odometer_threshold_bu": "CREATE TRIGGER cya_odometer_threshold_bu BEFORE UPDATE ON odometer_threshold FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_reading_event_bd": "CREATE TRIGGER cya_reading_event_bd BEFORE DELETE ON reading_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_reading_event_bi": r"""CREATE TRIGGER cya_reading_event_bi BEFORE INSERT ON reading_event FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND (r.command_type=IF(NEW.event_type='CORRECTION','READING_CORRECTION','READING_INVALIDATION')
  OR (NEW.event_type='INVALIDATION' AND r.command_type='PAPER_ENTRY_BATCH_INVALIDATION')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading event receipt attribution mismatch'; END IF;
IF NOT ((NEW.root_odometer_id IS NOT NULL AND NEW.selected_odometer_id IS NOT NULL
 AND NEW.root_hours_id IS NULL
 AND EXISTS (SELECT 1 FROM odometer_entry root JOIN odometer_entry selected
  ON selected.id=NEW.selected_odometer_id AND selected.root_entry_id=root.id
  WHERE root.id=NEW.root_odometer_id AND root.organization_id=NEW.organization_id
  AND selected.organization_id=NEW.organization_id
  AND ((NEW.event_type='CORRECTION' AND EXISTS (SELECT 1 FROM odometer_entry replacement
    WHERE replacement.id=NEW.replacement_odometer_id
    AND replacement.root_entry_id=root.id AND replacement.predecessor_entry_id=selected.id
    AND replacement.command_id=NEW.command_id AND replacement.recorded_at=NEW.recorded_at
    AND replacement.actor_user_id=NEW.actor_user_id))
   OR (NEW.event_type='INVALIDATION' AND NEW.replacement_odometer_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM odometer_entry c WHERE c.predecessor_entry_id=selected.id))))) OR (NEW.root_hours_id IS NOT NULL AND NEW.selected_hours_id IS NOT NULL
 AND NEW.root_odometer_id IS NULL
 AND EXISTS (SELECT 1 FROM engine_hours_entry root JOIN engine_hours_entry selected
  ON selected.id=NEW.selected_hours_id AND selected.root_entry_id=root.id
  WHERE root.id=NEW.root_hours_id AND root.organization_id=NEW.organization_id
  AND selected.organization_id=NEW.organization_id
  AND ((NEW.event_type='CORRECTION' AND EXISTS (SELECT 1 FROM engine_hours_entry replacement
    WHERE replacement.id=NEW.replacement_hours_id
    AND replacement.root_entry_id=root.id AND replacement.predecessor_entry_id=selected.id
    AND replacement.command_id=NEW.command_id AND replacement.recorded_at=NEW.recorded_at
    AND replacement.actor_user_id=NEW.actor_user_id))
   OR (NEW.event_type='INVALIDATION' AND NEW.replacement_hours_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM engine_hours_entry c WHERE c.predecessor_entry_id=selected.id))))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading event chain mismatch'; END IF;
IF NEW.event_type='INVALIDATION' AND
 (NEW.explanation IS NULL OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
  OR (EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type='PAPER_ENTRY_BATCH_INVALIDATION')
   AND JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid reading invalidation'; END IF;
IF EXISTS (SELECT 1 FROM reading_event e WHERE e.event_type='INVALIDATION'
 AND (e.root_odometer_id=NEW.root_odometer_id OR e.root_hours_id=NEW.root_hours_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading chain already invalidated'; END IF;
IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type='PAPER_ENTRY_BATCH_INVALIDATION') AND NOT EXISTS (
 SELECT 1 FROM paper_entry_batch b WHERE b.id=(SELECT JSON_VALUE(r.response_body,'$.batch_id') FROM command_receipt r WHERE r.id=NEW.command_id)
 AND b.organization_id=NEW.organization_id AND b.actor_user_id<>NEW.actor_user_id
 AND (EXISTS (SELECT 1 FROM odometer_entry o WHERE o.id=NEW.root_odometer_id
   AND o.paper_entry_batch_id=b.id)
  OR EXISTS (SELECT 1 FROM engine_hours_entry h WHERE h.id=NEW.root_hours_id
   AND h.paper_entry_batch_id=b.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reading is not of the invalidated paper entry batch'; END IF;
END""",
    "cya_reading_event_bu": "CREATE TRIGGER cya_reading_event_bu BEFORE UPDATE ON reading_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_odometer's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_odometer").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_odometer while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_obligations", "0001_initial"),
        ("cya_odometer", "0001_initial"),
        ("cya_paper", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in KEYS],
            reverse_sql=[
                f"DROP INDEX `{name}` ON `{table}`" for table, name, _sql in reversed(KEYS)
            ],
        ),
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
