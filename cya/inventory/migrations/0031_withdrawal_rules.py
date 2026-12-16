"""Tenant references, the draft-only lifecycle of withdrawals, their lines and picks, posting with
overdraw, append-only withdrawal and custom-destination history, the withdrawal posting command
in the ledger's attribution rule, and the INVENTORY_WITHDRAWAL and INVENTORY_DESTINATION audit
targets (SPEC 10.8 MOV-2 to MOV-6, 10.7 LED-4, LED-5, DSC-1, AUD-1, issue #590; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The ledger trigger's latest definition and the snapshot helpers (#587).
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
# The latest migration that extends the audit target (RECEIPT_TYPE, #668).
_audit = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
# The CHECK on attribution roles (#611); 0027_receipt_type_rules does not redefine it.
ROLES = importlib.import_module("cya.inventory.migrations.0025_property_rules").ROLES

AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    "'PROPERTY_ASSET','RECEIPT_TYPE')",
    "'PROPERTY_ASSET','RECEIPT_TYPE','INVENTORY_WITHDRAWAL','INVENTORY_DESTINATION')",
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM receipt_type t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM receipt_type t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_WITHDRAWAL' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_withdrawal w WHERE w.id=NEW.target_id AND "
    "w.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_DESTINATION' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_destination g WHERE g.id=NEW.target_id AND "
    "g.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_WITHDRAWAL'") != 1
    or AUDIT_TARGET_CHECK.count("'INVENTORY_DESTINATION'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_WITHDRAWAL'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_DESTINATION'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in ("INVENTORY_DISCREPANCY", "INVENTORY_RECEIPT", "PROPERTY_ASSET", "RECEIPT_TYPE")
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("withdrawal audit target rewrite did not apply")

# MOV-6, LED-5: posting a withdrawal writes its WITHDRAWAL transaction from the posting command
# itself, named in the command's response, as receipts do (0023).
LEDGER_TRIGGER = _receipts.LEDGER_TRIGGER.replace(
    "  OR (r.command_type='INVENTORY_RECEIPT_POST' AND NEW.transaction_type='RECEIPT'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
    "  OR (r.command_type='INVENTORY_RECEIPT_POST' AND NEW.transaction_type='RECEIPT'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
    "  OR (r.command_type='INVENTORY_WITHDRAWAL_POST' AND NEW.transaction_type='WITHDRAWAL'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
)
if LEDGER_TRIGGER.count("INVENTORY_WITHDRAWAL_POST") != 1:
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _receipts.LEDGER_TRIGGER]

_text = _receipts._text
_maybe_text = _receipts._maybe_text
_integer = _receipts._integer
_json = _receipts._json


def _maybe_integer(path, value):
    j = _json(path)
    return (
        f"IFNULL(IF({value} IS NULL, json_type({j})='NULL', json_type({j})='INTEGER'"
        f" AND {j} = {value}), FALSE)"
    )


def _boolean(path, value):
    j = _json(path)
    return (
        f"IFNULL(json_type({j})='BOOLEAN' AND (json_unquote({j})='true') = ({value} <> 0), FALSE)"
    )


def _at(var, field):
    return f"CONCAT({var},'.{field}')"


INSTANT = "'%Y-%m-%dT%H:%i:%s.%fZ'"
_HEADER = [
    _text("'$.status'", "h.status"),
    _integer("'$.revision'", "h.revision"),
    _text("'$.destination'", "h.destination"),
    _maybe_text("'$.custom_destination_id'", "h.custom_destination_id"),
    _maybe_text("'$.vehicle_id'", "h.vehicle_id"),
    _text("'$.destination_text'", "h.destination_text"),
    _text("'$.notes'", "h.notes"),
    _maybe_text("'$.posted_transaction_id'", "h.posted_transaction_id"),
    _maybe_text("'$.posted_at'", f"DATE_FORMAT(h.posted_at,{INSTANT})"),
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
    _maybe_integer(_at("p", "overdrawn"), "x.overdrawn"),
    _maybe_text(_at("p", "overdraw_discrepancy_id"), "x.overdraw_discrepancy_id"),
]
_PICK = [
    _integer(_at("q", "pick_number"), "k.pick_number"),
    _text(_at("q", "balance_id"), "k.balance_id"),
    _integer(_at("q", "quantity"), "k.quantity"),
    _maybe_integer(_at("q", "removed"), "k.removed"),
]

WITHDRAWAL_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_withdrawal_evt_bi` BEFORE INSERT ON `inventory_withdrawal_event`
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
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.withdrawal_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_WITHDRAWAL_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_WITHDRAWAL_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_WITHDRAWAL_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_WITHDRAWAL_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_withdrawal_event e
 WHERE e.withdrawal_id=NEW.withdrawal_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal h WHERE h.id=NEW.withdrawal_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event does not match its withdrawal';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.withdrawal_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.withdrawal_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 13, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_withdrawal_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 4, FALSE)
   AND """
    + "\n   AND ".join(_PICK)
    + r""")
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END"""
)

