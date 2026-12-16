"""Tenant references, the draft-only lifecycle of receipts and their lines, the append-only receipt
history, the receipt posting command in the ledger's attribution rule, and the INVENTORY_RECEIPT
audit target (SPEC 10.8 MOV-1, 10.7 LED-5, AUD-1, issue #587; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_ledger = importlib.import_module("cya.inventory.migrations.0014_ledger_rules")
# The audit target check and guard as the latest inventory migration left them (#589).
_audit = importlib.import_module("cya.inventory.migrations.0020_discrepancy_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    "'SCAN_LABEL','INVENTORY_DISCREPANCY')",
    "'SCAN_LABEL','INVENTORY_DISCREPANCY','INVENTORY_RECEIPT')",
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.target_id AND "
    "d.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.target_id AND "
    "d.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_RECEIPT' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_receipt r WHERE r.id=NEW.target_id AND "
    "r.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_RECEIPT'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_RECEIPT'") != 1
    or "'INVENTORY_DISCREPANCY'" not in AUDIT_TARGET_CHECK
    or "'INVENTORY_DISCREPANCY'" not in CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("receipt audit target rewrite did not apply")

# The ledger trigger's latest definition is 0014's: no later migration rewrites it.
# MOV-1, LED-5: posting a receipt writes its RECEIPT transaction from the posting command itself,
# so the ledger's attribution rule learns that command type (0014 asks stock operations to add
# theirs here).
# The command's response names its one transaction, so another RECEIPT transaction cannot borrow
# the posting command's attribution (no unique key ties a transaction to its command).
(_PREVIOUS_LEDGER_TRIGGER,) = [
    sql for sql in _ledger.SQL if sql.startswith("CREATE TRIGGER `cya_ledger_txn_bi`")
]
LEDGER_TRIGGER = _PREVIOUS_LEDGER_TRIGGER.replace(
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='LEDGER_POST')",
    " AND r.recorded_at=NEW.recorded_at AND (r.command_type='LEDGER_POST'\n"
    "  OR (r.command_type='INVENTORY_RECEIPT_POST' AND NEW.transaction_type='RECEIPT'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
)
if LEDGER_TRIGGER.count("INVENTORY_RECEIPT_POST") != 1:
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _PREVIOUS_LEDGER_TRIGGER]


# AUD-1: a receipt event's snapshot is the receipt as its command left it. The trigger binds every
# header field and every line, by line number, to the live rows when the event is inserted; the
# command writes the event after its receipt and line changes (cya.inventory.receiving.snapshot).
def _json(path):
    return f"json_extract(NEW.snapshot,{path})"


def _text(path, value):
    j = _json(path)
    return f"IFNULL(json_type({j})='STRING' AND BINARY json_unquote({j}) = BINARY {value}, FALSE)"


def _maybe_text(path, value):
    j = _json(path)
    return (
        f"IFNULL(IF({value} IS NULL, json_type({j})='NULL', json_type({j})='STRING'"
        f" AND BINARY json_unquote({j}) = BINARY {value}), FALSE)"
    )


def _integer(path, value):
    j = _json(path)
    return f"IFNULL(json_type({j})='INTEGER' AND {j} = {value}, FALSE)"


def _maybe_cost(path, value):
    j = _json(path)
    return (
        f"IFNULL(IF({value} IS NULL, json_type({j})='NULL', json_type({j})='STRING'"
        f" AND json_unquote({j}) REGEXP '^[0-9]{{1,10}}[.][0-9]{{1,4}}$'"
        f" AND CAST(json_unquote({j}) AS DECIMAL(20,4)) = {value}), FALSE)"
    )


def _line(field):
    return f"CONCAT(p,'.{field}')"


_HEADER = [
    _text("'$.status'", "h.status"),
    _integer("'$.revision'", "h.revision"),
    _text("'$.source_type'", "h.source_type"),
    _maybe_text("'$.supplier_id'", "h.supplier_id"),
    _text("'$.source_text'", "h.source_text"),
    _text("'$.receipt_type'", "h.receipt_type"),
    _text("'$.received_on'", "DATE_FORMAT(h.received_on,'%Y-%m-%d')"),
    _text("'$.reference'", "h.reference"),
    _text("'$.notes'", "h.notes"),
    _text("'$.receiver_id'", "h.receiver_id"),
    _maybe_text("'$.posted_transaction_id'", "h.posted_transaction_id"),
    _maybe_text("'$.posted_at'", "DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ')"),
]
_LINE = [
    _text(_line("line_id"), "x.id"),
    _integer(_line("line_number"), "x.line_number"),
    _text(_line("item_id"), "x.item_id"),
    _maybe_text(_line("variant_id"), "x.variant_id"),
    _maybe_text(_line("unit_conversion_id"), "x.unit_conversion_id"),
    _integer(_line("quantity"), "x.quantity"),
    _text(_line("location_id"), "x.location_id"),
    _text(_line("lot"), "x.lot"),
    _maybe_text(_line("expiry"), "DATE_FORMAT(x.expiry,'%Y-%m-%d')"),
    _maybe_cost(_line("unit_cost"), "x.unit_cost"),
]
RECEIPT_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_receipt_evt_bi` BEFORE INSERT ON `inventory_receipt_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE p VARCHAR(32);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_id'))=NEW.receipt_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_RECEIPT_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_RECEIPT_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_RECEIPT_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_RECEIPT_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_receipt_event e
 WHERE e.receipt_id=NEW.receipt_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_receipt h WHERE h.id=NEW.receipt_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 13, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event does not match its receipt';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_receipt_line x WHERE x.receipt_id=NEW.receipt_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event lines do not match its receipt';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_receipt_line x WHERE x.receipt_id=NEW.receipt_id
  AND x.line_number = i + 1 AND IFNULL(json_length(NEW.snapshot,p) = 10, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event lines do not match its receipt';
 END IF;
 SET i = i + 1;
END WHILE;
END"""
)


