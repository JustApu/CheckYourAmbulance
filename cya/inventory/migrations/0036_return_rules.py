"""Tenant references, one-shot posting and append-only rows of returns, their lines and history,
the links to the withdrawal and pick a returned line came from and the caps on them, the return
posting command in the ledger's attribution rule, and the INVENTORY_RETURN audit target (SPEC 10.8
MOV-9, 10.7 LED-1, LED-2, CST-2, LOT-1, AUD-1, issue #593; MariaDB 11.8).

Renumbering note (#593): this migration and 0035_returns now follow 0034_count_rules (#598). The
audit rewrite below starts from 0034_count_rules, the latest audit-target writer (it added
INVENTORY_COUNT over 0031_withdrawal_rules), and the kept-target assert includes INVENTORY_COUNT.
The ledger trigger still starts from 0031_withdrawal_rules: neither 0032 nor 0034 redefines
``cya_ledger_txn_bi``.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The ledger trigger's latest definition and the shared helpers (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The latest migration that extends the audit target (INVENTORY_COUNT, #598).
_audit = importlib.import_module("cya.inventory.migrations.0034_count_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

KEPT_TARGETS = (
    "INVENTORY_DISCREPANCY",
    "INVENTORY_RECEIPT",
    "PROPERTY_ASSET",
    "RECEIPT_TYPE",
    "INVENTORY_WITHDRAWAL",
    "INVENTORY_DESTINATION",
    "INVENTORY_COUNT",
)

AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    "'INVENTORY_WITHDRAWAL','INVENTORY_DESTINATION','INVENTORY_COUNT')",
    "'INVENTORY_WITHDRAWAL','INVENTORY_DESTINATION','INVENTORY_COUNT','INVENTORY_RETURN')",
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_count c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_count c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_RETURN' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_return n WHERE n.id=NEW.target_id AND "
    "n.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_RETURN'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_RETURN'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("return audit target rewrite did not apply")

# MOV-9: posting a return writes its RETURN transaction from the posting command itself, named in
# the command's response, as receipts (0023) and withdrawals (0031) do.
LEDGER_TRIGGER = _withdrawals.LEDGER_TRIGGER.replace(
    "  OR (r.command_type='INVENTORY_WITHDRAWAL_POST' AND NEW.transaction_type='WITHDRAWAL'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
    "  OR (r.command_type='INVENTORY_WITHDRAWAL_POST' AND NEW.transaction_type='WITHDRAWAL'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
    "  OR (r.command_type='INVENTORY_RETURN_POST' AND NEW.transaction_type='RETURN'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
)
if (
    LEDGER_TRIGGER.count("INVENTORY_RETURN_POST") != 1
    or LEDGER_TRIGGER.count("INVENTORY_WITHDRAWAL_POST") != 1
    or LEDGER_TRIGGER.count("INVENTORY_RECEIPT_POST") != 1
):
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _withdrawals.LEDGER_TRIGGER]

_text = _withdrawals._text
_maybe_text = _withdrawals._maybe_text
_integer = _withdrawals._integer
_at = _withdrawals._at
_in_flight = _withdrawals._in_flight
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks
INSTANT = _withdrawals.INSTANT
COMMAND = "INVENTORY_RETURN_POST"

# AUD-1: the event's snapshot is the return as its command wrote it (cya.inventory.returns.snapshot):
# ten header keys and, ordered by line number, thirteen keys per line.
_HEADER = [
    _text("'$.source'", "h.source"),
    _maybe_text("'$.custom_destination_id'", "h.custom_destination_id"),
    _maybe_text("'$.vehicle_id'", "h.vehicle_id"),
    _text("'$.source_text'", "h.source_text"),
    _text("'$.notes'", "h.notes"),
    _maybe_text("'$.withdrawal_id'", "h.withdrawal_id"),
    _text("'$.posted_transaction_id'", "h.posted_transaction_id"),
    _text("'$.posted_by_id'", "h.posted_by_id"),
    _text("'$.posted_at'", f"DATE_FORMAT(h.posted_at,{INSTANT})"),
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
    _text(_at("p", "lot"), "x.lot"),
    _maybe_text(_at("p", "expiry"), "DATE_FORMAT(x.expiry,'%Y-%m-%d')"),
    _maybe_text(_at("p", "withdrawal_line_id"), "x.withdrawal_line_id"),
    _maybe_text(_at("p", "withdrawal_pick_id"), "x.withdrawal_pick_id"),
    _text(_at("p", "ledger_line_id"), "x.ledger_line_id"),
]

RETURN_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_return_evt_bi` BEFORE INSERT ON `inventory_return_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE p VARCHAR(32);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.return_id'))=NEW.inventory_return_id
 AND NEW.event_type='POSTED' AND r.command_type='INVENTORY_RETURN_POST')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event attribution mismatch';
END IF;
IF NEW.sequence <> 1 OR EXISTS (SELECT 1 FROM inventory_return_event e
 WHERE e.inventory_return_id=NEW.inventory_return_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_return h WHERE h.id=NEW.inventory_return_id
 AND h.organization_id=NEW.organization_id AND h.posted_at=NEW.recorded_at
 AND h.posted_by_id=NEW.actor_user_id
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event does not match its return';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_return_line x
 WHERE x.inventory_return_id=NEW.inventory_return_id);
IF n = 0 OR n <> (SELECT t.line_count FROM inventory_return h
  JOIN ledger_transaction t ON t.id=h.posted_transaction_id WHERE h.id=NEW.inventory_return_id)
 OR NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_return_line x
  WHERE x.inventory_return_id=NEW.inventory_return_id AND x.line_number = i + 1
  AND IFNULL(json_length(NEW.snapshot,p) = 13, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event lines do not match';
 END IF;
 SET i = i + 1;
END WHILE;
END"""
)

