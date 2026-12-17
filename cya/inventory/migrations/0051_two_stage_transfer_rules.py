"""Two-stage transfers (SPEC 10.8 MOV-8, MOV-9, 10.7 LED-4, LED-5, LOT-4, DSC-1, AUD-1, issue #592;
MariaDB 11.8).

- In-transit locations: a transfer's dispatch creates its own IN_TRANSIT location at the top
  level (the dispatch command's response names it), whose name, place and kind never change and
  which closes (RETIRED) only when its transfer is received or closed short, with nothing left in
  it. No location is placed inside one.
- The ledger: the dispatch, receive and close commands write their own transactions, named in
  their responses (TRANSFER, TRANSFER and the new TRANSIT_SHORTFALL, which removes stock from an
  in-transit location with no other end). A line touches an in-transit location only in the
  dispatch that created it or a receipt or close of its own transfer while it is in transit.
- Transfers: a draft's mode (IMMEDIATE or TWO_STAGE) is fixed once it is posted, discarded or
  dispatched, and only a two-stage draft is dispatched (the table's own check); a draft is
  posted, discarded or dispatched; a dispatched transfer is in transit until
  a receipt takes in the last of it (RECEIVED) or it is closed short (CLOSED). Each transition is
  its own command's, the dispatch records its TRANSFER transaction move every pick into the
  in-transit location, receipts and shortfalls never exceed what was dispatched, and a received or
  closed transfer has nothing left in transit and never changes again.
- Receipts, their lines and shortfalls are append-only, written by their commands, and match the
  ledger lines and the TRANSFER_SHORT discrepancy they record.
- The transfer history records the new header fields and, per pick, what was received and written
  off (14 header keys, 5 per pick); a return line may name a shortfall (14 keys per line).

The rewritten triggers' earlier text comes from 0038_transfer_rules (transfer update and history),
0036_return_rules (return lines and history) and 0045_property_quantity_rules (the ledger), and
reversing restores it. The INVENTORY_TRANSFER audit target exists since 0038.
"""

import importlib

from django.db import migrations

_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_returns = importlib.import_module("cya.inventory.migrations.0036_return_rules")
_transfers = importlib.import_module("cya.inventory.migrations.0038_transfer_rules")
# The latest definition of the ledger trigger (property quantities, #613).
_latest = importlib.import_module("cya.inventory.migrations.0045_property_quantity_rules")
_rewrite = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")._rewrite
_reverse = _withdrawals._reverse
_tenant_fk = _withdrawals._tenant_fk
UUID = _withdrawals.UUID
INSTANT = _withdrawals.INSTANT
_text = _withdrawals._text
_maybe_text = _withdrawals._maybe_text
_integer = _withdrawals._integer
_at = _withdrawals._at
_append_only = _withdrawals._append_only

DISPATCH = "INVENTORY_TRANSFER_DISPATCH"
RECEIVE = "INVENTORY_TRANSFER_RECEIVE"
CLOSE = "INVENTORY_TRANSFER_CLOSE"
COMMAND_TYPES = (DISPATCH, RECEIVE, CLOSE)


def _old_trigger(statements, name):
    (found,) = [sql for sql in statements if sql.startswith(f"CREATE TRIGGER `{name}`")]
    return found


# The running command of one of ``commands`` whose response names ``transfer`` (a receipt without
# its transfer event yet: run_command appends the receipt first and the command writes its event
# last).
def _running(organization, transfer, commands, alias="r"):
    types = ",".join(f"'{command}'" for command in commands)
    return (
        f"SELECT 1 FROM command_receipt {alias} WHERE {alias}.organization_id={organization}\n"
        f" AND {alias}.command_type IN ({types})\n"
        f" AND JSON_UNQUOTE(JSON_EXTRACT({alias}.response_body,'$.transfer_id'))={transfer}\n"
        f" AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id={alias}.id)"
    )


# The ledger ---------------------------------------------------------------------------------

