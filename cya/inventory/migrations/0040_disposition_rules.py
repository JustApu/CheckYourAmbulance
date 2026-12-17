"""Tenant references, draft-only lifecycle, append-only disposition/reason history, the
DISPOSITION ledger command, and the INVENTORY_DISPOSITION / INVENTORY_DISPOSITION_REASON audit
targets (SPEC 10.8 MOV-3, MOV-11, 10.7 LED-5, AUD-1, issue #594; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_latest = importlib.import_module("cya.inventory.migrations.0038_transfer_rules")
_dispositions = importlib.import_module("cya.inventory.migrations.0039_dispositions")
_receipt_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _withdrawals.ROLES
_text = _receipts._text
_maybe_text = _receipts._maybe_text
_integer = _receipts._integer
_json = _receipts._json
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks
_in_flight = _withdrawals._in_flight
_maybe_integer = _withdrawals._maybe_integer
_boolean = _withdrawals._boolean
_at = _withdrawals._at
_snapshot_text = _receipt_types._snapshot_text
_snapshot_integer = _receipt_types._snapshot_integer
_snapshot_boolean = _receipt_types._snapshot_boolean

INSTANT = "'%Y-%m-%dT%H:%i:%s.%fZ'"

KEPT_TARGETS = (
    "INVENTORY_DISCREPANCY",
    "INVENTORY_RECEIPT",
    "PROPERTY_ASSET",
    "RECEIPT_TYPE",
    "INVENTORY_WITHDRAWAL",
    "INVENTORY_DESTINATION",
    "INVENTORY_COUNT",
    "INVENTORY_RETURN",
    "INVENTORY_TRANSFER",
)

AUDIT_TARGET_CHECK = _latest.AUDIT_TARGET_CHECK.replace(
    "'INVENTORY_COUNT','INVENTORY_RETURN','INVENTORY_TRANSFER')",
    "'INVENTORY_COUNT','INVENTORY_RETURN','INVENTORY_TRANSFER','INVENTORY_DISPOSITION',"
    "'INVENTORY_DISPOSITION_REASON')",
)
CREATE_AUDIT_TARGET_GUARD = _latest.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_DISPOSITION' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_disposition d WHERE d.id=NEW.target_id AND "
    "d.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_DISPOSITION_REASON' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_disposition_reason r WHERE r.id=NEW.target_id AND "
    "r.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_DISPOSITION'") != 1
    or AUDIT_TARGET_CHECK.count("'INVENTORY_DISPOSITION_REASON'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_DISPOSITION'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_DISPOSITION_REASON'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("disposition audit target rewrite did not apply")

LEDGER_TRIGGER = _latest.LEDGER_TRIGGER.replace(
    "  OR (r.command_type='INVENTORY_TRANSFER_POST' AND NEW.transaction_type='TRANSFER'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
    "  OR (r.command_type='INVENTORY_TRANSFER_POST' AND NEW.transaction_type='TRANSFER'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
    "  OR (r.command_type='INVENTORY_DISPOSITION_POST' AND NEW.transaction_type='DISPOSITION'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
)
if any(
    LEDGER_TRIGGER.count(command) != 1
    for command in (
        "INVENTORY_DISPOSITION_POST",
        "INVENTORY_TRANSFER_POST",
        "INVENTORY_RETURN_POST",
        "INVENTORY_WITHDRAWAL_POST",
        "INVENTORY_RECEIPT_POST",
    )
):
    raise RuntimeError("disposition ledger trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _latest.LEDGER_TRIGGER]


# Disposition reasons ---------------------------------------------------------------------------


def _reason_snapshot_is(doc, *, name, seed_key, sort_order, active, revision):
    """SQL that is true when the reason snapshot ``doc`` holds exactly these five values."""
    return " AND ".join(
        [
            f"IFNULL(json_length({doc}) = 5, FALSE)",
            _snapshot_text(doc, "$.name", name),
            _snapshot_text(doc, "$.seed_key", seed_key)
            if seed_key == "seed_key"  # replaced below for nullable values
            else _snapshot_text(doc, "$.seed_key", seed_key),
            _snapshot_integer(doc, "$.sort_order", sort_order),
            _snapshot_boolean(doc, "$.active", active),
            _snapshot_integer(doc, "$.revision", revision),
        ]
    )


def _reason_seed_is(doc, seed_key, name, name_key, sort_order):
    """SQL that is true when the seed snapshot ``doc`` matches its frozen default."""
    return " AND ".join(
        [
            f"IFNULL(json_length({doc}) = 5, FALSE)",
            _snapshot_text(doc, "$.name", f"'{name}'"),
            _snapshot_text(doc, "$.seed_key", f"'{seed_key}'"),
            _snapshot_integer(doc, "$.sort_order", str(sort_order)),
            _snapshot_boolean(doc, "$.active", "TRUE"),
            _snapshot_integer(doc, "$.revision", "1"),
        ]
    )


_SEEDED_DEFAULT = " OR ".join(
    f"(BINARY NEW.seed_key = BINARY '{seed_key}' AND BINARY NEW.name = BINARY '{name}'"
    f" AND BINARY NEW.name_key = BINARY '{name_key}' AND NEW.sort_order = {order})"
    for seed_key, name, name_key, order in (
        ("EXPIRED", "Expired", "expired", 10),
        ("DAMAGED", "Damaged", "damaged", 20),
        ("DISCARDED", "Discarded", "discarded", 30),
        ("RETURNED_TO_SUPPLIER", "Returned to supplier", "returned to supplier", 40),
    )
)

REASON_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_reason_bi`
BEFORE INSERT ON `inventory_disposition_reason`
FOR EACH ROW BEGIN
IF NEW.seed_key IS NULL THEN
 IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
   AND r.command_type='INVENTORY_DISPOSITION_REASON_CREATE'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reason_id'))=NEW.id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new disposition reason needs its command';
 END IF;
ELSEIF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT ({_SEEDED_DEFAULT})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a seeded disposition reason must be its default';
END IF;
END"""