SQL = [
    f"ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    _tenant_fk(
        "inventory_return",
        "custom_destination_id",
        "inventory_destination",
        "cya_inv_return_destination_org_fk",
    ),
    _tenant_fk("inventory_return", "vehicle_id", "vehicle", "cya_inv_return_vehicle_org_fk"),
    _tenant_fk(
        "inventory_return", "withdrawal_id", "inventory_withdrawal", "cya_inv_return_wd_org_fk"
    ),
    _tenant_fk(
        "inventory_return",
        "posted_transaction_id",
        "ledger_transaction",
        "cya_inv_return_txn_org_fk",
    ),
    _tenant_fk("inventory_return", "posted_by_id", "user", "cya_inv_return_poster_org_fk"),
    _tenant_fk(
        "inventory_return_line",
        "inventory_return_id",
        "inventory_return",
        "cya_inv_return_line_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line", "item_id", "catalog_item", "cya_inv_return_line_item_org_fk"
    ),
    _tenant_fk(
        "inventory_return_line",
        "variant_id",
        "catalog_variant",
        "cya_inv_return_line_variant_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "unit_conversion_id",
        "unit_conversion",
        "cya_inv_return_line_unit_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "location_id",
        "storage_location",
        "cya_inv_return_line_location_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "withdrawal_line_id",
        "inventory_withdrawal_line",
        "cya_inv_return_line_wd_line_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "withdrawal_pick_id",
        "inventory_withdrawal_pick",
        "cya_inv_return_line_wd_pick_org_fk",
    ),
    _tenant_fk(
        "inventory_return_line",
        "ledger_line_id",
        "ledger_line",
        "cya_inv_return_line_ledger_org_fk",
    ),
    # MOV-9: a return is written once, by its posting command, after that command's RETURN
    # transaction, and names a posted withdrawal when linked. It never changes.
    r"""CREATE TRIGGER `cya_inv_return_bi` BEFORE INSERT ON `inventory_return`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "return_id",
        "NEW.id",
        "inventory_return_event",
        (COMMAND,),
        "a return is written by its command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM ledger_transaction t JOIN command_receipt c ON c.id=t.command_id
 WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
 AND t.transaction_type='RETURN' AND t.recorded_at=NEW.posted_at
 AND t.actor_user_id=NEW.posted_by_id AND c.command_type='INVENTORY_RETURN_POST'
 AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.return_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return records its RETURN transaction';
END IF;
IF NEW.withdrawal_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal w
 WHERE w.id=NEW.withdrawal_id AND w.organization_id=NEW.organization_id AND w.status='POSTED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return links a posted withdrawal'; END IF;
END""",
    *_append_only("inventory_return", "cya_inv_return"),
    # A line is the posted RETURN ledger line of its number (LED-2). A line of a linked return
    # names a line of that withdrawal with the same item and variant; with a pick, that pick
    # removed stock, the line returns into the pick's lot and expiry, and all returns against the
    # pick add up to at most what it removed; without one, the line returns the withdrawal line's
    # overdraw, and all such returns add up to at most that overdraw (MOV-6, MOV-9).
    r"""CREATE TRIGGER `cya_inv_return_line_bi` BEFORE INSERT ON `inventory_return_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "return_id",
        "NEW.inventory_return_id",
        "inventory_return_event",
        (COMMAND,),
        "return lines are written by their command",
    )
    + r"""IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return line unit is not of its target';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_return h
 JOIN ledger_line g ON g.ledger_transaction_id=h.posted_transaction_id
 WHERE h.id=NEW.inventory_return_id AND h.organization_id=NEW.organization_id
 AND g.id=NEW.ledger_line_id AND g.organization_id=NEW.organization_id
 AND g.line_number=NEW.line_number AND g.item_id=NEW.item_id
 AND g.variant_id <=> NEW.variant_id AND g.location_id=NEW.location_id
 AND BINARY g.lot = BINARY NEW.lot AND g.expiry <=> NEW.expiry
 AND g.base_quantity=NEW.base_quantity AND g.quantity=NEW.quantity
 AND g.unit_conversion_id <=> NEW.unit_conversion_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return line is its posted ledger line';