_LAST_ATTRIBUTION = (
    "  OR (r.command_type='PROPERTY_ASSIGNMENT_RETURN' AND NEW.transaction_type='PROPERTY_RETURN'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))"
)
_SHAPES = (
    "   OR (NEW.transaction_type IN ('WITHDRAWAL','DISPOSITION','PROPERTY_ASSIGN')"
    " AND l.base_quantity < 0\n"
    "    AND l.counterpart_location_id IS NULL)\n"
)
# The trigger's last check (0045, issue #613); the in-transit check follows it.
_END = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'a property assignment takes an active item and variant';\nEND IF;\nEND"
)
LEDGER_TRIGGER = _rewrite(
    _latest.LEDGER_TRIGGER,
    [
        (
            _LAST_ATTRIBUTION,
            _LAST_ATTRIBUTION[:-2]
            + "\n"
            + f"  OR (r.command_type='{DISPATCH}' AND NEW.transaction_type='TRANSFER'\n"
            "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
            f"  OR (r.command_type='{RECEIVE}' AND NEW.transaction_type='TRANSFER'\n"
            "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
            f"  OR (r.command_type='{CLOSE}' AND NEW.transaction_type='TRANSIT_SHORTFALL'\n"
            "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
        ),
        # MOV-8: a shortfall removes stock from an in-transit location, with no other end.
        (
            _SHAPES,
            _SHAPES + "   OR (NEW.transaction_type = 'TRANSIT_SHORTFALL' AND l.base_quantity < 0\n"
            "    AND l.counterpart_location_id IS NULL AND EXISTS (SELECT 1 FROM storage_location s\n"
            "     WHERE s.id=l.location_id AND s.kind='IN_TRANSIT'))\n",
        ),
        # LOT-4, MOV-8: stock moves into, within or out of an in-transit location only by the
        # dispatch that created it (which names it, before it holds anything) or a receipt or
        # close of its own transfer while that transfer is in transit.
        (
            _END,
            _END[: -len("END")]
            + r"""IF EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
  WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT')
 AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND (
  (r.command_type='"""
            + DISPATCH
            + r"""' AND NEW.transaction_type='TRANSFER'
   AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
    WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT'
    AND NOT (l.location_id <=> JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))))
   AND NOT EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id <> NEW.id
    AND l.location_id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id')))
   AND NOT EXISTS (SELECT 1 FROM inventory_transfer t
    WHERE t.transit_location_id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))))
  OR (r.command_type IN ('"""
            + RECEIVE
            + "','"
            + CLOSE
            + r"""')
   AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
    WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT'
    AND NOT EXISTS (SELECT 1 FROM inventory_transfer t
     WHERE t.id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))
     AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
     AND t.transit_location_id=l.location_id)))))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'stock moves in transit only by its two-stage transfer';
END IF;
END""",
        ),
    ],
)
if any(
    LEDGER_TRIGGER.count(f"  OR (r.command_type='{command}' AND NEW.transaction_type=") != 1
    for command in (
        DISPATCH,
        RECEIVE,
        CLOSE,
        "INVENTORY_DISPOSITION_POST",
        "INVENTORY_TRANSFER_POST",
        "INVENTORY_RETURN_POST",
        "INVENTORY_WITHDRAWAL_POST",
        "INVENTORY_RECEIPT_POST",
        "PROPERTY_ASSIGNMENT_ASSIGN",
        "PROPERTY_ASSIGNMENT_RETURN",
    )
):
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _latest.LEDGER_TRIGGER]


# Transfers ----------------------------------------------------------------------------------