DESTINATION_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_destination_evt_bi` BEFORE INSERT
ON `inventory_destination_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.destination_id'))=NEW.destination_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DESTINATION_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DESTINATION_UPDATE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_destination_event e
 WHERE e.destination_id=NEW.destination_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_destination h WHERE h.id=NEW.destination_id
 AND h.organization_id=NEW.organization_id
 AND IFNULL(json_length(NEW.snapshot) = 4, FALSE)
 AND """
    + "\n AND ".join(
        [
            _text("'$.name'", "h.name"),
            _boolean("'$.active'", "h.active"),
            _integer("'$.sort_order'", "h.sort_order"),
            _integer("'$.revision'", "h.revision"),
        ]
    )
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event does not match';
END IF;
END"""
)


def _in_flight(organization, key, target, event_table, commands, message):
    """SQL refusing a write unless a command of ``commands`` naming ``target`` in its response is
    running now: its receipt is appended before its rows change and its event is written last, so
    a receipt without its event is the current command's (a refused command rolls back both, and
    every committed command has its event). A raw write outside a command finds none."""
    types = ",".join(f"'{command}'" for command in commands)
    return (
        f"IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id={organization}\n"
        f" AND r.command_type IN ({types})\n"
        f" AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.{key}'))={target}\n"
        f" AND NOT EXISTS (SELECT 1 FROM {event_table} e WHERE e.command_id=r.id))\n"
        f"THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


_LINE_WITHDRAWAL = "(SELECT x.withdrawal_id FROM inventory_withdrawal_line x WHERE x.id={line})"

# Lines, picks and their posting results change only while their withdrawal is a draft.
_DRAFT_OF_LINE = (
    "SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x"
    " ON x.withdrawal_id=w.id WHERE x.id={line} AND w.status='DRAFT'"
)


def _append_only(table, name):
    return [
        (
            f"CREATE TRIGGER `{name}_update` BEFORE UPDATE ON `{table}` "
            "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        ),
        (
            f"CREATE TRIGGER `{name}_delete` BEFORE DELETE ON `{table}` "
            "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        ),
    ]


def _event_checks(table, prefix):
    return [
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_uuid` CHECK "
        f"(cast(`id` as char charset binary) {UUID})",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_snapshot` "
        "CHECK (json_type(`snapshot`) = 'OBJECT')",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_roles` CHECK {ROLES}",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
        _tenant_fk(table, "command_id", "command_receipt", f"{prefix}_command_org_fk"),
        _tenant_fk(table, "actor_user_id", "user", f"{prefix}_actor_org_fk"),
    ]


SQL = [
    # MOV-4: the agency's own destinations, never deleted.
    f"ALTER TABLE `inventory_destination` ADD CONSTRAINT `cya_inv_destination_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    r"""CREATE TRIGGER `cya_inv_destination_bi` BEFORE INSERT ON `inventory_destination`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "destination_id",
        "NEW.id",
        "inventory_destination_event",
        ("INVENTORY_DESTINATION_CREATE",),
        "a destination is written by its command",
    )
    + r"""IF NEW.revision <> 1 OR NOT NEW.active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a destination starts active'; END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_destination_bu` BEFORE UPDATE ON `inventory_destination`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "destination_id",
        "NEW.id",
        "inventory_destination_event",
        ("INVENTORY_DESTINATION_UPDATE",),
        "a destination changes only by its command",
    )
    + r"""IF NOT (NEW.organization_id <=> OLD.organization_id) OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination revision mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_destination_bd` BEFORE DELETE ON `inventory_destination` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'destinations are never deleted'"
    ),
    *_event_checks("inventory_destination_event", "cya_inv_destination_evt"),
    _tenant_fk(
        "inventory_destination_event",
        "destination_id",
        "inventory_destination",
        "cya_inv_destination_evt_destination_org_fk",
    ),
    DESTINATION_EVENT_TRIGGER,
    *_append_only("inventory_destination_event", "cya_inv_destination_evt"),
    # Withdrawals.
    f"ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_withdrawal_pick` ADD CONSTRAINT `cya_inv_withdrawal_pick_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    _tenant_fk(
        "inventory_withdrawal",
        "custom_destination_id",
        "inventory_destination",
        "cya_inv_withdrawal_destination_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal", "vehicle_id", "vehicle", "cya_inv_withdrawal_vehicle_org_fk"
    ),
    _tenant_fk(
        "inventory_withdrawal", "created_by_id", "user", "cya_inv_withdrawal_creator_org_fk"
    ),
    _tenant_fk(
        "inventory_withdrawal",
        "posted_transaction_id",
        "ledger_transaction",
        "cya_inv_withdrawal_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "withdrawal_id",
        "inventory_withdrawal",
        "cya_inv_withdrawal_line_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "item_id",
        "catalog_item",
        "cya_inv_withdrawal_line_item_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "variant_id",
        "catalog_variant",
        "cya_inv_withdrawal_line_variant_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "unit_conversion_id",
        "unit_conversion",
        "cya_inv_withdrawal_line_unit_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "location_id",
        "storage_location",
        "cya_inv_withdrawal_line_location_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_line",
        "overdraw_discrepancy_id",
        "inventory_discrepancy",
        "cya_inv_withdrawal_line_disc_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_pick",
        "line_id",
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_pick_line_org_fk",
    ),
    _tenant_fk(
        "inventory_withdrawal_pick",
        "balance_id",
        "stock_balance",
        "cya_inv_withdrawal_pick_balance_org_fk",
    ),
    # LED-5: a withdrawal starts as a draft that holds nothing.
    r"""CREATE TRIGGER `cya_inv_withdrawal_bi` BEFORE INSERT ON `inventory_withdrawal`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal starts as a draft'; END IF;
END""",
    # Only a draft changes: it is edited, posted or discarded, each moving the revision by one,
    # and posting or discarding changes no detail. A posted withdrawal records every line's
    # result; when it names a transaction, that is the posting command's WITHDRAWAL transaction to
    # its destination, with one ledger line per pick that removed something, for exactly that
    # quantity from that group; when it names none, no pick removed anything (MOV-6).
    r"""CREATE TRIGGER `cya_inv_withdrawal_bu` BEFORE UPDATE ON `inventory_withdrawal`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "withdrawal_id",
        "NEW.id",
        "inventory_withdrawal_event",
        (
            "INVENTORY_WITHDRAWAL_UPDATE",
            "INVENTORY_WITHDRAWAL_DISCARD",
            "INVENTORY_WITHDRAWAL_POST",
        ),
        "a withdrawal changes only by its command",
    )
    + r"""IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded withdrawal never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.destination <=> OLD.destination)
 OR NOT (NEW.custom_destination_id <=> OLD.custom_destination_id)
 OR NOT (NEW.vehicle_id <=> OLD.vehicle_id)
 OR NOT (BINARY NEW.destination_text <=> BINARY OLD.destination_text)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NEW.status = 'POSTED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id
  AND x.removed IS NULL)
 OR (NEW.posted_transaction_id IS NULL AND EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
  JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
  AND k.removed > 0))
 OR (NEW.posted_transaction_id IS NOT NULL AND (NOT EXISTS (SELECT 1 FROM ledger_transaction t
   JOIN command_receipt c ON c.id=t.command_id
   WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
   AND t.transaction_type='WITHDRAWAL' AND t.destination=NEW.destination
   AND t.recorded_at=NEW.posted_at AND c.command_type='INVENTORY_WITHDRAWAL_POST'
   AND t.line_count=(SELECT COUNT(*) FROM inventory_withdrawal_pick k
    JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
    AND k.removed > 0))
  OR EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
   JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
   AND k.removed > 0 AND NOT EXISTS (SELECT 1 FROM ledger_line g
    WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
    AND g.base_quantity = -k.removed)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted withdrawal records its posting';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_withdrawal_bd` BEFORE DELETE ON `inventory_withdrawal` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawals are never deleted'"
    ),
    # Lines are written and removed only in a draft; a variant is of its item and a packaging
    # unit of that item or variant (CAT-2, CAT-6). A line is changed only by posting, which
    # records once what its picks removed and the overdraw, with the OVERDRAW discrepancy for it.
    r"""CREATE TRIGGER `cya_inv_withdrawal_line_bi` BEFORE INSERT ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "withdrawal_id",
        "NEW.withdrawal_id",
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_CREATE", "INVENTORY_WITHDRAWAL_UPDATE"),
        "withdrawal lines change only by their command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w WHERE w.id=NEW.withdrawal_id
 AND w.organization_id=NEW.organization_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NEW.overdrawn IS NOT NULL OR NEW.overdraw_discrepancy_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line posts only with its draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal line unit is not of its target';
END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_withdrawal_line_bu` BEFORE UPDATE ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "withdrawal_id",
        "OLD.withdrawal_id",
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_POST",),
        "withdrawal lines change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
IF OLD.removed IS NOT NULL OR NEW.removed IS NULL OR NEW.overdrawn IS NULL
 OR NOT (NEW.withdrawal_id <=> OLD.withdrawal_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.line_number <=> OLD.line_number) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.physical_override <=> OLD.physical_override)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line changes only by posting';
END IF;
IF EXISTS (SELECT 1 FROM inventory_withdrawal_pick k WHERE k.line_id=NEW.id AND k.removed IS NULL)
 OR NEW.removed <> (SELECT COALESCE(SUM(k.removed),0) FROM inventory_withdrawal_pick k
  WHERE k.line_id=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line removes what its picks did';
END IF;
IF NEW.overdraw_discrepancy_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
 WHERE d.id=NEW.overdraw_discrepancy_id AND d.organization_id=NEW.organization_id
 AND d.kind='OVERDRAW' AND d.location_id=NEW.location_id AND d.item_id <=> NEW.item_id
 AND d.variant_id <=> NEW.variant_id AND d.quantity <=> NEW.overdrawn)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an overdraw discrepancy matches its line';
END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_withdrawal_line_bd` BEFORE DELETE ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "withdrawal_id",
        "OLD.withdrawal_id",
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_UPDATE",),
        "withdrawal lines change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
END""",
    # A pick names a stock group of its line's item or variant at its line's location (MOV-2).
    r"""CREATE TRIGGER `cya_inv_withdrawal_pick_bi` BEFORE INSERT ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "withdrawal_id",
        _LINE_WITHDRAWAL.format(line="NEW.line_id"),
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_CREATE", "INVENTORY_WITHDRAWAL_UPDATE"),
        "withdrawal picks change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="NEW.line_id")
    + r""" AND x.removed IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=x.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line'; END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_withdrawal_pick_bu` BEFORE UPDATE ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "withdrawal_id",
        _LINE_WITHDRAWAL.format(line="OLD.line_id"),
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_POST",),
        "withdrawal picks change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.line_id")
    + r""")
 OR OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.line_id <=> OLD.line_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.pick_number <=> OLD.pick_number) OR NOT (NEW.balance_id <=> OLD.balance_id)
 OR NOT (NEW.quantity <=> OLD.quantity)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal pick changes only by posting';
