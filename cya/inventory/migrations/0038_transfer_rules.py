"""Tenant references, the draft-only lifecycle of immediate transfers, their lines and picks,
posting as the posting command's own TRANSFER transaction, append-only transfer history, the
transfer posting command in the ledger's attribution rule, and the INVENTORY_TRANSFER audit target
(SPEC 10.8 MOV-2, MOV-3, MOV-7, 10.7 LED-4, LED-5, AUD-1, issue #591; MariaDB 11.8)."""

import importlib

from django.db import migrations

# The shared helpers (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The latest definitions of the ledger trigger and the audit target (INVENTORY_RETURN, #593).
_latest = importlib.import_module("cya.inventory.migrations.0036_return_rules")
_reverse = _withdrawals._reverse
_tenant_fk = _withdrawals._tenant_fk
UUID = _withdrawals.UUID
INSTANT = _withdrawals.INSTANT
_text = _withdrawals._text
_maybe_text = _withdrawals._maybe_text
_integer = _withdrawals._integer
_boolean = _withdrawals._boolean
_at = _withdrawals._at
_in_flight = _withdrawals._in_flight
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks

KEPT_TARGETS = (
    "INVENTORY_DISCREPANCY",
    "INVENTORY_RECEIPT",
    "PROPERTY_ASSET",
    "RECEIPT_TYPE",
    "INVENTORY_WITHDRAWAL",
    "INVENTORY_DESTINATION",
    "INVENTORY_COUNT",
    "INVENTORY_RETURN",
)

AUDIT_TARGET_CHECK = _latest.AUDIT_TARGET_CHECK.replace(
    "'INVENTORY_COUNT','INVENTORY_RETURN')",
    "'INVENTORY_COUNT','INVENTORY_RETURN','INVENTORY_TRANSFER')",
)
CREATE_AUDIT_TARGET_GUARD = _latest.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_return n WHERE n.id=NEW.target_id AND "
    "n.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_return n WHERE n.id=NEW.target_id AND "
    "n.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_TRANSFER' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_TRANSFER'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_TRANSFER'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("transfer audit target rewrite did not apply")

# MOV-7, LED-5: posting a transfer writes its TRANSFER transaction from the posting command
# itself, named in the command's response, as receipts (0023), withdrawals (0031) and returns
# (0036) do.
LEDGER_TRIGGER = _latest.LEDGER_TRIGGER.replace(
    "  OR (r.command_type='INVENTORY_RETURN_POST' AND NEW.transaction_type='RETURN'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
    "  OR (r.command_type='INVENTORY_RETURN_POST' AND NEW.transaction_type='RETURN'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)\n"
    "  OR (r.command_type='INVENTORY_TRANSFER_POST' AND NEW.transaction_type='TRANSFER'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))",
)
if any(
    LEDGER_TRIGGER.count(command) != 1
    for command in (
        "INVENTORY_TRANSFER_POST",
        "INVENTORY_RETURN_POST",
        "INVENTORY_WITHDRAWAL_POST",
        "INVENTORY_RECEIPT_POST",
    )
):
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _latest.LEDGER_TRIGGER]

_HEADER = [
    _text("'$.status'", "h.status"),
    _integer("'$.revision'", "h.revision"),
    _text("'$.source_location_id'", "h.source_location_id"),
    _text("'$.destination_location_id'", "h.destination_location_id"),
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
    _boolean(_at("p", "physical_override"), "x.physical_override"),
]
_PICK = [
    _integer(_at("q", "pick_number"), "k.pick_number"),
    _text(_at("q", "balance_id"), "k.balance_id"),
    _integer(_at("q", "quantity"), "k.quantity"),
]

