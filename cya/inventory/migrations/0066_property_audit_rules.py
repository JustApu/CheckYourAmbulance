"""Database rules for property audits (SPEC 10.13 PROP-10, PROP-11, PROP-12, DSC-1; issue #616).

- An audit is inserted only by its running ``PROPERTY_AUDIT_OPEN`` and changes only by its finish,
  cancel and finding-reconciliation commands, at the next revision; its scope, schedule, title and
  opening never change.
- The expected entries are inserted only while the opening command runs, numbered from 1, each
  matching its asset's or quantity assignment's record.
- A finding is attributed to its recording (or, for ``MISSING``, finishing) command, numbered next,
  for the audit's expected subject or an unexpected one, at the subject's home location; it may
  replace an earlier finding of the same subject once. A recorded condition is the asset's own
  ``CONDITION_CHANGED`` event of the same command (PROP-12).
- A resolution is written only by ``PROPERTY_AUDIT_RECONCILE_FINDING`` for a current finding that
  needs attention of a finished audit; a link names an event or incident of the same subject.
- A schedule is set and stopped only by its commands; a stored generated ``scope_key`` makes its
  scope unique in the agency.
- Expected entries, findings, resolutions and both event histories are append-only.
- A ``PROPERTY_FINDING`` discrepancy names its audit finding and is opened only by that audit's
  running finish command (DSC-1); no correction is ever linked to it.
- An asset's ``CONDITION_CHANGED`` event may come from ``PROPERTY_AUDIT_RECORD`` for an asset its
  response names.
- The audit targets admit ``PROPERTY_AUDIT`` and ``PROPERTY_AUDIT_SCHEDULE``.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_counts = importlib.import_module("cya.inventory.migrations.0034_count_rules")
_conditions = importlib.import_module(
    "cya.inventory.migrations.0055_property_condition_incident_rules"
)
_corrections = importlib.import_module("cya.inventory.migrations.0057_ledger_correction_rules")
_thresholds = importlib.import_module("cya.inventory.migrations.0062_stock_threshold_rules")
_reconciliation = importlib.import_module(
    "cya.inventory.migrations.0064_count_reconciliation_rules"
)
_rewrite = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")._rewrite
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _counts.ROLES

OPEN = "PROPERTY_AUDIT_OPEN"
RECORD = "PROPERTY_AUDIT_RECORD"
FINISH = "PROPERTY_AUDIT_FINISH"
CANCEL = "PROPERTY_AUDIT_CANCEL"
RECONCILE = "PROPERTY_AUDIT_RECONCILE_FINDING"
SCHEDULE_SET = "PROPERTY_AUDIT_SCHEDULE_SET"
SCHEDULE_STOP = "PROPERTY_AUDIT_SCHEDULE_STOP"
AUDIT_COMMANDS = (OPEN, RECORD, FINISH, CANCEL, RECONCILE)
SCHEDULE_COMMANDS = (SCHEDULE_SET, SCHEDULE_STOP)
COMMAND_TYPES = (*AUDIT_COMMANDS, *SCHEDULE_COMMANDS)
TARGETS = ("PROPERTY_AUDIT", "PROPERTY_AUDIT_SCHEDULE")


def _quoted(values):
    return ",".join(f"'{value}'" for value in values)


def _response(path, column):
    return f"JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.{path}'))={column}"


# A finding ``f`` no later finding replaces.
_CURRENT = "NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id)"
# The audit's command ``r`` is still running: it has no audit event yet.
_RUNNING = "NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id)"
_SCOPE = ("home_location_id", "location_id", "vehicle_id", "custodian_id", "responsible_id")


def _same_scope(left, right):
    return " AND ".join(
        [
            *(f"{left}.{column} <=> {right}.{column}" for column in _SCOPE),
            f"BINARY {left}.category = BINARY {right}.category",
            f"BINARY {left}.vehicle_text = BINARY {right}.vehicle_text",
        ]
    )


# New tables ---------------------------------------------------------------------------------

_TENANT_FKS = (
    *(
        ("property_audit_schedule", f"{column}", target, f"cya_prop_audit_sched_{short}_fk")
        for column, target, short in (
            ("home_location_id", "storage_location", "home"),
            ("location_id", "storage_location", "loc"),
            ("vehicle_id", "vehicle", "veh"),
            ("custodian_id", "recipient", "cust"),
            ("responsible_id", "recipient", "resp"),
            ("created_by_id", "user", "creator"),
        )
    ),
    *(
        ("property_audit_schedule_event", f"{column}", target, f"cya_prop_audit_sevt_{short}_fk")
        for column, target, short in (
            ("schedule_id", "property_audit_schedule", "sched"),
            ("command_id", "command_receipt", "cmd"),
            ("actor_user_id", "user", "actor"),
        )
    ),
    *(
        ("property_audit", f"{column}", target, f"cya_prop_audit_{short}_fk")
        for column, target, short in (
            ("schedule_id", "property_audit_schedule", "sched"),
            ("home_location_id", "storage_location", "home"),
            ("location_id", "storage_location", "loc"),
            ("vehicle_id", "vehicle", "veh"),
            ("custodian_id", "recipient", "cust"),
            ("responsible_id", "recipient", "resp"),
            ("opened_by_id", "user", "opener"),
            ("finished_by_id", "user", "finisher"),
            ("cancelled_by_id", "user", "canceller"),
        )
    ),
    *(
        ("property_audit_expected", f"{column}", target, f"cya_prop_audit_exp_{short}_fk")
        for column, target, short in (
            ("audit_id", "property_audit", "audit"),
            ("asset_id", "property_asset", "asset"),
            ("assignment_id", "property_assignment", "asg"),
            ("home_location_id", "storage_location", "home"),
            ("item_id", "catalog_item", "item"),
            ("variant_id", "catalog_variant", "var"),
            ("location_id", "storage_location", "loc"),
            ("custodian_id", "recipient", "cust"),
            ("responsible_id", "recipient", "resp"),
            ("vehicle_id", "vehicle", "veh"),
            ("open_assignment_id", "property_assignment", "open"),
        )
    ),
    *(
        ("property_audit_finding", f"{column}", target, f"cya_prop_audit_fnd_{short}_fk")
        for column, target, short in (
            ("audit_id", "property_audit", "audit"),
            ("command_id", "command_receipt", "cmd"),
            ("actor_user_id", "user", "actor"),
            ("expected_id", "property_audit_expected", "exp"),
            ("asset_id", "property_asset", "asset"),
            ("assignment_id", "property_assignment", "asg"),
            ("home_location_id", "storage_location", "home"),
            ("found_location_id", "storage_location", "loc"),
            ("found_recipient_id", "recipient", "rcp"),
            ("found_vehicle_id", "vehicle", "veh"),
            ("condition_id", "property_condition", "cond"),
            ("condition_event_id", "property_asset_event", "cevt"),
            ("replaces_id", "property_audit_finding", "repl"),
        )
    ),
    *(
        ("property_audit_resolution", f"{column}", target, f"cya_prop_audit_res_{short}_fk")
        for column, target, short in (
            ("audit_id", "property_audit", "audit"),
            ("finding_id", "property_audit_finding", "fnd"),
            ("asset_event_id", "property_asset_event", "aevt"),
            ("assignment_event_id", "property_assignment_event", "gevt"),
            ("incident_id", "property_incident", "inc"),
            ("command_id", "command_receipt", "cmd"),
            ("actor_user_id", "user", "actor"),
        )
    ),
    *(
        ("property_audit_event", f"{column}", target, f"cya_prop_audit_evt_{short}_fk")
        for column, target, short in (
            ("audit_id", "property_audit", "audit"),
            ("command_id", "command_receipt", "cmd"),
            ("actor_user_id", "user", "actor"),
        )
    ),
    (
        "inventory_discrepancy",
        "source_audit_finding_id",
        "property_audit_finding",
        "cya_inv_discrepancy_audit_fnd_fk",
    ),
)

_NEW_TABLES = (
    ("property_audit_schedule", "cya_prop_audit_sched"),
    ("property_audit_schedule_event", "cya_prop_audit_sevt"),
    ("property_audit", "cya_prop_audit"),
    ("property_audit_expected", "cya_prop_audit_exp"),
    ("property_audit_finding", "cya_prop_audit_fnd"),
    ("property_audit_resolution", "cya_prop_audit_res"),
    ("property_audit_event", "cya_prop_audit_evt"),
)
_CHECKS = [
    f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_uuid` CHECK (cast(`id` as char charset binary) {UUID})"
    for table, prefix in _NEW_TABLES
]
for _table, _prefix in (
    ("property_audit_schedule_event", "cya_prop_audit_sevt"),
    ("property_audit_finding", "cya_prop_audit_fnd"),
    ("property_audit_resolution", "cya_prop_audit_res"),
    ("property_audit_event", "cya_prop_audit_evt"),
):
    _CHECKS += [
        f"ALTER TABLE `{_table}` ADD CONSTRAINT `{_prefix}_roles` CHECK {ROLES}",
        f"ALTER TABLE `{_table}` ADD CONSTRAINT `{_prefix}_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    ]

# One schedule per scope (PROP-10): a stored key over every scope column, never NULL because each
# part is (CONCAT_WS skips nothing here: each NULL id is replaced, each text is hex-encoded). Each
# CHAR(32) id is RTRIMmed: MariaDB refuses a CHAR column in CONCAT in a generated column (1901).
SCOPE_KEY_SQL = [
    "ALTER TABLE `property_audit_schedule` ADD COLUMN `scope_key` CHAR(64) CHARACTER SET ascii "
    "COLLATE ascii_bin AS (SHA2(CONCAT_WS('|', IFNULL(RTRIM(`home_location_id`),'-'), HEX(`category`), "
    "IFNULL(RTRIM(`location_id`),'-'), IFNULL(RTRIM(`vehicle_id`),'-'), HEX(`vehicle_text`), "
    "IFNULL(RTRIM(`custodian_id`),'-'), IFNULL(RTRIM(`responsible_id`),'-')), 256)) STORED",
    "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `prop_audit_sched_scope_key` "
    "UNIQUE (`organization_id`, `scope_key`)",
]
SCOPE_KEY_REVERSE_SQL = [
    "ALTER TABLE `property_audit_schedule` DROP INDEX `prop_audit_sched_scope_key`",
    "ALTER TABLE `property_audit_schedule` DROP COLUMN `scope_key`",
]

SCHEDULE_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_sched_bi` BEFORE INSERT ON `property_audit_schedule`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='{SCHEDULE_SET}' AND {_response("schedule_id", "NEW.id")}
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND NOT EXISTS (SELECT 1 FROM property_audit_schedule_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule is set only by its command';
END IF;
IF NEW.revision <> 1 OR NOT NEW.active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule starts active at revision 1';
END IF;
END"""