# The picks of a transfer, joined to their lines.
_PICKS_OF = _transfers._PICKS_OF
_RECEIVED = (
    "(SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y"
    " WHERE y.pick_id={pick})"
)
_SHORT = (
    "(SELECT COALESCE(SUM(f.quantity),0) FROM inventory_transfer_shortfall f"
    " WHERE f.pick_id={pick})"
)
# Something of the transfer is still in transit: a pick not yet received or written off whole.
_REMAINS = (
    "EXISTS (SELECT 1 FROM "
    + _PICKS_OF.format(transfer="NEW.id")
    + " AND k.quantity > "
    + _RECEIVED.format(pick="k.id")
    + " + "
    + _SHORT.format(pick="k.id")
    + ")"
)
_LINES_MATCH_PICKS = (
    " NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id)\n"
    " OR EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id\n"
    "  AND x.base_quantity <> (SELECT COALESCE(SUM(k.quantity),0) FROM inventory_transfer_pick k\n"
    "   WHERE k.line_id=x.id))\n"
)
_TRANSITIONS = (
    ("INVENTORY_TRANSFER_UPDATE", "OLD.status='DRAFT' AND NEW.status='DRAFT'"),
    ("INVENTORY_TRANSFER_DISCARD", "OLD.status='DRAFT' AND NEW.status='DISCARDED'"),
    ("INVENTORY_TRANSFER_POST", "OLD.status='DRAFT' AND NEW.status='POSTED'"),
    (DISPATCH, "OLD.status='DRAFT' AND NEW.status='IN_TRANSIT'"),
    (RECEIVE, "OLD.status='IN_TRANSIT' AND NEW.status IN ('IN_TRANSIT','RECEIVED')"),
    (CLOSE, "OLD.status='IN_TRANSIT' AND NEW.status='CLOSED'"),
)

TRANSFER_UPDATE_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_transfer_bu` BEFORE UPDATE ON `inventory_transfer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id) AND (
"""
    + "\n OR ".join(
        f" (r.command_type='{command}' AND {condition})" for command, condition in _TRANSITIONS
    )
    + r"""))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer changes only by its command';