# The reason snapshot's five values, checked against a live row alias (name, seed_key, sort_order,
# active, revision). The seed key is immutable; it is checked with NULL-safe text comparison.
REASON_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_reason_bu`
BEFORE UPDATE ON `inventory_disposition_reason`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (BINARY NEW.seed_key <=> BINARY OLD.seed_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.sort_order <=> OLD.sort_order) OR NOT (NEW.active <=> OLD.active)
 OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (
  SELECT 1 FROM inventory_disposition_reason_event e
  WHERE e.reason_id=NEW.id AND e.organization_id=NEW.organization_id
   AND e.sequence=(SELECT MAX(m.sequence) FROM inventory_disposition_reason_event m
    WHERE m.reason_id=NEW.id)
   AND IFNULL(json_length(e.snapshot) = 5, FALSE)
   AND {_snapshot_text("e.snapshot", "$.name", "NEW.name")}
   AND IFNULL(IF(NEW.seed_key IS NULL, json_type(json_extract(e.snapshot,'$.seed_key'))='NULL',
    json_type(json_extract(e.snapshot,'$.seed_key'))='STRING'
    AND BINARY json_unquote(json_extract(e.snapshot,'$.seed_key')) = BINARY NEW.seed_key), FALSE)
   AND {_snapshot_integer("e.snapshot", "$.sort_order", "NEW.sort_order")}
   AND {_snapshot_boolean("e.snapshot", "$.active", "NEW.active")}
   AND {_snapshot_integer("e.snapshot", "$.revision", "NEW.revision")})
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason change needs its event';
 END IF;
END IF;
END"""


def _reason_event_matches(alias, event_type, prefix):
    """The snapshot's five values for a command event, against the live reason ``alias``."""
    name = f"{alias}.name"
    seed = f"{alias}.seed_key"
    sort = f"{alias}.sort_order"
    active = f"{alias}.active"
    revision = f"{alias}.revision"
    checks = [
        f"IFNULL(json_length({prefix}.snapshot) = 5, FALSE)",
        _snapshot_text(f"{prefix}.snapshot", "$.name", name),
        f"IFNULL(IF({seed} IS NULL, json_type(json_extract({prefix}.snapshot,'$.seed_key'))='NULL',"
        f" json_type(json_extract({prefix}.snapshot,'$.seed_key'))='STRING'"
        f" AND BINARY json_unquote(json_extract({prefix}.snapshot,'$.seed_key')) = BINARY {seed}), FALSE)",
        _snapshot_integer(f"{prefix}.snapshot", "$.sort_order", sort),
        _snapshot_boolean(f"{prefix}.snapshot", "$.active", active),
        _snapshot_integer(f"{prefix}.snapshot", "$.revision", revision),
    ]
    if event_type == "CREATED":
        return " AND ".join(checks)
    if event_type == "UPDATED":
        return (
            f"IFNULL(json_length({prefix}.snapshot) = 5, FALSE)"
            f" AND IFNULL(json_type(json_extract({prefix}.snapshot,'$.name'))='STRING', FALSE)"
            f" AND IFNULL(IF({seed} IS NULL, json_type(json_extract({prefix}.snapshot,'$.seed_key'))='NULL',"
            f" json_type(json_extract({prefix}.snapshot,'$.seed_key'))='STRING'"
            f" AND BINARY json_unquote(json_extract({prefix}.snapshot,'$.seed_key')) = BINARY {seed}), FALSE)"
            f" AND IFNULL(json_type(json_extract({prefix}.snapshot,'$.sort_order'))='INTEGER', FALSE)"
            f" AND {_snapshot_boolean(prefix + '.snapshot', '$.active', active)}"
            f" AND {_snapshot_integer(prefix + '.snapshot', '$.revision', f'{revision} + 1')}"
        )
    wanted = "FALSE" if event_type == "DEACTIVATED" else "TRUE"
    return (
        f"IFNULL(json_length({prefix}.snapshot) = 5, FALSE)"
        f" AND {_snapshot_text(prefix + '.snapshot', '$.name', name)}"
        f" AND IFNULL(IF({seed} IS NULL, json_type(json_extract({prefix}.snapshot,'$.seed_key'))='NULL',"
        f" json_type(json_extract({prefix}.snapshot,'$.seed_key'))='STRING'"
        f" AND BINARY json_unquote(json_extract({prefix}.snapshot,'$.seed_key')) = BINARY {seed}), FALSE)"
        f" AND {_snapshot_integer(prefix + '.snapshot', '$.sort_order', sort)}"
        f" AND {_snapshot_boolean(prefix + '.snapshot', '$.active', wanted)}"
        f" AND {_snapshot_integer(prefix + '.snapshot', '$.revision', f'{revision} + 1')}"
    )


REASON_DELETE_TRIGGER = (
    "CREATE TRIGGER `cya_inv_disposition_reason_bd` BEFORE DELETE "
    "ON `inventory_disposition_reason` FOR EACH ROW SIGNAL SQLSTATE '45000' "
    "SET MESSAGE_TEXT = 'disposition reasons are never deleted'"
)


REASON_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_reason_evt_bi`
BEFORE INSERT ON `inventory_disposition_reason_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reason_id'))=NEW.reason_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DISPOSITION_REASON_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DISPOSITION_REASON_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED')
   AND r.command_type='INVENTORY_DISPOSITION_REASON_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1
 FROM inventory_disposition_reason_event e WHERE e.reason_id=NEW.reason_id)
 OR (NEW.sequence = 1 AND NEW.event_type <> 'CREATED'
  AND (SELECT seed_key FROM inventory_disposition_reason r
   WHERE r.id=NEW.reason_id) IS NULL)
 OR (NEW.sequence > 1 AND NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event sequence mismatch';
END IF;
SELECT r.revision INTO live_revision FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM inventory_disposition_reason_event e
 WHERE e.reason_id=NEW.reason_id AND e.sequence=NEW.sequence-1
 AND NOT {_snapshot_integer("e.snapshot", "$.revision", "live_revision")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN {_reason_event_matches("r", "CREATED", "NEW")}
 WHEN 'UPDATED' THEN {_reason_event_matches("r", "UPDATED", "NEW")}
 WHEN 'DEACTIVATED' THEN {_reason_event_matches("r", "DEACTIVATED", "NEW")}
 WHEN 'REACTIVATED' THEN {_reason_event_matches("r", "REACTIVATED", "NEW")}
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event does not match its row';
END IF;
END"""


# Dispositions ---------------------------------------------------------------------------------


_LINE_DISPOSITION = "(SELECT x.disposition_id FROM inventory_disposition_line x WHERE x.id={line})"
_DRAFT_OF_LINE = (
    "SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x"
    " ON x.disposition_id=w.id WHERE x.id={line} AND w.status='DRAFT'"
)


def _uuid(table, name):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK "
        f"(cast(`id` as char charset binary) {UUID})"
    )


def _reason_seed_check(alias, supplier_column):
    """The supplier rule for a disposition header: only the supplier-return seed names one."""
    return (
        f"IF (SELECT seed_key FROM inventory_disposition_reason r WHERE r.id={alias}.reason_id"
        f" AND r.organization_id={alias}.organization_id) = 'RETURNED_TO_SUPPLIER' THEN"
        f" IF {supplier_column} IS NULL OR NOT EXISTS (SELECT 1 FROM supplier s"
        f" WHERE s.id={supplier_column} AND s.organization_id={alias}.organization_id)"
        " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier return needs its supplier';"
        " END IF;"
        f" ELSEIF {supplier_column} IS NOT NULL THEN"
        " SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supplier return names a supplier';"
        " END IF;"
    )


DISPOSITION_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_bi`
BEFORE INSERT ON `inventory_disposition`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition starts as a draft'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_DISPOSITION_CREATE'
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition starts with its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND r.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new disposition needs an active reason';
END IF;
{_reason_seed_check("NEW", "NEW.supplier_id")}
END"""

DISPOSITION_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_bu`
BEFORE UPDATE ON `inventory_disposition`
FOR EACH ROW BEGIN
{
    _in_flight(
        "NEW.organization_id",
        "disposition_id",
        "NEW.id",
        "inventory_disposition_event",
        (
            "INVENTORY_DISPOSITION_UPDATE",
            "INVENTORY_DISPOSITION_DISCARD",
            "INVENTORY_DISPOSITION_POST",
        ),
        "a disposition changes only by its command",
    )
}
IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded disposition never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.reason_id <=> OLD.reason_id)
 OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NOT (NEW.reason_id <=> OLD.reason_id) AND NOT EXISTS (
 SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND r.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a changed disposition needs an active reason';
END IF;
{_reason_seed_check("NEW", "NEW.supplier_id")}
IF NEW.status = 'POSTED' AND (
 NEW.posted_transaction_id IS NULL OR NEW.posted_at IS NULL
 OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.disposition_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.disposition_id=NEW.id
  AND (x.removed IS NULL OR x.removed <> x.base_quantity))
 OR EXISTS (SELECT 1 FROM inventory_disposition_pick k
  JOIN inventory_disposition_line x ON x.id=k.line_id
  WHERE x.disposition_id=NEW.id AND (k.removed IS NULL OR k.removed <> k.quantity))
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
   AND t.transaction_type='DISPOSITION' AND t.recorded_at=NEW.posted_at
   AND c.command_type='INVENTORY_DISPOSITION_POST'
   AND t.line_count=(SELECT COUNT(*) FROM inventory_disposition_pick k
    JOIN inventory_disposition_line x ON x.id=k.line_id
    WHERE x.disposition_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_disposition_pick k
  JOIN inventory_disposition_line x ON x.id=k.line_id
  WHERE x.disposition_id=NEW.id AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
   AND g.base_quantity = -k.quantity))
)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted disposition records its posting';
END IF;
IF NEW.status = 'DISCARDED' AND (NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a discarded disposition has no posting';
END IF;
END"""