SCHEDULE_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_sched_bu` BEFORE UPDATE ON `property_audit_schedule`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ({_quoted(SCHEDULE_COMMANDS)}) AND {_response("schedule_id", "NEW.id")}
 AND NOT EXISTS (SELECT 1 FROM property_audit_schedule_event e WHERE e.command_id=r.id)
 AND (r.command_type='{SCHEDULE_SET}') = (NEW.active <=> TRUE)
 AND (r.command_type='{SCHEDULE_SET}' OR OLD.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule changes only by its commands';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT ({_same_scope("NEW", "OLD")})
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
 OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule keeps its scope and creation';
END IF;
END"""

SCHEDULE_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_sevt_bi` BEFORE INSERT ON `property_audit_schedule_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({_quoted(SCHEDULE_COMMANDS)})
 AND {_response("schedule_id", "NEW.schedule_id")}
 AND (NEW.event_type='SET') = (r.command_type='{SCHEDULE_SET}'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_audit_schedule_event e
 WHERE e.schedule_id=NEW.schedule_id)
 OR NOT EXISTS (SELECT 1 FROM property_audit_schedule s WHERE s.id=NEW.schedule_id
  AND s.organization_id=NEW.organization_id AND s.active = (NEW.event_type='SET'))
 OR NOT IFNULL(json_type(NEW.snapshot)='OBJECT', FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule event does not match its schedule';
END IF;
END"""

AUDIT_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_bi` BEFORE INSERT ON `property_audit`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='{OPEN}' AND {_response("audit_id", "NEW.id")}
 AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at AND {_RUNNING})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit is opened only by its command';