END IF;
IF OLD.status NOT IN ('DRAFT','IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded transfer never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.source_location_id <=> OLD.source_location_id)
 OR NOT (NEW.destination_location_id <=> OLD.destination_location_id)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes) OR NOT (NEW.mode <=> OLD.mode))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NOT (NEW.source_location_id <=> OLD.source_location_id) AND EXISTS (SELECT 1 FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'picks are removed before the source changes';
END IF;
IF OLD.status = 'IN_TRANSIT' AND (
 NOT (NEW.transit_location_id <=> OLD.transit_location_id)
 OR NOT (NEW.dispatch_transaction_id <=> OLD.dispatch_transaction_id)
 OR NOT (NEW.dispatched_at <=> OLD.dispatched_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a dispatch never changes'; END IF;
IF EXISTS (SELECT 1 FROM storage_location s WHERE s.transfer_id=NEW.id
 AND NOT (s.id <=> NEW.transit_location_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer takes the in-transit location made for it';
END IF;
IF NEW.status = 'POSTED' AND (
"""
    + _LINES_MATCH_PICKS
    + r""" OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='TRANSFER' AND t.recorded_at=NEW.posted_at
  AND c.command_type='INVENTORY_TRANSFER_POST'
  AND t.line_count=2*(SELECT COUNT(*) FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r"""))
 OR EXISTS (SELECT 1 FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r"""
  AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
   AND g.location_id=NEW.source_location_id
   AND g.counterpart_location_id=NEW.destination_location_id
   AND g.base_quantity = -k.quantity)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted transfer records its posting';
END IF;
IF OLD.status = 'DRAFT' AND NEW.status = 'IN_TRANSIT' AND (
"""
    + _LINES_MATCH_PICKS
    + r""" OR NOT EXISTS (SELECT 1 FROM storage_location s WHERE s.id=NEW.transit_location_id
  AND s.organization_id=NEW.organization_id AND s.kind='IN_TRANSIT' AND s.state='ACTIVE'
  AND s.parent_id IS NULL AND s.transfer_id=NEW.id)
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.dispatch_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='TRANSFER' AND t.recorded_at=NEW.dispatched_at
  AND c.command_type='"""
    + DISPATCH
    + r"""'
  AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.transfer_id'))=NEW.id
  AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.transit_location_id'))=NEW.transit_location_id
  AND t.line_count=2*(SELECT COUNT(*) FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r"""))
 OR EXISTS (SELECT 1 FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r"""
  AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.dispatch_transaction_id AND g.balance_id=k.balance_id
   AND g.location_id=NEW.source_location_id
   AND g.counterpart_location_id=NEW.transit_location_id
   AND g.base_quantity = -k.quantity)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a dispatched transfer records its dispatch';
END IF;
IF OLD.status = 'IN_TRANSIT' AND NEW.status IN ('IN_TRANSIT','RECEIVED') AND (
 (SELECT COUNT(*) FROM inventory_transfer_receipt c
  JOIN ledger_transaction t ON t.id=c.ledger_transaction_id
  WHERE c.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=t.command_id)
  AND t.line_count=2*(SELECT COUNT(*) FROM inventory_transfer_receipt_line y
   WHERE y.receipt_id=c.id)) <> 1
 OR EXISTS (SELECT 1 FROM inventory_transfer_shortfall f WHERE f.transfer_id=NEW.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt records what arrived';
END IF;
IF NEW.status = 'CLOSED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_transfer_shortfall f WHERE f.transfer_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_transfer_shortfall f
  JOIN ledger_line g ON g.id=f.ledger_line_id
  JOIN ledger_transaction t ON t.id=g.ledger_transaction_id
  WHERE f.transfer_id=NEW.id AND (t.recorded_at <> NEW.closed_at
   OR t.line_count <> (SELECT COUNT(*) FROM inventory_transfer_shortfall z
    WHERE z.transfer_id=NEW.id)))
 OR EXISTS (SELECT 1 FROM inventory_transfer_receipt c
  JOIN ledger_transaction t ON t.id=c.ledger_transaction_id
  WHERE c.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=t.command_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed transfer records its shortfall';
END IF;
IF NEW.status IN ('RECEIVED','CLOSED') AND ("""
    + _REMAINS
    + r"""
 OR NOT EXISTS (SELECT 1 FROM storage_location s WHERE s.id=NEW.transit_location_id
  AND s.state='RETIRED')
 OR NOT EXISTS ("""
    + _running("NEW.organization_id", "NEW.id", (RECEIVE, CLOSE))
    + r"""
  AND r.recorded_at=NEW.closed_at))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer is received or closed with nothing left in transit';
END IF;
IF OLD.status = 'IN_TRANSIT' AND NEW.status = 'IN_TRANSIT' AND NOT """
    + _REMAINS
    + r"""
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer with nothing left in transit is received';
END IF;
END"""
)
OLD_TRANSFER_UPDATE_TRIGGER = _old_trigger(_transfers.SQL, "cya_inv_transfer_bu")

# AUD-1: the history records the transfer as each command left it (cya.inventory.transfers.snapshot):
# fourteen header keys, nine per line and five per pick.
_HEADER = [
    *_transfers._HEADER,
    _text("'$.mode'", "h.mode"),
    _maybe_text("'$.transit_location_id'", "h.transit_location_id"),
    _maybe_text("'$.dispatch_transaction_id'", "h.dispatch_transaction_id"),
    _maybe_text("'$.dispatched_at'", f"DATE_FORMAT(h.dispatched_at,{INSTANT})"),
    _maybe_text("'$.closed_at'", f"DATE_FORMAT(h.closed_at,{INSTANT})"),
    _text("'$.close_reason'", "h.close_reason"),
]
_PICK = [
    *_transfers._PICK,
    _integer(_at("q", "received"), _RECEIVED.format(pick="k.id")),
    _integer(_at("q", "short"), _SHORT.format(pick="k.id")),
]
_OLD_EVENT = _transfers.TRANSFER_EVENT_TRIGGER
_OLD_HEADER = "\n AND ".join(_transfers._HEADER)
_OLD_PICK = "\n   AND ".join(_transfers._PICK)
TRANSFER_EVENT_TRIGGER = _rewrite(
    _OLD_EVENT,
    [
        (
            "  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_TRANSFER_POST')))",
            "  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_TRANSFER_POST') OR\n"
            f"  (NEW.event_type='DISPATCHED' AND r.command_type='{DISPATCH}') OR\n"
            f"  (NEW.event_type='RECEIVED' AND r.command_type='{RECEIVE}') OR\n"
            f"  (NEW.event_type='CLOSED' AND r.command_type='{CLOSE}')))",
        ),
        (
            " AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'\n"
            "  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)\n"
            " AND IFNULL(json_length(NEW.snapshot) = 8, FALSE)",
            " AND (h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'\n"
            "  WHEN 'POSTED' THEN 'POSTED' WHEN 'DISPATCHED' THEN 'IN_TRANSIT'\n"
            "  WHEN 'CLOSED' THEN 'CLOSED' WHEN 'RECEIVED' THEN 'RECEIVED' ELSE 'DRAFT' END)\n"
            "  OR (NEW.event_type = 'RECEIVED' AND h.status = 'IN_TRANSIT'))\n"
            " AND IFNULL(json_length(NEW.snapshot) = 14, FALSE)",
        ),
        (_OLD_HEADER, "\n AND ".join(_HEADER)),
        (
            "IFNULL(json_length(NEW.snapshot,q) = 3, FALSE)",
            "IFNULL(json_length(NEW.snapshot,q) = 5, FALSE)",
        ),
        (_OLD_PICK, "\n   AND ".join(_PICK)),
    ],
)

# A receipt or shortfall's transfer, the running command of one of ``commands`` whose response
# names it.
_RECEIPT_TRANSFER = "(SELECT c.transfer_id FROM inventory_transfer_receipt c WHERE c.id={receipt})"


def _in_flight(organization, transfer, commands, message):
    return (
        f"IF NOT EXISTS ({_running(organization, transfer, commands)})\n"
        f"THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


# Storage locations ----------------------------------------------------------------------------

STORAGE_SQL = [
    # LOT-4, MOV-8: an in-transit location is created only by its transfer's running dispatch,
    # which names it and its transfer: a two-stage draft of the same agency with no in-transit
    # location yet, which the location names too (storage_location.transfer_id; the transfer
    # trigger then refuses any write that leaves the transfer without it). It is active and at
    # the top level; no location is created inside one.
    r"""CREATE TRIGGER `cya_storage_location_transit_bi` BEFORE INSERT ON `storage_location`
FOR EACH ROW BEGIN
IF NEW.kind = 'IN_TRANSIT' AND (NEW.parent_id IS NOT NULL OR NEW.state <> 'ACTIVE'
 OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
  AND r.command_type='"""
    + DISPATCH
    + r"""'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id)
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id
  AND EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.organization_id=NEW.organization_id
   AND t.id=NEW.transfer_id
   AND t.mode='TWO_STAGE' AND t.status='DRAFT' AND t.transit_location_id IS NULL)))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'an in-transit location is made by its transfer dispatch';
END IF;
IF NEW.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM storage_location l
 WHERE l.id=NEW.parent_id AND l.kind='IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location is placed in an in-transit location';
END IF;
END""",
    # An in-transit location keeps its name, place and kind, and is closed once, empty, when its
    # transfer is received or closed short; no location becomes or moves into one.
    r"""CREATE TRIGGER `cya_storage_location_transit_bu` BEFORE UPDATE ON `storage_location`
FOR EACH ROW BEGIN
IF (OLD.kind = 'IN_TRANSIT' OR NEW.kind = 'IN_TRANSIT') AND (NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.parent_id <=> OLD.parent_id) OR NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.transfer_id <=> OLD.transfer_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an in-transit location is fixed'; END IF;
IF OLD.kind = 'IN_TRANSIT' AND NOT (NEW.state <=> OLD.state) AND (
 OLD.state <> 'ACTIVE'
 OR EXISTS (SELECT 1 FROM stock_balance b WHERE b.location_id=OLD.id AND b.quantity <> 0)
 OR NOT EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.transit_location_id=OLD.id
  AND t.status='IN_TRANSIT' AND EXISTS ("""
    + _running("t.organization_id", "t.id", (RECEIVE, CLOSE))
    + r""")))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'an in-transit location closes empty with its transfer';
END IF;
IF NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> OLD.parent_id)
 AND EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.parent_id AND l.kind='IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location is placed in an in-transit location';
END IF;
END""",
]


# Receipts and shortfalls ----------------------------------------------------------------------

RECEIPT_SQL = [
    f"ALTER TABLE `inventory_transfer_receipt` ADD CONSTRAINT `cya_inv_transfer_rcpt_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_transfer_receipt_line` ADD CONSTRAINT "
    f"`cya_inv_transfer_rcpt_line_uuid` CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_transfer_shortfall` ADD CONSTRAINT `cya_inv_transfer_short_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    _tenant_fk(
        "inventory_transfer",
        "transit_location_id",
        "storage_location",
        "cya_inv_transfer_transit_org_fk",
    ),
    _tenant_fk(
        "storage_location",
        "transfer_id",
        "inventory_transfer",
        "cya_storage_loc_transfer_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer",
        "dispatch_transaction_id",
        "ledger_transaction",
        "cya_inv_transfer_dispatch_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_receipt",
        "transfer_id",
        "inventory_transfer",
        "cya_inv_transfer_rcpt_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_receipt",
        "ledger_transaction_id",
        "ledger_transaction",
        "cya_inv_transfer_rcpt_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_receipt_line",
        "receipt_id",
        "inventory_transfer_receipt",
        "cya_inv_transfer_rcpt_line_rcpt_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_receipt_line",
        "pick_id",
        "inventory_transfer_pick",
        "cya_inv_transfer_rcpt_line_pick_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_shortfall",
        "transfer_id",
        "inventory_transfer",
        "cya_inv_transfer_short_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_shortfall",
        "pick_id",
        "inventory_transfer_pick",
        "cya_inv_transfer_short_pick_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_shortfall",
        "ledger_line_id",
        "ledger_line",
        "cya_inv_transfer_short_line_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_shortfall",
        "discrepancy_id",
        "inventory_discrepancy",
        "cya_inv_transfer_short_disc_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "transfer_shortfall_id",
        "inventory_transfer_shortfall",
        "cya_inv_return_line_short_org_fk",
    ),
    # MOV-8: a receipt is written by its transfer's running receive command, while the transfer
    # is in transit, numbered from 1, and records that command's TRANSFER transaction.
    r"""CREATE TRIGGER `cya_inv_transfer_rcpt_bi` BEFORE INSERT ON `inventory_transfer_receipt`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "NEW.transfer_id",
        (RECEIVE,),
        "a transfer receipt is written by its command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_transfer t
 JOIN ledger_transaction g ON g.id=NEW.ledger_transaction_id
 JOIN command_receipt r ON r.id=g.command_id
 WHERE t.id=NEW.transfer_id AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
 AND g.organization_id=NEW.organization_id AND g.transaction_type='TRANSFER'
 AND r.command_type='"""
    + RECEIVE
    + r"""'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=t.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer receipt records its TRANSFER transaction';
END IF;
IF NEW.receipt_number <> (SELECT COALESCE(MAX(c.receipt_number),0)+1
 FROM inventory_transfer_receipt c WHERE c.transfer_id=NEW.transfer_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer receipt number mismatch'; END IF;
END""",
    *_append_only("inventory_transfer_receipt", "cya_inv_transfer_rcpt"),
    # A received line is a pick of its transfer, at most what of it is still in transit, and its
    # receipt's transaction moved exactly that from the in-transit location to the destination.
    r"""CREATE TRIGGER `cya_inv_transfer_rcpt_line_bi` BEFORE INSERT
ON `inventory_transfer_receipt_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        _RECEIPT_TRANSFER.format(receipt="NEW.receipt_id"),
        (RECEIVE,),
        "transfer receipt lines are written by their command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_transfer_receipt c
 JOIN inventory_transfer t ON t.id=c.transfer_id
 JOIN inventory_transfer_pick k ON k.id=NEW.pick_id
 JOIN inventory_transfer_line x ON x.id=k.line_id
 JOIN stock_balance b ON b.id=k.balance_id
 WHERE c.id=NEW.receipt_id AND c.organization_id=NEW.organization_id AND x.transfer_id=t.id
 AND NEW.quantity + """
    + _RECEIVED.format(pick="k.id")
    + r""" <= k.quantity
 AND EXISTS (SELECT 1 FROM ledger_line g WHERE g.ledger_transaction_id=c.ledger_transaction_id
  AND g.location_id=t.transit_location_id
  AND g.counterpart_location_id=t.destination_location_id
  AND g.base_quantity=-NEW.quantity AND g.item_id=b.item_id AND g.variant_id <=> b.variant_id
  AND BINARY g.lot = BINARY b.lot AND g.expiry <=> b.expiry))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a received line is what arrived of its pick, at most what is in transit';
END IF;
END""",
    *_append_only("inventory_transfer_receipt_line", "cya_inv_transfer_rcpt_line"),
    # DSC-1, MOV-8: a shortfall is written by its transfer's running close command and is all of
    # its pick still in transit, removed from the in-transit location by that command's
    # TRANSIT_SHORTFALL line, with the TRANSFER_SHORT discrepancy it opened at the destination.
    r"""CREATE TRIGGER `cya_inv_transfer_short_bi` BEFORE INSERT ON `inventory_transfer_shortfall`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "NEW.transfer_id",
        (CLOSE,),
        "a transfer shortfall is written by its command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_transfer t
 JOIN inventory_transfer_pick k ON k.id=NEW.pick_id
 JOIN inventory_transfer_line x ON x.id=k.line_id
 JOIN stock_balance b ON b.id=k.balance_id
 JOIN ledger_line g ON g.id=NEW.ledger_line_id
 JOIN ledger_transaction gt ON gt.id=g.ledger_transaction_id
 JOIN command_receipt r ON r.id=gt.command_id
 JOIN inventory_discrepancy d ON d.id=NEW.discrepancy_id
 WHERE t.id=NEW.transfer_id AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
 AND x.transfer_id=t.id
 AND NEW.quantity = k.quantity - """
    + _RECEIVED.format(pick="k.id")
    + r"""
 AND gt.transaction_type='TRANSIT_SHORTFALL' AND r.command_type='"""
    + CLOSE
    + r"""'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=t.id
 AND g.location_id=t.transit_location_id AND g.base_quantity=-NEW.quantity
 AND g.item_id=b.item_id AND g.variant_id <=> b.variant_id
 AND BINARY g.lot = BINARY b.lot AND g.expiry <=> b.expiry
 AND d.organization_id=NEW.organization_id AND d.kind='TRANSFER_SHORT'
 AND d.source_transaction_id=gt.id AND d.quantity=NEW.quantity
 AND d.location_id=t.destination_location_id AND d.item_id=b.item_id
 AND d.variant_id <=> b.variant_id AND BINARY d.lot = BINARY b.lot AND d.expiry <=> b.expiry)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a shortfall is what of its pick never arrived';
END IF;
END""",
    *_append_only("inventory_transfer_shortfall", "cya_inv_transfer_short"),
]


# Returns ------------------------------------------------------------------------------------

OLD_RETURN_LINE_TRIGGER = _old_trigger(_returns.SQL, "cya_inv_return_line_bi")
_RETURN_LINE_END = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'a return of an overdraw is at most what was overdrawn';\nEND IF;\nEND"
)
# MOV-8, MOV-9: a line of an unlinked return may return stock a closed transfer wrote off as
# never arriving: the same item or variant, lot and expiry, and all returns of that shortfall add
# up to at most it. The shortfall row is locked first, so two returns of it are checked in turn.
RETURN_LINE_TRIGGER = _rewrite(
    OLD_RETURN_LINE_TRIGGER,
    [
        (
            _RETURN_LINE_END,
            _RETURN_LINE_END[: -len("END")]
            + r"""IF NEW.transfer_shortfall_id IS NOT NULL THEN
 SELECT f.id INTO @cya_return_shortfall FROM inventory_transfer_shortfall f
  WHERE f.id=NEW.transfer_shortfall_id FOR UPDATE;
END IF;
IF NEW.transfer_shortfall_id IS NOT NULL AND (
 (SELECT h.withdrawal_id FROM inventory_return h WHERE h.id=NEW.inventory_return_id) IS NOT NULL
 OR NOT EXISTS (SELECT 1 FROM inventory_transfer_shortfall f
  JOIN ledger_line g ON g.id=f.ledger_line_id
  WHERE f.id=NEW.transfer_shortfall_id AND f.organization_id=NEW.organization_id
  AND g.item_id=NEW.item_id AND g.variant_id <=> NEW.variant_id
  AND BINARY g.lot = BINARY NEW.lot AND g.expiry <=> NEW.expiry
  AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
   WHERE y.transfer_shortfall_id=f.id) <= f.quantity))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a return of a shortfall is its stock, at most what never arrived';
END IF;
END""",
        )
    ],
)
_OLD_RETURN_LEDGER_KEY = _text(_at("p", "ledger_line_id"), "x.ledger_line_id")
RETURN_EVENT_TRIGGER = _rewrite(
    _returns.RETURN_EVENT_TRIGGER,
    [
        (
            "IFNULL(json_length(NEW.snapshot,p) = 13, FALSE)",
            "IFNULL(json_length(NEW.snapshot,p) = 14, FALSE)",
        ),
        (
            _OLD_RETURN_LEDGER_KEY,
            _OLD_RETURN_LEDGER_KEY
            + "\n  AND "
            + _maybe_text(_at("p", "transfer_shortfall_id"), "x.transfer_shortfall_id"),
        ),
    ],
)

REWRITES = [
    ("cya_inv_transfer_bu", TRANSFER_UPDATE_TRIGGER, OLD_TRANSFER_UPDATE_TRIGGER),
    ("cya_inv_transfer_evt_bi", TRANSFER_EVENT_TRIGGER, _OLD_EVENT),
    ("cya_inv_return_line_bi", RETURN_LINE_TRIGGER, OLD_RETURN_LINE_TRIGGER),
    ("cya_inv_return_evt_bi", RETURN_EVENT_TRIGGER, _returns.RETURN_EVENT_TRIGGER),
]


def refuse_reverse_with_two_stage_rows(apps, schema_editor):
    """Refuse to reverse while two-stage transfers, their receipts or shortfalls, in-transit
    locations, shortfall ledger transactions or the commands that wrote them exist: the earlier
    rules do not know them, and dropping them would orphan the ids that append-only history
    names."""
    alias = schema_editor.connection.alias
    for name in (
        "InventoryTransferReceipt",
        "InventoryTransferReceiptLine",
        "InventoryTransferShortfall",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse two-stage transfers while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    checks = (
        # A two-stage draft too: reversing 0050 would drop its mode and leave a one-step draft.
        ("InventoryTransfer", {"mode": "TWO_STAGE"}),
        ("StorageLocation", {"kind": "IN_TRANSIT"}),
        ("LedgerTransaction", {"transaction_type": "TRANSIT_SHORTFALL"}),
    )
    for name, lookup in checks:
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).filter(**lookup).exists():
            raise RuntimeError(
                f"cannot reverse two-stage transfers while {model._meta.db_table} holds their "
                "rows; restore a backup or rebuild the database instead"
            )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse two-stage transfers while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    # Renumbering note (#592): 0050 and 0051 follow 0049_withdrawal_deficiency_link_rules (they
    # were 0042 and 0043, after 0041_document_creator_rules, before #613 and #610 merged).
    dependencies = [("cya_inventory", "0050_two_stage_transfers")]
    operations = [
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        *(
            migrations.RunSQL(
                sql=[f"DROP TRIGGER `{name}`", new], reverse_sql=[f"DROP TRIGGER `{name}`", old]
            )
            for name, new, old in REWRITES
        ),
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in STORAGE_SQL + RECEIPT_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_two_stage_rows),
    ]