DISPOSITION_DELETE_TRIGGER = (
    "CREATE TRIGGER `cya_inv_disposition_bd` BEFORE DELETE ON `inventory_disposition` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'dispositions are never deleted'"
)

LINE_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_line_bi`
BEFORE INSERT ON `inventory_disposition_line`
FOR EACH ROW BEGIN
{
    _in_flight(
        "NEW.organization_id",
        "disposition_id",
        "NEW.disposition_id",
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_CREATE", "INVENTORY_DISPOSITION_UPDATE"),
        "disposition lines change only by their command",
    )
}
IF NOT EXISTS (SELECT 1 FROM inventory_disposition w WHERE w.id=NEW.disposition_id
 AND w.organization_id=NEW.organization_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
IF NEW.removed IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line posts only with its draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition line unit is not of its target';
END IF;
END"""

LINE_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_line_bu`
BEFORE UPDATE ON `inventory_disposition_line`
FOR EACH ROW BEGIN
{
    _in_flight(
        "OLD.organization_id",
        "disposition_id",
        "OLD.disposition_id",
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_POST",),
        "disposition lines change only by their command",
    )
}
IF NOT EXISTS ({_DRAFT_OF_LINE.format(line="OLD.id")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
IF OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.disposition_id <=> OLD.disposition_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.line_number <=> OLD.line_number) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.physical_override <=> OLD.physical_override)
 OR NEW.removed <> NEW.base_quantity
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line changes only by posting';
END IF;
IF EXISTS (SELECT 1 FROM inventory_disposition_pick k
 WHERE k.line_id=NEW.id AND k.removed IS NULL)
 OR NEW.removed <> (SELECT COALESCE(SUM(k.removed),0) FROM inventory_disposition_pick k
  WHERE k.line_id=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line removes what its picks did';
END IF;
END"""

LINE_DELETE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_line_bd`
BEFORE DELETE ON `inventory_disposition_line`
FOR EACH ROW BEGIN
{
    _in_flight(
        "OLD.organization_id",
        "disposition_id",
        "OLD.disposition_id",
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_UPDATE",),
        "disposition lines change only by their command",
    )
}
IF NOT EXISTS ({_DRAFT_OF_LINE.format(line="OLD.id")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
END"""

PICK_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_pick_bi`
BEFORE INSERT ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
{
    _in_flight(
        "NEW.organization_id",
        "disposition_id",
        _LINE_DISPOSITION.format(line="NEW.line_id"),
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_CREATE", "INVENTORY_DISPOSITION_UPDATE"),
        "disposition picks change only by their command",
    )
}
IF NOT EXISTS ({_DRAFT_OF_LINE.format(line="NEW.line_id")} AND x.removed IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=x.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line'; END IF;
IF EXISTS (SELECT 1 FROM inventory_disposition_pick k
 JOIN inventory_disposition_line x ON x.id=k.line_id
 WHERE x.disposition_id={_LINE_DISPOSITION.format(line="NEW.line_id")}
 AND k.balance_id=NEW.balance_id AND k.id <> NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a stock group appears once in a disposition';
END IF;
END"""

PICK_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_pick_bu`
BEFORE UPDATE ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
{
    _in_flight(
        "OLD.organization_id",
        "disposition_id",
        _LINE_DISPOSITION.format(line="OLD.line_id"),
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_POST",),
        "disposition picks change only by their command",
    )
}
IF NOT EXISTS ({_DRAFT_OF_LINE.format(line="OLD.line_id")})
 OR OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.line_id <=> OLD.line_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.pick_number <=> OLD.pick_number) OR NOT (NEW.balance_id <=> OLD.balance_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NEW.removed <> NEW.quantity
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition pick changes only by posting';
END IF;
END"""

PICK_DELETE_TRIGGER = rf"""CREATE TRIGGER `cya_inv_disposition_pick_bd`
BEFORE DELETE ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
{
    _in_flight(
        "OLD.organization_id",
        "disposition_id",
        _LINE_DISPOSITION.format(line="OLD.line_id"),
        "inventory_disposition_event",
        ("INVENTORY_DISPOSITION_UPDATE",),
        "disposition picks change only by their command",
    )
}
IF NOT EXISTS ({_DRAFT_OF_LINE.format(line="OLD.line_id")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only in a draft';
END IF;
END"""


# Disposition history --------------------------------------------------------------------------

_HEADER = [
    _text("$.status", "h.status"),
    _integer("$.revision", "h.revision"),
    _text("$.reason_id", "h.reason_id"),
    _text("$.reason_name", "r.name"),
    _maybe_text("$.supplier_id", "h.supplier_id"),
    _maybe_text("$.supplier_name", "s.name"),
    _text("$.notes", "h.notes"),
    _maybe_text("$.posted_transaction_id", "h.posted_transaction_id"),
    _maybe_text("$.posted_at", f"DATE_FORMAT(h.posted_at,{INSTANT})"),
]
_LINE = [
    _text(_at("p", "line_id"), "x.id"),
    _integer(_at("p", "line_number"), "x.line_number"),
    _text(_at("p", "item_id"), "x.item_id"),
    _maybe_text(_at("p", "variant_id"), "x.variant_id"),
    _maybe_text(_at("p", "unit_conversion_id"), "x.unit_conversion_id"),
    _integer(_at("p", "quantity"), "x.quantity"),
    _integer(_at("p", "base_quantity"), "x.base_quantity"),
    _text(_at("p", "location_id"), "x.location_id"),
    _boolean(_at("p", "physical_override"), "x.physical_override"),
    _maybe_integer(_at("p", "removed"), "x.removed"),
]
_PICK = [
    _integer(_at("q", "pick_number"), "k.pick_number"),
    _text(_at("q", "balance_id"), "k.balance_id"),
    _integer(_at("q", "quantity"), "k.quantity"),
    _maybe_integer(_at("q", "removed"), "k.removed"),
]

DISPOSITION_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_disposition_evt_bi` BEFORE INSERT
ON `inventory_disposition_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE j INT DEFAULT 0;
DECLARE m INT DEFAULT 0;
DECLARE l CHAR(36);
DECLARE p VARCHAR(32);
DECLARE q VARCHAR(64);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.disposition_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DISPOSITION_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DISPOSITION_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_DISPOSITION_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_DISPOSITION_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_disposition_event e
 WHERE e.disposition_id=NEW.disposition_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition h
 JOIN inventory_disposition_reason r ON r.id=h.reason_id AND r.organization_id=h.organization_id
 LEFT JOIN supplier s ON s.id=h.supplier_id AND s.organization_id=h.organization_id
 WHERE h.id=NEW.disposition_id AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event does not match its document';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_disposition_line x WHERE x.disposition_id=NEW.disposition_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_disposition_line x WHERE x.disposition_id=NEW.disposition_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 11, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_disposition_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_disposition_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 4, FALSE)
   AND """
    + "\n   AND ".join(_PICK)
    + r""")
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END"""
)


SQL = [
    # Tenant references and UUIDs.
    _uuid("inventory_disposition_reason", "cya_inv_disposition_reason_uuid"),
    _uuid("inventory_disposition", "cya_inv_disposition_uuid"),
    _uuid("inventory_disposition_line", "cya_inv_disposition_line_uuid"),
    _uuid("inventory_disposition_pick", "cya_inv_disposition_pick_uuid"),
    _tenant_fk(
        "inventory_disposition_reason_event",
        "reason_id",
        "inventory_disposition_reason",
        "cya_inv_disp_reason_evt_reason_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition",
        "reason_id",
        "inventory_disposition_reason",
        "cya_inv_disposition_reason_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition",
        "supplier_id",
        "supplier",
        "cya_inv_disposition_supplier_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition",
        "created_by_id",
        "user",
        "cya_inv_disposition_creator_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition",
        "posted_transaction_id",
        "ledger_transaction",
        "cya_inv_disposition_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_line",
        "disposition_id",
        "inventory_disposition",
        "cya_inv_disposition_line_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_line",
        "item_id",
        "catalog_item",
        "cya_inv_disposition_line_item_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_line",
        "variant_id",
        "catalog_variant",
        "cya_inv_disposition_line_variant_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_line",
        "unit_conversion_id",
        "unit_conversion",
        "cya_inv_disposition_line_unit_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_line",
        "location_id",
        "storage_location",
        "cya_inv_disposition_line_location_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_pick",
        "line_id",
        "inventory_disposition_line",
        "cya_inv_disposition_pick_line_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_pick",
        "balance_id",
        "stock_balance",
        "cya_inv_disposition_pick_balance_org_fk",
    ),
    _tenant_fk(
        "inventory_disposition_event",
        "disposition_id",
        "inventory_disposition",
        "cya_inv_disposition_evt_doc_org_fk",
    ),
    REASON_INSERT_TRIGGER,
    REASON_UPDATE_TRIGGER,
    REASON_DELETE_TRIGGER,
    REASON_EVENT_TRIGGER,
    *_append_only("inventory_disposition_reason_event", "cya_inv_disposition_reason_evt"),
    DISPOSITION_INSERT_TRIGGER,
    DISPOSITION_UPDATE_TRIGGER,
    DISPOSITION_DELETE_TRIGGER,
    LINE_INSERT_TRIGGER,
    LINE_UPDATE_TRIGGER,
    LINE_DELETE_TRIGGER,
    PICK_INSERT_TRIGGER,
    PICK_UPDATE_TRIGGER,
    PICK_DELETE_TRIGGER,
    DISPOSITION_EVENT_TRIGGER,
    *_event_checks("inventory_disposition_event", "cya_inv_disposition_evt"),
    *_append_only("inventory_disposition_event", "cya_inv_disposition_evt"),
    # Reason events also need the shared event checks (uuid, snapshot object, roles, tenant FKs).
    *_event_checks("inventory_disposition_reason_event", "cya_inv_disposition_reason_evt"),
]

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _latest.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_latest.AUDIT_TARGET_CHECK})",
]