TRANSFER_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_transfer_evt_bi` BEFORE INSERT ON `inventory_transfer_event`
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
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_TRANSFER_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_TRANSFER_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_TRANSFER_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_TRANSFER_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_transfer_event e
 WHERE e.transfer_id=NEW.transfer_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer h WHERE h.id=NEW.transfer_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 8, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event does not match its transfer';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_transfer_line x WHERE x.transfer_id=NEW.transfer_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_transfer_line x WHERE x.transfer_id=NEW.transfer_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 9, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_transfer_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_transfer_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 3, FALSE)
   AND """
    + "\n   AND ".join(_PICK)
    + r""")
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END"""
)

_LINE_TRANSFER = "(SELECT x.transfer_id FROM inventory_transfer_line x WHERE x.id={line})"

# Lines and picks are written and removed only while their transfer is a draft.
_DRAFT_OF_LINE = (
    "SELECT 1 FROM inventory_transfer t JOIN inventory_transfer_line x"
    " ON x.transfer_id=t.id WHERE x.id={line} AND t.status='DRAFT'"
)

# The picks of a transfer, joined to their lines.
_PICKS_OF = (
    "inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id"
    " WHERE x.transfer_id={transfer}"
)

SQL = [
    f"ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_transfer_line` ADD CONSTRAINT `cya_inv_transfer_line_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_transfer_pick` ADD CONSTRAINT `cya_inv_transfer_pick_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    _tenant_fk(
        "inventory_transfer",
        "source_location_id",
        "storage_location",
        "cya_inv_transfer_source_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer",
        "destination_location_id",
        "storage_location",
        "cya_inv_transfer_destination_org_fk",
    ),
    _tenant_fk("inventory_transfer", "created_by_id", "user", "cya_inv_transfer_creator_org_fk"),
    _tenant_fk(
        "inventory_transfer",
        "posted_transaction_id",
        "ledger_transaction",
        "cya_inv_transfer_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_line",
        "transfer_id",
        "inventory_transfer",
        "cya_inv_transfer_line_doc_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_line", "item_id", "catalog_item", "cya_inv_transfer_line_item_org_fk"
    ),
    _tenant_fk(
        "inventory_transfer_line",
        "variant_id",
        "catalog_variant",
        "cya_inv_transfer_line_variant_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_line",
        "unit_conversion_id",
        "unit_conversion",
        "cya_inv_transfer_line_unit_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_pick",
        "line_id",
        "inventory_transfer_line",
        "cya_inv_transfer_pick_line_org_fk",
    ),
    _tenant_fk(
        "inventory_transfer_pick",
        "balance_id",
        "stock_balance",
        "cya_inv_transfer_pick_balance_org_fk",
    ),
    # INVM-4, LED-5: a transfer is inserted only by its running create command (the agency's
    # receipt whose response names the row's id and that has no event yet), as a draft that holds
    # nothing, created by that command's actor at its recorded time, which never change after;
    # the command then writes its CREATED event, so no transfer lacks its history.
    r"""CREATE TRIGGER `cya_inv_transfer_bi` BEFORE INSERT ON `inventory_transfer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_TRANSFER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new transfer needs its create command';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_TRANSFER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND r.actor_user_id <=> NEW.created_by_id AND r.recorded_at <=> NEW.created_at)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer is created by its command actor at its time';