END IF;
IF (NEW.withdrawal_line_id IS NULL) <> ((SELECT h.withdrawal_id FROM inventory_return h
  WHERE h.id=NEW.inventory_return_id) IS NULL)
 OR (NEW.withdrawal_line_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x
  JOIN inventory_return h ON h.withdrawal_id=x.withdrawal_id
  WHERE x.id=NEW.withdrawal_line_id AND h.id=NEW.inventory_return_id
  AND x.organization_id=NEW.organization_id AND x.item_id=NEW.item_id
  AND x.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return line links a line of its withdrawal';
END IF;
IF NEW.withdrawal_pick_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
 JOIN stock_balance b ON b.id=k.balance_id
 WHERE k.id=NEW.withdrawal_pick_id AND k.line_id=NEW.withdrawal_line_id AND COALESCE(k.removed,0) > 0
 AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry
 AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
  WHERE y.withdrawal_pick_id=NEW.withdrawal_pick_id) <= COALESCE(k.removed,0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return of a pick is its stock, at most what it removed';
END IF;
IF NEW.withdrawal_line_id IS NOT NULL AND NEW.withdrawal_pick_id IS NULL
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.id=NEW.withdrawal_line_id
 AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
  WHERE y.withdrawal_line_id=NEW.withdrawal_line_id AND y.withdrawal_pick_id IS NULL)
  <= COALESCE(x.overdrawn,0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return of an overdraw is at most what was overdrawn';
END IF;
END""",
    *_append_only("inventory_return_line", "cya_inv_return_line"),
    # AUD-1: one POSTED event per return, from its command, recording the return as written.
    *_event_checks("inventory_return_event", "cya_inv_return_evt"),
    _tenant_fk(
        "inventory_return_event",
        "inventory_return_id",
        "inventory_return",
        "cya_inv_return_evt_doc_org_fk",
    ),
    RETURN_EVENT_TRIGGER,
    *_append_only("inventory_return_event", "cya_inv_return_evt"),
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


def refuse_reverse_with_return_rows(apps, schema_editor):
    """Refuse to reverse while returns, their lines or history, their commands or their audit
    targets exist: dropping them would orphan the ids that append-only history names."""
    alias = schema_editor.connection.alias
    for name in ("InventoryReturn", "InventoryReturnLine", "InventoryReturnEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse returns while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="INVENTORY_RETURN").exists():
        raise RuntimeError(
            "cannot reverse returns while audit events refer to a return; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type=COMMAND).exists():
        raise RuntimeError(
            "cannot reverse returns while command receipts of their command exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    # Renumbering note (#593): follows 0035_returns, which follows 0034_count_rules (#598).
    dependencies = [("cya_inventory", "0035_returns")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_return_rows),
    ]