SQL = [
    f"ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    _tenant_fk("inventory_receipt", "supplier_id", "supplier", "cya_inv_receipt_supplier_org_fk"),
    _tenant_fk("inventory_receipt", "receiver_id", "user", "cya_inv_receipt_receiver_org_fk"),
    _tenant_fk("inventory_receipt", "created_by_id", "user", "cya_inv_receipt_creator_org_fk"),
    _tenant_fk(
        "inventory_receipt",
        "posted_transaction_id",
        "ledger_transaction",
        "cya_inv_receipt_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_line",
        "receipt_id",
        "inventory_receipt",
        "cya_inv_receipt_line_receipt_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_line", "item_id", "catalog_item", "cya_inv_receipt_line_item_org_fk"
    ),
    _tenant_fk(
        "inventory_receipt_line",
        "variant_id",
        "catalog_variant",
        "cya_inv_receipt_line_variant_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_line",
        "unit_conversion_id",
        "unit_conversion",
        "cya_inv_receipt_line_unit_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_line",
        "location_id",
        "storage_location",
        "cya_inv_receipt_line_location_org_fk",
    ),
    # LED-5: a receipt starts as a draft that holds nothing.
    r"""CREATE TRIGGER `cya_inv_receipt_bi` BEFORE INSERT ON `inventory_receipt`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt starts as a draft'; END IF;
END""",
    # Only a draft changes: it is edited (DRAFT to DRAFT), posted or discarded, each moving the
    # revision by one. Posting or discarding changes nothing else. A posted receipt names one
    # RECEIPT transaction of the posting command whose lines are exactly the receipt's lines, in
    # order, each with its cost layer at the line's cost (MOV-1, CST-1, CST-2). A posted or
    # discarded receipt never changes again (LED-1; a correction is issue #596).
    r"""CREATE TRIGGER `cya_inv_receipt_bu` BEFORE UPDATE ON `inventory_receipt`
FOR EACH ROW BEGIN
IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded receipt never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.source_type <=> OLD.source_type)
 OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (BINARY NEW.source_text <=> BINARY OLD.source_text)
 OR NOT (NEW.receipt_type <=> OLD.receipt_type) OR NOT (NEW.received_on <=> OLD.received_on)
 OR NOT (BINARY NEW.reference <=> BINARY OLD.reference)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes) OR NOT (NEW.receiver_id <=> OLD.receiver_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NEW.status = 'POSTED' AND (NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='RECEIPT' AND t.recorded_at=NEW.posted_at
  AND c.command_type='INVENTORY_RECEIPT_POST'
  AND t.line_count=(SELECT COUNT(*) FROM inventory_receipt_line x WHERE x.receipt_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_receipt_line x WHERE x.receipt_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN cost_layer k ON k.ledger_line_id=l.id
   WHERE l.ledger_transaction_id=NEW.posted_transaction_id AND l.line_number=x.line_number
   AND l.item_id=x.item_id AND l.variant_id <=> x.variant_id AND l.location_id=x.location_id
   AND BINARY l.lot = BINARY x.lot AND l.expiry <=> x.expiry AND l.quantity=x.quantity
   AND l.unit_conversion_id <=> x.unit_conversion_id
   AND k.entered_unit_cost <=> x.unit_cost)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted receipt names its own transaction';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_receipt_bd` BEFORE DELETE ON `inventory_receipt` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipts are never deleted'"
    ),
    # Lines are written, changed and removed only while their receipt is a draft; a variant is
    # of its item and a packaging unit of that item or variant (CAT-2, CAT-6).
    r"""CREATE TRIGGER `cya_inv_receipt_line_bi` BEFORE INSERT ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=NEW.receipt_id
 AND r.organization_id=NEW.organization_id AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line unit is not of its target';
END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_receipt_line_bu` BEFORE UPDATE ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT (NEW.receipt_id <=> OLD.receipt_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=OLD.receipt_id
  AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line unit is not of its target';
END IF;
END""",
    r"""CREATE TRIGGER `cya_inv_receipt_line_bd` BEFORE DELETE ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=OLD.receipt_id
 AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
END""",
    # AUD-1: the receipt history is append-only. Each event comes from its receipt command, in
    # sequence from CREATED, and records the receipt as that command left it.
    f"ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_snapshot` "
        "CHECK (json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk(
        "inventory_receipt_event",
        "receipt_id",
        "inventory_receipt",
        "cya_inv_receipt_evt_receipt_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_event",
        "command_id",
        "command_receipt",
        "cya_inv_receipt_evt_command_org_fk",
    ),
    _tenant_fk(
        "inventory_receipt_event", "actor_user_id", "user", "cya_inv_receipt_evt_actor_org_fk"
    ),
    RECEIPT_EVENT_TRIGGER,
    (
        "CREATE TRIGGER `cya_inv_receipt_evt_update` BEFORE UPDATE ON `inventory_receipt_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_inv_receipt_evt_delete` BEFORE DELETE ON `inventory_receipt_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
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


def refuse_reverse_with_receipt_rows(apps, schema_editor):
    """Refuse to reverse while receipts, their events, receipt postings or INVENTORY_RECEIPT
    targets exist."""
    alias = schema_editor.connection.alias
    for name in ("InventoryReceipt", "InventoryReceiptLine", "InventoryReceiptEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse inventory receipts while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="INVENTORY_RECEIPT").exists():
        raise RuntimeError(
            "cannot remove INVENTORY_RECEIPT audit target while audit events refer to it"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type="INVENTORY_RECEIPT_POST").exists():
        raise RuntimeError(
            "cannot remove the receipt posting command from the ledger rules while ledger "
            "transactions were posted by it"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0022_receipts")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_receipt_rows),
    ]