END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_withdrawal_pick_bd` BEFORE DELETE ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "withdrawal_id",
        _LINE_WITHDRAWAL.format(line="OLD.line_id"),
        "inventory_withdrawal_event",
        ("INVENTORY_WITHDRAWAL_UPDATE",),
        "withdrawal picks change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.line_id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only in a draft';
END IF;
END""",
    # AUD-1: the withdrawal history is append-only, from its commands, in sequence from CREATED,
    # recording the withdrawal as each command left it.
    *_event_checks("inventory_withdrawal_event", "cya_inv_withdrawal_evt"),
    _tenant_fk(
        "inventory_withdrawal_event",
        "withdrawal_id",
        "inventory_withdrawal",
        "cya_inv_withdrawal_evt_doc_org_fk",
    ),
    WITHDRAWAL_EVENT_TRIGGER,
    *_append_only("inventory_withdrawal_event", "cya_inv_withdrawal_evt"),
]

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

COMMAND_TYPES = (
    "INVENTORY_WITHDRAWAL_CREATE",
    "INVENTORY_WITHDRAWAL_UPDATE",
    "INVENTORY_WITHDRAWAL_DISCARD",
    "INVENTORY_WITHDRAWAL_POST",
    "INVENTORY_DESTINATION_CREATE",
    "INVENTORY_DESTINATION_UPDATE",
)


def refuse_reverse_with_withdrawal_rows(apps, schema_editor):
    """Refuse to reverse while withdrawals or custom destinations, their history, their commands,
    their audit targets or CUSTOM ledger destinations exist: dropping them would orphan the ids
    that append-only history names."""
    alias = schema_editor.connection.alias
    for name in (
        "InventoryDestination",
        "InventoryDestinationEvent",
        "InventoryWithdrawal",
        "InventoryWithdrawalLine",
        "InventoryWithdrawalPick",
        "InventoryWithdrawalEvent",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse withdrawals while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if (
        audit_event.objects.using(alias)
        .filter(target_type__in=("INVENTORY_WITHDRAWAL", "INVENTORY_DESTINATION"))
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse withdrawals while audit events refer to a withdrawal or destination; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse withdrawals while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )
    transaction = apps.get_model("cya_inventory", "LedgerTransaction")
    if transaction.objects.using(alias).filter(destination="CUSTOM").exists():
        raise RuntimeError(
            "cannot reverse withdrawals while ledger transactions name a custom destination; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0030_withdrawals")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_withdrawal_rows),
    ]