END IF;
IF NEW.status <> 'OPEN' OR NEW.revision <> 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit opens open at revision 1';
END IF;
IF NEW.schedule_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_schedule s
 WHERE s.id=NEW.schedule_id AND s.organization_id=NEW.organization_id AND s.active
 AND {_same_scope("s", "NEW")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit from a schedule has its scope';
END IF;
END"""

# A finding ``f`` of the audit that needs attention and is not reconciled.
_UNRESOLVED = (
    "EXISTS (SELECT 1 FROM property_audit_finding f WHERE f.audit_id=NEW.id "
    f"AND f.kind<>'FOUND_OK' AND {_CURRENT} "
    "AND NOT EXISTS (SELECT 1 FROM property_audit_resolution q WHERE q.finding_id=f.id))"
)

AUDIT_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_bu` BEFORE UPDATE ON `property_audit`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('{FINISH}','{CANCEL}','{RECONCILE}') AND {_response("audit_id", "NEW.id")}
 AND {_RUNNING}
 AND ((OLD.status='OPEN' AND NEW.status IN ('FINISHED','RECONCILED') AND r.command_type='{FINISH}'
   AND r.actor_user_id <=> NEW.finished_by_id AND r.recorded_at <=> NEW.finished_at)
  OR (OLD.status='OPEN' AND NEW.status='CANCELLED' AND r.command_type='{CANCEL}'
   AND r.actor_user_id <=> NEW.cancelled_by_id AND r.recorded_at <=> NEW.cancelled_at)
  OR (OLD.status='FINISHED' AND NEW.status IN ('FINISHED','RECONCILED')
   AND r.command_type='{RECONCILE}' AND NEW.finished_by_id <=> OLD.finished_by_id
   AND NEW.finished_at <=> OLD.finished_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit changes only by its commands';
END IF;
IF (NEW.status='RECONCILED' AND {_UNRESOLVED}) OR (NEW.status='FINISHED' AND NOT {_UNRESOLVED})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit is reconciled once each finding is';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT ({_same_scope("NEW", "OLD")})
 OR NOT (NEW.schedule_id <=> OLD.schedule_id) OR NOT (NEW.due_on <=> OLD.due_on)
 OR NOT (BINARY NEW.title <=> BINARY OLD.title)
 OR NOT (NEW.opened_by_id <=> OLD.opened_by_id) OR NOT (NEW.opened_at <=> OLD.opened_at)
 OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit keeps its scope and opening';
END IF;
END"""

EXPECTED_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_exp_bi` BEFORE INSERT ON `property_audit_expected`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM property_audit a JOIN command_receipt r
  ON r.organization_id=a.organization_id AND r.command_type='{OPEN}'
  AND {_response("audit_id", "a.id")} AND {_RUNNING}
 WHERE a.id=NEW.audit_id AND a.organization_id=NEW.organization_id AND a.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expected entries are captured by the opening';
END IF;
IF NEW.entry_number <> (SELECT COALESCE(MAX(x.entry_number),0)+1 FROM property_audit_expected x
 WHERE x.audit_id=NEW.audit_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expected entry number mismatch'; END IF;
IF (NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset s
  WHERE s.id=NEW.asset_id AND s.organization_id=NEW.organization_id
  AND s.status IN ('IN_SERVICE','OUT_OF_SERVICE') AND s.home_location_id=NEW.home_location_id
  AND s.item_id=NEW.item_id AND s.variant_id <=> NEW.variant_id
  AND s.location_id <=> NEW.location_id AND s.custodian_id <=> NEW.custodian_id
  AND s.responsible_id <=> NEW.responsible_id))
 OR (NEW.assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
  WHERE g.id=NEW.assignment_id AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL
  AND g.kind IN ('TEMPORARY','INDEFINITE') AND g.home_location_id=NEW.home_location_id
  AND g.item_id=NEW.item_id AND g.variant_id <=> NEW.variant_id
  AND g.location_id <=> NEW.location_id AND g.recipient_id <=> NEW.custodian_id
  AND g.vehicle_id <=> NEW.vehicle_id AND BINARY g.vehicle_text = BINARY NEW.vehicle_text
  AND NEW.responsible_id IS NULL))
 OR (NEW.open_assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
  WHERE g.id=NEW.open_assignment_id AND g.asset_id <=> NEW.asset_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an expected entry matches its record';
END IF;
END"""

FINDING_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_fnd_bi` BEFORE INSERT ON `property_audit_finding`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('{RECORD}','{FINISH}')
 AND {_response("audit_id", "NEW.audit_id")} AND {_RUNNING}
 AND (NEW.kind='MISSING') = (r.command_type='{FINISH}'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_audit a WHERE a.id=NEW.audit_id
 AND a.organization_id=NEW.organization_id AND a.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'findings are recorded on an open audit';
END IF;
IF NEW.finding_number <> (SELECT COALESCE(MAX(x.finding_number),0)+1
 FROM property_audit_finding x WHERE x.audit_id=NEW.audit_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'finding number mismatch'; END IF;
IF (NEW.expected_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_expected x
  WHERE x.id=NEW.expected_id AND x.audit_id=NEW.audit_id AND x.asset_id <=> NEW.asset_id
  AND x.assignment_id <=> NEW.assignment_id))
 OR (NEW.expected_id IS NULL AND EXISTS (SELECT 1 FROM property_audit_expected x
  WHERE x.audit_id=NEW.audit_id AND x.asset_id <=> NEW.asset_id
  AND x.assignment_id <=> NEW.assignment_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding names its expected entry';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset s WHERE s.id=NEW.asset_id
  AND s.organization_id=NEW.organization_id AND s.home_location_id=NEW.home_location_id)
 AND NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
  AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL
  AND g.home_location_id=NEW.home_location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding is at its subject home location';
END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_finding f
 WHERE f.id=NEW.replaces_id AND f.audit_id=NEW.audit_id AND f.asset_id <=> NEW.asset_id
 AND f.assignment_id <=> NEW.assignment_id AND {_CURRENT})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding replaces a current one of its subject';
END IF;
IF NEW.condition_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset_event v
 WHERE v.id=NEW.condition_event_id AND v.command_id=NEW.command_id
 AND v.asset_id=NEW.asset_id AND v.event_type='CONDITION_CHANGED'
 AND v.condition_id <=> NEW.condition_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recorded condition is its asset event';
END IF;
END"""

RESOLUTION_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_res_bi` BEFORE INSERT ON `property_audit_resolution`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='{RECONCILE}'
 AND {_response("audit_id", "NEW.audit_id")} AND {_response("finding_id", "NEW.finding_id")}
 AND {_RUNNING})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a resolution is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_audit_finding f JOIN property_audit a ON a.id=f.audit_id
 WHERE f.id=NEW.finding_id AND f.audit_id=NEW.audit_id AND a.status='FINISHED'
 AND f.kind<>'FOUND_OK' AND {_CURRENT})
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a resolution is of a current finding of a finished audit';
END IF;
IF (NEW.asset_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset_event v
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE v.id=NEW.asset_event_id AND v.asset_id=f.asset_id))
 OR (NEW.assignment_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment_event v
  JOIN property_assignment g ON g.id=v.assignment_id
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE v.id=NEW.assignment_event_id AND (g.id=f.assignment_id OR g.asset_id=f.asset_id)))
 OR (NEW.incident_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_incident i
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE i.id=NEW.incident_id AND (i.asset_id=f.asset_id OR i.assignment_id=f.assignment_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a resolution links a record of its subject';
END IF;
END"""

_EVENT_COMMANDS = (
    f"(NEW.event_type='OPENED' AND r.command_type='{OPEN}') OR "
    f"(NEW.event_type='FINDINGS_RECORDED' AND r.command_type='{RECORD}') OR "
    f"(NEW.event_type='FINISHED' AND r.command_type='{FINISH}') OR "
    f"(NEW.event_type='CANCELLED' AND r.command_type='{CANCEL}') OR "
    f"(NEW.event_type='FINDING_RECONCILED' AND r.command_type='{RECONCILE}')"
)
AUDIT_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_prop_audit_evt_bi` BEFORE INSERT ON `property_audit_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({_quoted(AUDIT_COMMANDS)})
 AND {_response("audit_id", "NEW.audit_id")} AND ({_EVENT_COMMANDS}))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_audit_event e
 WHERE e.audit_id=NEW.audit_id) OR (NEW.event_type='OPENED') <> (NEW.sequence=1)
 OR NOT EXISTS (SELECT 1 FROM property_audit a WHERE a.id=NEW.audit_id
  AND a.organization_id=NEW.organization_id
  AND IFNULL(json_type(NEW.snapshot)='OBJECT', FALSE)
  AND IFNULL(json_unquote(json_extract(NEW.snapshot,'$.status')) = a.status, FALSE)
  AND IFNULL(json_extract(NEW.snapshot,'$.revision') = a.revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit event does not match its audit';
END IF;
END"""

NEW_TABLE_SQL = [
    *(_tenant_fk(*fk) for fk in _TENANT_FKS),
    *_CHECKS,
    SCHEDULE_INSERT_TRIGGER,
    SCHEDULE_UPDATE_TRIGGER,
    SCHEDULE_EVENT_TRIGGER,
    *_counts._append_only("property_audit_schedule_event", "cya_prop_audit_sevt"),
    AUDIT_INSERT_TRIGGER,
    AUDIT_UPDATE_TRIGGER,
    EXPECTED_TRIGGER,
    *_counts._append_only("property_audit_expected", "cya_prop_audit_exp"),
    FINDING_TRIGGER,
    *_counts._append_only("property_audit_finding", "cya_prop_audit_fnd"),
    RESOLUTION_TRIGGER,
    *_counts._append_only("property_audit_resolution", "cya_prop_audit_res"),
    AUDIT_EVENT_TRIGGER,
    *_counts._append_only("property_audit_event", "cya_prop_audit_evt"),
    (
        "CREATE TRIGGER `cya_prop_audit_bd` BEFORE DELETE ON `property_audit` FOR EACH ROW "
        "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audits are never deleted'"
    ),
    (
        "CREATE TRIGGER `cya_prop_audit_sched_bd` BEFORE DELETE ON `property_audit_schedule` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedules are never deleted'"
    ),
]
NEW_TABLE_REVERSE_SQL = [
    *(_reverse(sql) for sql in reversed(NEW_TABLE_SQL)),
    # InnoDB keeps the index it created for each foreign key; drop it too (#703).
    *(
        f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`"
        for table, _c, _t, name in _TENANT_FKS
    ),
]


# Discrepancies (DSC-1) ----------------------------------------------------------------------

_COUNT_DIFFERENCE_END = (
    " SET MESSAGE_TEXT = 'a count difference is opened by its count reconciliation';\nEND IF;\n"
)
DISCREPANCY_INSERT = _rewrite(
    _reconciliation.DISCREPANCY_INSERT,
    [
        (
            _COUNT_DIFFERENCE_END,
            _COUNT_DIFFERENCE_END
            + rf"""IF NEW.source_audit_finding_id IS NOT NULL AND NOT EXISTS (SELECT 1
  FROM property_audit_finding f
  JOIN command_receipt r ON r.organization_id=f.organization_id AND r.command_type='{FINISH}'
   AND {_response("audit_id", "f.audit_id")} AND {_RUNNING}
  WHERE f.id=NEW.source_audit_finding_id AND f.organization_id=NEW.organization_id
  AND f.kind<>'FOUND_OK' AND {_CURRENT} AND NEW.kind='PROPERTY_FINDING'
  AND NEW.opened_at=r.recorded_at AND NEW.location_id=f.home_location_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a property finding is opened by its audit finish';
END IF;
""",
        )
    ],
)
DISCREPANCY_UPDATE = _rewrite(
    _reconciliation.DISCREPANCY_UPDATE,
    [
        (
            " OR NOT (NEW.source_count_line_id <=> OLD.source_count_line_id)\n",
            " OR NOT (NEW.source_count_line_id <=> OLD.source_count_line_id)\n"
            " OR NOT (NEW.source_audit_finding_id <=> OLD.source_audit_finding_id)\n",
        )
    ],
)
_COUNT_OPENED = (
    "    AND d.source_count_line_id IS NOT NULL AND r.command_type<>"
    f"'{_reconciliation.RECONCILE}')) OR\n"
)
DISCREPANCY_EVENT = _rewrite(
    _reconciliation.DISCREPANCY_EVENT,
    [
        (
            _COUNT_OPENED,
            _COUNT_OPENED[: -len(")) OR\n")] + ")\n"
            "   AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id\n"
            f"    AND d.source_audit_finding_id IS NOT NULL AND r.command_type<>'{FINISH}')) OR\n",
        ),
        # A property finding is reconciled through its audit, never by a ledger correction.
        (
            "FOR EACH ROW BEGIN\n",
            "FOR EACH ROW BEGIN\n"
            "IF NEW.event_type='CORRECTION_LINKED' AND EXISTS (SELECT 1 FROM inventory_discrepancy d\n"
            " WHERE d.id=NEW.discrepancy_id AND d.kind='PROPERTY_FINDING')\n"
            "THEN SIGNAL SQLSTATE '45000'\n"
            " SET MESSAGE_TEXT = 'a property finding discrepancy links no correction';\n"
            "END IF;\n",
        ),
    ],
)
DISCREPANCY_SQL = [
    "DROP TRIGGER `cya_inv_discrepancy_bi`",
    DISCREPANCY_INSERT,
    "DROP TRIGGER `cya_inv_discrepancy_bu`",
    DISCREPANCY_UPDATE,
    "DROP TRIGGER `cya_inv_disc_evt_bi`",
    DISCREPANCY_EVENT,
]
DISCREPANCY_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_disc_evt_bi`",
    _reconciliation.DISCREPANCY_EVENT,
    "DROP TRIGGER `cya_inv_discrepancy_bu`",
    _reconciliation.DISCREPANCY_UPDATE,
    "DROP TRIGGER `cya_inv_discrepancy_bi`",
    _reconciliation.DISCREPANCY_INSERT,
]


# The asset's condition at audit (PROP-12) ---------------------------------------------------

_ASSET_ID = (
    "IFNULL(json_type(json_extract(r.response_body,'$.asset_id'))='STRING' AND BINARY "
    "json_unquote(json_extract(r.response_body,'$.asset_id')) = BINARY NEW.asset_id, FALSE) AND ("
)
ASSET_EVENT_TRIGGER = _rewrite(
    _conditions.ASSET_EVENT_TRIGGER,
    [
        (
            _ASSET_ID,
            f"({_ASSET_ID[: -len(' AND (')]} OR (r.command_type='{RECORD}'"
            " AND NEW.event_type='CONDITION_CHANGED' AND IFNULL(JSON_CONTAINS("
            "json_extract(r.response_body,'$.condition_asset_ids'), JSON_QUOTE(NEW.asset_id)),"
            " FALSE))) AND (",
        ),
        (
            "'PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN'))))",
            f"'PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','{RECORD}'))))",
        ),
    ],
)
ASSET_EVENT_SQL = ["DROP TRIGGER `cya_property_asset_evt_bi`", ASSET_EVENT_TRIGGER]
ASSET_EVENT_REVERSE_SQL = [
    "DROP TRIGGER `cya_property_asset_evt_bi`",
    _conditions.ASSET_EVENT_TRIGGER,
]


# The audit targets ----------------------------------------------------------------------------

# Rewritten from the latest writer, #600's 0062, keeping every target it allows.
KEPT_TARGETS = (*_thresholds.KEPT_TARGETS, "STOCK_THRESHOLD")
AUDIT_TARGET_CHECK = _rewrite(
    _thresholds.AUDIT_TARGET_CHECK,
    [("'STOCK_THRESHOLD')", "'STOCK_THRESHOLD','PROPERTY_AUDIT','PROPERTY_AUDIT_SCHEDULE')")],
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _thresholds.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            "t.organization_id=NEW.organization_id)) THEN",
            "t.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_AUDIT' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_audit pa WHERE pa.id=NEW.target_id AND "
            "pa.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_AUDIT_SCHEDULE' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_audit_schedule ps WHERE ps.id=NEW.target_id AND "
            "ps.organization_id=NEW.organization_id)) THEN",
        )
    ],
)
if any(
    f"'{kept}'" not in text
    for kept in (*KEPT_TARGETS, *TARGETS)
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
):
    raise RuntimeError("property audit target rewrite did not apply")
AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _thresholds.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK "
    f"({_thresholds.AUDIT_TARGET_CHECK})",
]

SQL = [*NEW_TABLE_SQL, *SCOPE_KEY_SQL, *DISCREPANCY_SQL, *ASSET_EVENT_SQL, *AUDIT_SQL]
# The composite tenant foreign keys go before 0060's column drops (in NEW_TABLE_REVERSE_SQL).
REVERSE_SQL = [
    *AUDIT_REVERSE_SQL,
    *ASSET_EVENT_REVERSE_SQL,
    *DISCREPANCY_REVERSE_SQL,
    *SCOPE_KEY_REVERSE_SQL,
    *NEW_TABLE_REVERSE_SQL,
]


def refuse_reverse_with_audits(apps, schema_editor):
    """Refuse to reverse while audits, schedules, their records, property-finding discrepancies,
    audit events or their commands' receipts exist."""
    alias = schema_editor.connection.alias

    def rows(name):
        return apps.get_model("cya_inventory", name)._default_manager.using(alias)

    checks = (
        rows("PropertyAuditSchedule").exists(),
        rows("PropertyAudit").exists(),
        rows("InventoryDiscrepancy").filter(source_audit_finding__isnull=False).exists(),
        apps.get_model("cya_core", "AuditEvent")
        .objects.using(alias)
        .filter(target_type__in=TARGETS)
        .exists(),
        apps.get_model("cya_core", "CommandReceipt")
        .objects.using(alias)
        .filter(command_type__in=COMMAND_TYPES)
        .exists(),
    )
    if any(checks):
        raise RuntimeError(
            "cannot reverse property audits while their records exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0065_property_audits")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_audits),
    ]