END IF;
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer starts as a draft'; END IF;
END""",
    # Only a draft changes: it is edited, posted or discarded, each moving the revision by one,
    # and posting or discarding changes no detail. A posted transfer names the posting command's
    # TRANSFER transaction, which moved every pick's whole quantity out of its group to the
    # transfer's destination; every line's picks add up to the line (MOV-7).
    r"""CREATE TRIGGER `cya_inv_transfer_bu` BEFORE UPDATE ON `inventory_transfer`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "transfer_id",
        "NEW.id",
        "inventory_transfer_event",
        (
            "INVENTORY_TRANSFER_UPDATE",
            "INVENTORY_TRANSFER_DISCARD",
            "INVENTORY_TRANSFER_POST",
        ),
        "a transfer changes only by its command",
    )
    + r"""IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded transfer never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.source_location_id <=> OLD.source_location_id)
 OR NOT (NEW.destination_location_id <=> OLD.destination_location_id)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NOT (NEW.source_location_id <=> OLD.source_location_id) AND EXISTS (SELECT 1 FROM """
    + _PICKS_OF.format(transfer="NEW.id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'picks are removed before the source changes';
END IF;
IF NEW.status = 'POSTED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id
  AND x.base_quantity <> (SELECT COALESCE(SUM(k.quantity),0) FROM inventory_transfer_pick k
   WHERE k.line_id=x.id))
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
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
END""",
    (
        "CREATE TRIGGER `cya_inv_transfer_bd` BEFORE DELETE ON `inventory_transfer` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfers are never deleted'"
    ),
    # Lines are written and removed only in a draft, and never changed; a variant is of its item
    # and a packaging unit of that item or variant (CAT-2, CAT-6).
    r"""CREATE TRIGGER `cya_inv_transfer_line_bi` BEFORE INSERT ON `inventory_transfer_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "transfer_id",
        "NEW.transfer_id",
        "inventory_transfer_event",
        ("INVENTORY_TRANSFER_CREATE", "INVENTORY_TRANSFER_UPDATE"),
        "transfer lines change only by their command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.transfer_id
 AND t.organization_id=NEW.organization_id AND t.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only in a draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer line unit is not of its target';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_transfer_line_bu` BEFORE UPDATE ON `inventory_transfer_line` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'a transfer line never changes'"
    ),
    r"""CREATE TRIGGER `cya_inv_transfer_line_bd` BEFORE DELETE ON `inventory_transfer_line`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "transfer_id",
        "OLD.transfer_id",
        "inventory_transfer_event",
        ("INVENTORY_TRANSFER_UPDATE",),
        "transfer lines change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only in a draft';
END IF;
END""",
    # A pick names a stock group of its line's item or variant at its transfer's source (MOV-2).
    r"""CREATE TRIGGER `cya_inv_transfer_pick_bi` BEFORE INSERT ON `inventory_transfer_pick`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "transfer_id",
        _LINE_TRANSFER.format(line="NEW.line_id"),
        "inventory_transfer_event",
        ("INVENTORY_TRANSFER_CREATE", "INVENTORY_TRANSFER_UPDATE"),
        "transfer picks change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="NEW.line_id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only in a draft';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer_line x
 JOIN inventory_transfer t ON t.id=x.transfer_id
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=t.source_location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line at the source';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_transfer_pick_bu` BEFORE UPDATE ON `inventory_transfer_pick` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'a transfer pick never changes'"
    ),
    r"""CREATE TRIGGER `cya_inv_transfer_pick_bd` BEFORE DELETE ON `inventory_transfer_pick`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "OLD.organization_id",
        "transfer_id",
        _LINE_TRANSFER.format(line="OLD.line_id"),
        "inventory_transfer_event",
        ("INVENTORY_TRANSFER_UPDATE",),
        "transfer picks change only by their command",
    )
    + r"""IF NOT EXISTS ("""
    + _DRAFT_OF_LINE.format(line="OLD.line_id")
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only in a draft';
END IF;
END""",
    # AUD-1: the transfer history is append-only, from its commands, in sequence from CREATED,
    # recording the transfer as each command left it.
    *_event_checks("inventory_transfer_event", "cya_inv_transfer_evt"),
    _tenant_fk(
        "inventory_transfer_event",
        "transfer_id",
        "inventory_transfer",
        "cya_inv_transfer_evt_doc_org_fk",
    ),
    TRANSFER_EVENT_TRIGGER,
    *_append_only("inventory_transfer_event", "cya_inv_transfer_evt"),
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
    "INVENTORY_TRANSFER_CREATE",
    "INVENTORY_TRANSFER_UPDATE",
    "INVENTORY_TRANSFER_DISCARD",
    "INVENTORY_TRANSFER_POST",
)


def refuse_reverse_with_transfer_rows(apps, schema_editor):
    """Refuse to reverse while transfers, their history, their commands or their audit targets
    exist: dropping them would orphan the ids that append-only history names."""
    alias = schema_editor.connection.alias
    for name in (
        "InventoryTransfer",
        "InventoryTransferLine",
        "InventoryTransferPick",
        "InventoryTransferEvent",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse transfers while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="INVENTORY_TRANSFER").exists():
        raise RuntimeError(
            "cannot reverse transfers while audit events refer to a transfer; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse transfers while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0037_transfers")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_TRIGGER_SQL, reverse_sql=LEDGER_TRIGGER_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_transfer_rows),
    ]
