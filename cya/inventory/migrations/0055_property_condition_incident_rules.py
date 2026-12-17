"""Tenant references, command-bound writes and append-only history of condition values and
property incidents; the asset's condition as a value its history binds; incidents changing an
asset's status; and the PROPERTY_CONDITION and PROPERTY_INCIDENT audit targets (SPEC 10.13
PROP-2, PROP-12, OQ-110, AUD-1; issue #617 part A; MariaDB 11.8).

Starting points, to re-check if this is renumbered:

- the condition value triggers are the disposition reason triggers of 0040_disposition_rules,
  renamed, with this issue's seeded defaults;
- the asset-event and asset-row triggers start from their latest writer,
  0043_property_assignment_rules;
- the audit rewrite starts from the latest audit-target writer, 0053_stock_hold_rules (#595), and
  the kept-target assert lists every target that migration admits.
"""

import importlib
import re

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The shared helpers: command-bound writes, append-only triggers and event checks (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The disposition reason triggers, the template of the condition value triggers (#594).
_reasons = importlib.import_module("cya.inventory.migrations.0040_disposition_rules")
# The asset-event and asset-row triggers' latest definition (#613).
_assets = importlib.import_module("cya.inventory.migrations.0043_property_assignment_rules")
# The latest migration that extends the audit target (STOCK_HOLD, #595).
_audit = importlib.import_module("cya.inventory.migrations.0053_stock_hold_rules")
_tables = importlib.import_module("cya.inventory.migrations.0054_property_conditions_incidents")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
_in_flight = _withdrawals._in_flight
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks
_rewrite = _assets._rewrite

REPORT = "PROPERTY_INCIDENT_REPORT"
RESOLVE = "PROPERTY_INCIDENT_RESOLVE"
ASSET_CONDITION = "PROPERTY_ASSET_CONDITION"
CONDITION_COMMANDS = (
    "PROPERTY_CONDITION_CREATE",
    "PROPERTY_CONDITION_UPDATE",
    "PROPERTY_CONDITION_SET_ACTIVE",
)
COMMAND_TYPES = (*CONDITION_COMMANDS, ASSET_CONDITION, REPORT, RESOLVE)
TARGETS = ("PROPERTY_CONDITION", "PROPERTY_INCIDENT")


# Tables that outlive this migration's reverse. Dropping a foreign key leaves the index MariaDB
# made for it, and once 0054's reverse drops the condition column that index stays on
# organization_id under the key's name, so the next forward run fails to add the key again
# (error 1061; PR #697 CI). The reverse drops that index with its key on these tables.
KEPT_TABLES = ("property_asset", "property_asset_event")


def _unapply(sql):
    reverse = _reverse(sql)
    match = re.fullmatch(r"ALTER TABLE `(\w+)` DROP FOREIGN KEY (`\w+`)", reverse)
    if match and match.group(1) in KEPT_TABLES:
        return [reverse, f"DROP INDEX IF EXISTS {match.group(2)} ON `{match.group(1)}`"]
    return reverse


def _uuid(table, name):
    return f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK (cast(`id` as char charset binary) {UUID})"


# Snapshot comparisons against any document and value expression.
def _json(doc, key):
    return f"json_extract({doc},'$.{key}')"


def _str(doc, key, value):
    j = _json(doc, key)
    return f"IFNULL(json_type({j})='STRING' AND BINARY json_unquote({j}) = BINARY {value}, FALSE)"


def _maybe_str(doc, key, value):
    j = _json(doc, key)
    return (
        f"IFNULL(IF({value} IS NULL, json_type({j})='NULL', json_type({j})='STRING'"
        f" AND BINARY json_unquote({j}) = BINARY {value}), FALSE)"
    )


def _int(doc, key, value):
    j = _json(doc, key)
    return f"IFNULL(json_type({j})='INTEGER' AND {j} = {value}, FALSE)"


# Condition values (PROP-12) ---------------------------------------------------------------------

_SEEDED_DEFAULT = " OR ".join(
    f"(BINARY NEW.seed_key = BINARY '{seed_key}' AND BINARY NEW.name = BINARY '{name}'"
    f" AND BINARY NEW.name_key = BINARY '{name_key}' AND NEW.sort_order = {order})"
    for seed_key, name, name_key, order in _tables.SEEDS
)
_RENAMES = (
    ("inventory_disposition_reason_event", "property_condition_event"),
    ("inventory_disposition_reason", "property_condition"),
    ("cya_inv_disposition_reason", "cya_property_condition"),
    ("INVENTORY_DISPOSITION_REASON_", "PROPERTY_CONDITION_"),
    ("reason_id", "condition_id"),
    ("disposition reason", "property condition"),
)


def _as_condition(sql):
    """A disposition reason trigger of 0040, made the same trigger for condition values."""
    if _reasons._SEEDED_DEFAULT in sql:
        sql = _rewrite(sql, [(_reasons._SEEDED_DEFAULT, _SEEDED_DEFAULT)], "condition seeds")
    for old, new in _RENAMES:
        sql = sql.replace(old, new)
    if "disposition" in sql or "reason" in sql:
        raise RuntimeError("condition value trigger rewrite left a disposition reason name")
    return sql


CONDITION_INSERT_TRIGGER = _as_condition(_reasons.REASON_INSERT_TRIGGER)
CONDITION_UPDATE_TRIGGER = _as_condition(_reasons.REASON_UPDATE_TRIGGER)
CONDITION_DELETE_TRIGGER = _as_condition(_reasons.REASON_DELETE_TRIGGER)
CONDITION_EVENT_TRIGGER = _as_condition(_reasons.REASON_EVENT_TRIGGER)
if any(
    f"'{seed_key}'" not in CONDITION_INSERT_TRIGGER for seed_key, *_rest in _tables.SEEDS
) or any(f"'{command}'" not in CONDITION_EVENT_TRIGGER for command in CONDITION_COMMANDS):
    raise RuntimeError("condition value trigger rewrite did not apply")


# The asset's condition (PROP-2, PROP-12) --------------------------------------------------------

# The snapshot no longer carries a free-text condition (nine keys); the condition is a column of
# the row and of each event, which only a CONDITION_CHANGED event changes, to another active
# value of the agency. Such an event comes from the asset's condition command, or from a move,
# an assignment or a return of the same asset, after that command's own event. A status change
# comes also from an incident's resolution, to the status its outcome names and with its reason,
# from in service or out of service only; the asset's status command never retires or writes off.
_ASSET_CONDITION_TEXT = (
    "\n AND IFNULL(json_type(json_extract(NEW.snapshot,'$.condition'))='STRING' AND BINARY "
    "json_unquote(json_extract(NEW.snapshot,'$.condition')) = BINARY a.`condition`, FALSE)"
)
_CONDITION_BINDING = rf"""IF NEW.event_type IN ('CREATED','CONDITION_CHANGED')
 AND NEW.condition_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_condition c
  WHERE c.id=NEW.condition_id AND c.organization_id=NEW.organization_id AND c.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an asset condition is an active value';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.status IN ('RETIRED','WRITTEN_OFF'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed asset keeps its condition';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND command_kind='PROPERTY_ASSET_MOVE' AND NOT EXISTS (
 SELECT 1 FROM property_asset_event e WHERE e.command_id=NEW.command_id
 AND e.asset_id=NEW.asset_id AND e.event_type='MOVED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a move records the condition after the move';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND command_kind IN ('{_assets.ASSIGN}','{_assets.RETURN}')
 AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id
 AND x.event_type=IF(command_kind='{_assets.ASSIGN}','ASSIGNED','RETURNED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment records the condition at issue or return';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_ASSET_STATUS'
 AND NEW.status IN ('RETIRED','WRITTEN_OFF')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'retiring or writing off is an incident resolution';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='{RESOLVE}' AND NOT EXISTS (
 SELECT 1 FROM property_incident_event x JOIN property_incident i ON i.id=x.incident_id
 JOIN property_asset a ON a.id=i.asset_id
 WHERE x.command_id=NEW.command_id AND x.event_type='RESOLVED' AND i.asset_id=NEW.asset_id
 AND i.organization_id=NEW.organization_id AND i.status='RESOLVED'
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE')
 AND BINARY NEW.reason = BINARY i.resolution_reason
 AND NEW.status <=> (CASE i.outcome WHEN 'AVAILABLE' THEN 'IN_SERVICE'
  WHEN 'UNAVAILABLE' THEN 'OUT_OF_SERVICE' WHEN 'RECOVERED' THEN i.recovered_status
  WHEN 'RETIRED' THEN 'RETIRED' WHEN 'WRITTEN_OFF' THEN 'WRITTEN_OFF' ELSE NULL END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident changes the status only to its outcome';
END IF;
END"""

ASSET_EVENT_TRIGGER = _rewrite(
    _assets.ASSET_EVENT_TRIGGER,
    [
        (
            "  (NEW.event_type='STATUS_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_STATUS',"
            f"'{_assets.ASSIGN}','{_assets.RETURN}','{_assets.CONVERT}')) OR\n",
            "  (NEW.event_type='STATUS_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_STATUS',"
            f"'{_assets.ASSIGN}','{_assets.RETURN}','{_assets.CONVERT}','{RESOLVE}')) OR\n",
        ),
        (
            "  (NEW.event_type='COST_CORRECTED' AND r.command_type='PROPERTY_ASSET_COST_CORRECT')))",
            "  (NEW.event_type='COST_CORRECTED' AND r.command_type='PROPERTY_ASSET_COST_CORRECT') OR\n"
            "  (NEW.event_type='CONDITION_CHANGED' AND r.command_type IN "
            f"('{ASSET_CONDITION}','PROPERTY_ASSET_MOVE','{_assets.ASSIGN}','{_assets.RETURN}'))))",
        ),
        (
            "\n AND NEW.acquisition_cost <=> a.acquisition_cost\n",
            "\n AND NEW.acquisition_cost <=> a.acquisition_cost\n"
            " AND NEW.condition_id <=> a.condition_id\n",
        ),
        (
            _ASSET_CONDITION_TEXT
            + "\n AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))",
            "\n AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))",
        ),
        (_ASSET_CONDITION_TEXT + "))", "))"),
        (
            "\n AND IFNULL(json_type(json_extract(NEW.snapshot,'$.condition')) IN ('STRING'), FALSE)",
            "",
        ),
        (
            " AND (NEW.event_type IN ('COST_CORRECTED') OR NEW.acquisition_cost <=> a.acquisition_cost)\n",
            " AND (NEW.event_type IN ('COST_CORRECTED') OR NEW.acquisition_cost <=> a.acquisition_cost)\n"
            " AND (NEW.event_type IN ('CONDITION_CHANGED') OR NEW.condition_id <=> a.condition_id)\n"
            " AND (NEW.event_type<>'CONDITION_CHANGED' OR (NEW.condition_id IS NOT NULL"
            " AND NOT (NEW.condition_id <=> a.condition_id)))\n",
        ),
        (
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes custody only to "
            "or from its recipient';\nEND IF;\nEND",
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes custody only to "
            "or from its recipient';\nEND IF;\n" + _CONDITION_BINDING,
        ),
    ],
    "asset event trigger",
)
ASSET_EVENT_TRIGGER = ASSET_EVENT_TRIGGER.replace(
    "IFNULL(json_length(NEW.snapshot) = 10, FALSE)", "IFNULL(json_length(NEW.snapshot) = 9, FALSE)"
)
if (
    "$.condition" in ASSET_EVENT_TRIGGER
    or "`condition`" in ASSET_EVENT_TRIGGER
    or ASSET_EVENT_TRIGGER.count("json_length(NEW.snapshot) = 9") != 2
    or ASSET_EVENT_TRIGGER.count("'CONDITION_CHANGED'") != 7
    or ASSET_EVENT_TRIGGER.count(f"'{RESOLVE}'") != 2
):
    raise RuntimeError("asset event trigger rewrite did not apply")
# 0054 dropped 0043's trigger with the text column; its reverse restores it (PR #697 host gate).
ASSET_EVENT_SQL = [ASSET_EVENT_TRIGGER]
ASSET_EVENT_REVERSE_SQL = ["DROP TRIGGER `cya_property_asset_evt_bi`"]

ASSET_ROW_TRIGGER = _rewrite(
    _assets.ASSET_ROW_TRIGGER,
    [
        (
            "IFNULL(json_length(e.snapshot) = 10, FALSE)",
            "IFNULL(json_length(e.snapshot) = 9, FALSE)",
        ),
        (
            "\n AND IFNULL(json_type(json_extract(e.snapshot,'$.condition'))='STRING' AND BINARY "
            "json_unquote(json_extract(e.snapshot,'$.condition')) = BINARY NEW.`condition`, FALSE)",
            "",
        ),
        (
            "\n AND e.acquisition_cost <=> NEW.acquisition_cost\n",
            "\n AND e.acquisition_cost <=> NEW.acquisition_cost\n"
            " AND e.condition_id <=> NEW.condition_id\n",
        ),
    ],
    "asset row trigger",
)
if "condition`" in ASSET_ROW_TRIGGER or "$.condition" in ASSET_ROW_TRIGGER:
    raise RuntimeError("asset row trigger rewrite did not apply")
ASSET_ROW_SQL = [ASSET_ROW_TRIGGER]
ASSET_ROW_REVERSE_SQL = ["DROP TRIGGER `cya_property_asset_bu`"]


# Property incidents (PROP-12, OQ-110) -----------------------------------------------------------

# An open assignment: no return has ended it (an asset's return, or a quantity's return of the
# last of it, as cya.inventory.assignment.still_open reads it).
_OPEN_ASSIGNMENT = (
    "NOT EXISTS (SELECT 1 FROM property_assignment_event x WHERE x.assignment_id=g.id"
    " AND x.event_type='RETURNED' AND (x.outstanding_quantity IS NULL"
    " OR (x.outstanding_quantity=0 AND x.issued_quantity=0)))"
)


def _report(doc, row):
    """The report's part of the snapshot (cya.inventory.incidents.snapshot) against ``row``."""
    return [
        "IFNULL(json_length(" + doc + ") = 10, FALSE)",
        _maybe_str(doc, "asset_id", f"{row}.asset_id"),
        _maybe_str(doc, "assignment_id", f"{row}.assignment_id"),
        _str(doc, "kind", f"{row}.kind"),
        _str(doc, "description", f"{row}.description"),
        _maybe_str(doc, "reported_condition_id", f"{row}.reported_condition_id"),
    ]


def _whole(doc, row):
    """The whole snapshot against ``row``."""
    return [
        *_report(doc, row),
        _str(doc, "status", f"{row}.status"),
        _maybe_str(doc, "outcome", f"{row}.outcome"),
        _maybe_str(doc, "recovered_status", f"{row}.recovered_status"),
        _str(doc, "resolution_reason", f"{row}.resolution_reason"),
        _int(doc, "revision", f"{row}.revision"),
    ]


def _j(key):
    return f"json_unquote(json_extract(NEW.snapshot,'$.{key}'))"


# A resolution's snapshot follows the outcome rules the row's CHECKs repeat: one outcome; a
# recovery after a loss, back in or out of service; a reason for retired, written off and
# recorded; the next revision.
_RESOLUTION = [
    *_report("NEW.snapshot", "i"),
    _str("NEW.snapshot", "status", "'RESOLVED'"),
    "IFNULL(json_type(json_extract(NEW.snapshot,'$.outcome'))='STRING', FALSE)",
    f"{_j('outcome')} IN ('AVAILABLE','UNAVAILABLE','RECOVERED','RETIRED','WRITTEN_OFF','RECORDED')",
    f"IF({_j('outcome')}='RECOVERED', i.kind='LOSS'"
    " AND IFNULL(json_type(json_extract(NEW.snapshot,'$.recovered_status'))='STRING', FALSE)"
    f" AND {_j('recovered_status')} IN ('IN_SERVICE','OUT_OF_SERVICE'),"
    " IFNULL(json_type(json_extract(NEW.snapshot,'$.recovered_status'))='NULL', FALSE))",
    "IFNULL(json_type(json_extract(NEW.snapshot,'$.resolution_reason'))='STRING', FALSE)",
    f"({_j('outcome')} NOT IN ('RETIRED','WRITTEN_OFF','RECORDED')"
    f" OR {_j('resolution_reason')} REGEXP '[^[:space:]]')",
    _int("NEW.snapshot", "revision", "i.revision + 1"),
]

INCIDENT_INSERT_TRIGGER = (
    r"""CREATE TRIGGER `cya_property_incident_bi` BEFORE INSERT ON `property_incident`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "incident_id",
        "NEW.id",
        "property_incident_event",
        (REPORT,),
        "an incident is reported by its command",
    )
    + rf"""IF NOT (NEW.revision <=> 1) OR NOT (NEW.status <=> 'OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new incident is open'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='{REPORT}' AND r.actor_user_id=NEW.reported_by_id
 AND r.recorded_at=NEW.reported_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident is reported by its actor at its instant';
END IF;
IF NEW.assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
 WHERE g.id=NEW.assignment_id AND g.organization_id=NEW.organization_id
 AND g.asset_id <=> NEW.asset_id AND {_OPEN_ASSIGNMENT})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident names an open assignment of its subject';
END IF;
IF NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id
 AND a.status NOT IN ('RETIRED','WRITTEN_OFF'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed asset takes no new incident';
END IF;
IF NEW.reported_condition_id IS NOT NULL AND (NEW.asset_id IS NULL OR NOT EXISTS (
 SELECT 1 FROM property_condition c WHERE c.id=NEW.reported_condition_id
 AND c.organization_id=NEW.organization_id AND c.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a reported condition is an active value of an asset';
END IF;
END"""
)

# The report never changes; an open incident is resolved once, to its RESOLVED event, by that
# event's actor at its instant. A quantity, a permanent issue or a closed asset is recorded only.
INCIDENT_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_property_incident_bu` BEFORE UPDATE
ON `property_incident`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.asset_id <=> OLD.asset_id) OR NOT (NEW.assignment_id <=> OLD.assignment_id)
 OR NOT (BINARY NEW.kind <=> BINARY OLD.kind)
 OR NOT (BINARY NEW.description <=> BINARY OLD.description)
 OR NOT (NEW.reported_condition_id <=> OLD.reported_condition_id)
 OR NOT (NEW.reported_by_id <=> OLD.reported_by_id) OR NOT (NEW.reported_at <=> OLD.reported_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident report is fixed'; END IF;
IF NOT (OLD.status <=> 'OPEN') OR NOT (NEW.status <=> 'RESOLVED')
 OR NOT (NEW.revision <=> OLD.revision + 1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident is resolved once'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident_event e WHERE e.incident_id=NEW.id
 AND e.organization_id=NEW.organization_id AND e.event_type='RESOLVED'
 AND e.actor_user_id <=> NEW.resolved_by_id AND e.recorded_at <=> NEW.resolved_at
 AND {" AND ".join(_whole("e.snapshot", "NEW"))})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident resolution needs its event';
END IF;
IF NOT (NEW.outcome <=> 'RECORDED') AND NOT EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a recorded outcome for this incident';
END IF;
END"""

INCIDENT_DELETE_TRIGGER = (
    "CREATE TRIGGER `cya_property_incident_bd` BEFORE DELETE ON `property_incident` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incidents are never deleted'"
)

# AUD-1: each event comes from its command, in sequence, by the command's actor at its instant.
# The report repeats the new incident and its reporter; the resolution follows the open
# incident's report with the outcome rules, and the incident then changes to it.
INCIDENT_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_property_incident_evt_bi` BEFORE INSERT
ON `property_incident_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.incident_id AND (
  (NEW.event_type='REPORTED' AND r.command_type='{REPORT}') OR
  (NEW.event_type='RESOLVED' AND r.command_type='{RESOLVE}')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_incident_event e
 WHERE e.incident_id=NEW.incident_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident i WHERE i.id=NEW.incident_id
 AND i.organization_id=NEW.organization_id AND i.status='OPEN' AND IF(NEW.event_type='REPORTED',
  i.reported_by_id <=> NEW.actor_user_id AND i.reported_at <=> NEW.recorded_at
  AND {" AND ".join(_whole("NEW.snapshot", "i"))},
  {" AND ".join(_RESOLUTION)}))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event does not match its incident';
END IF;
END"""


SQL = [
    # Condition values: settings, never deleted; each change an event of its command.
    _uuid("property_condition", "cya_property_condition_uuid"),
    _tenant_fk(
        "property_condition_event",
        "condition_id",
        "property_condition",
        "cya_property_cond_evt_cond_org_fk",
    ),
    CONDITION_INSERT_TRIGGER,
    CONDITION_UPDATE_TRIGGER,
    CONDITION_DELETE_TRIGGER,
    CONDITION_EVENT_TRIGGER,
    *_event_checks("property_condition_event", "cya_property_condition_evt"),
    *_append_only("property_condition_event", "cya_property_condition_evt"),
    # The asset's condition and its history's.
    _tenant_fk(
        "property_asset", "condition_id", "property_condition", "cya_property_asset_cond_org_fk"
    ),
    _tenant_fk(
        "property_asset_event",
        "condition_id",
        "property_condition",
        "cya_property_asset_evt_cond_org_fk",
    ),
    # Incidents.
    _uuid("property_incident", "cya_property_incident_uuid"),
    _tenant_fk(
        "property_incident", "asset_id", "property_asset", "cya_property_incident_asset_org_fk"
    ),
    _tenant_fk(
        "property_incident",
        "assignment_id",
        "property_assignment",
        "cya_property_incident_asgn_org_fk",
    ),
    _tenant_fk(
        "property_incident",
        "reported_condition_id",
        "property_condition",
        "cya_property_incident_cond_org_fk",
    ),
    _tenant_fk("property_incident", "reported_by_id", "user", "cya_property_incident_rep_org_fk"),
    _tenant_fk("property_incident", "resolved_by_id", "user", "cya_property_incident_res_org_fk"),
    INCIDENT_INSERT_TRIGGER,
    INCIDENT_UPDATE_TRIGGER,
    INCIDENT_DELETE_TRIGGER,
    # Their history.
    *_event_checks("property_incident_event", "cya_property_incident_evt"),
    _tenant_fk(
        "property_incident_event",
        "incident_id",
        "property_incident",
        "cya_property_incident_evt_doc_org_fk",
    ),
    INCIDENT_EVENT_TRIGGER,
    *_append_only("property_incident_event", "cya_property_incident_evt"),
]


# Audit targets ----------------------------------------------------------------------------------

KEPT_TARGETS = (*_audit.KEPT_TARGETS, "STOCK_HOLD")
_CHECK_TAIL = "'INSPECTION_ITEM_CATALOG_MAP','STOCK_HOLD')"
_GUARD_TAIL = (
    " SELECT 1 FROM stock_hold h WHERE h.id=NEW.target_id AND "
    "h.organization_id=NEW.organization_id)) THEN"
)
AUDIT_TARGET_CHECK = _rewrite(
    _audit.AUDIT_TARGET_CHECK,
    [
        (
            _CHECK_TAIL,
            "'INSPECTION_ITEM_CATALOG_MAP','STOCK_HOLD','PROPERTY_CONDITION','PROPERTY_INCIDENT')",
        )
    ],
    "audit target check",
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _audit.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            _GUARD_TAIL,
            " SELECT 1 FROM stock_hold h WHERE h.id=NEW.target_id AND "
            "h.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_CONDITION' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_condition pc WHERE pc.id=NEW.target_id AND "
            "pc.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_INCIDENT' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_incident pi WHERE pi.id=NEW.target_id AND "
            "pi.organization_id=NEW.organization_id)) THEN",
        )
    ],
    "audit target guard",
)
if any(
    text.count(f"'{target}'") != 1
    for target in TARGETS
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
) or any(
    f"'{kept}'" not in text
    for kept in KEPT_TARGETS
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
):
    raise RuntimeError("property condition and incident audit target rewrite did not apply")

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _audit.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_audit.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_incident_rows(apps, schema_editor):
    """Refuse to reverse while incidents, condition history, recorded conditions, audit events
    of the new targets or receipts of the new commands exist: dropping them would orphan the ids
    that append-only history names. Untouched seeded values are removed by 0054's reverse."""
    alias = schema_editor.connection.alias
    for name in ("PropertyIncident", "PropertyIncidentEvent", "PropertyConditionEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse property incidents while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    asset = apps.get_model("cya_inventory", "PropertyAsset")
    asset_event = apps.get_model("cya_inventory", "PropertyAssetEvent")
    if (
        asset.objects.using(alias).filter(condition__isnull=False).exists()
        or asset_event.objects.using(alias).filter(condition__isnull=False).exists()
    ):
        raise RuntimeError(
            "cannot reverse property conditions while an asset or its history names one; "
            "restore a backup or rebuild the database instead"
        )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type__in=TARGETS).exists():
        raise RuntimeError(
            "cannot reverse property incidents while audit events refer to them; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse property incidents while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0054_property_conditions_incidents")]

    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_unapply(sql)) for sql in SQL),
        migrations.RunSQL(sql=ASSET_EVENT_SQL, reverse_sql=ASSET_EVENT_REVERSE_SQL),
        migrations.RunSQL(sql=ASSET_ROW_SQL, reverse_sql=ASSET_ROW_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_incident_rows),
    ]