COMMAND_TYPES = (
    "INVENTORY_DISPOSITION_CREATE",
    "INVENTORY_DISPOSITION_UPDATE",
    "INVENTORY_DISPOSITION_DISCARD",
    "INVENTORY_DISPOSITION_POST",
    "INVENTORY_DISPOSITION_REASON_CREATE",
    "INVENTORY_DISPOSITION_REASON_UPDATE",
    "INVENTORY_DISPOSITION_REASON_SET_ACTIVE",
)


def refuse_reverse_with_disposition_rows(apps, schema_editor):
    """Refuse to reverse while dispositions or reasons, their history or commands exist."""
    alias = schema_editor.connection.alias
    for name in (
        "InventoryDisposition",
        "InventoryDispositionLine",
        "InventoryDispositionPick",
        "InventoryDispositionEvent",
        "InventoryDispositionReasonEvent",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse dispositions while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    reason = apps.get_model("cya_inventory", "InventoryDispositionReason")
    defaults = {
        seed_key: (name, name_key, order) for seed_key, name, name_key, order in _dispositions.SEEDS
    }
    for row in reason.objects.using(alias).all():
        if row.seed_key not in defaults:
            raise RuntimeError("cannot reverse disposition reasons after an agency added one")
        name, name_key, order = defaults[row.seed_key]
        if (
            row.name != name
            or row.name_key != name_key
            or row.sort_order != order
            or not row.active
            or row.revision != 1
        ):
            raise RuntimeError("cannot reverse disposition reasons after a reason changed")
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if (
        audit_event.objects.using(alias)
        .filter(
            target_type__in=(
                "INVENTORY_DISPOSITION",
                "INVENTORY_DISPOSITION_REASON",
            )
        )
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse dispositions while audit events refer to them; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse dispositions while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0039_dispositions")]

    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_disposition_rows),
    ]
