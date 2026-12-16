"""Tenant references, the append-only ledger, the stock-balance projection and the
LEDGER_TRANSACTION audit target (SPEC 10.7 LED-1 to LED-7, issue #584; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_recipients = importlib.import_module("cya.inventory.migrations.0012_recipient_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _recipients.AUDIT_TARGET_CHECK.replace(
    "'SUPPLIER','RECIPIENT')", "'SUPPLIER','RECIPIENT','LEDGER_TRANSACTION')"
)
CREATE_AUDIT_TARGET_GUARD = _recipients.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM recipient p WHERE p.id=NEW.target_id AND "
    "p.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM recipient p WHERE p.id=NEW.target_id AND "
    "p.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'LEDGER_TRANSACTION' AND NOT EXISTS (\n"
    " SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _recipients.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _recipients.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("ledger audit target rewrite did not apply")

# The stock group's identity digest; cya.inventory.ledger.group_key computes the same value. The
# lot comes last, so no lot text can imitate another group's expiry.
GROUP_KEY = (
    "SHA2(CONCAT_WS('|', NEW.item_id, COALESCE(NEW.variant_id,''), NEW.location_id, "
    "COALESCE(DATE_FORMAT(NEW.expiry,'%Y-%m-%d'),''), CONVERT(NEW.lot USING utf8mb4)), 256)"
)

SQL = [
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{short}_uuid` CHECK "
        f"(cast(`id` as char charset binary) {UUID})"
        for table, short in (
            ("stock_balance", "stock_balance"),
            ("ledger_transaction", "ledger_txn"),
            ("ledger_line", "ledger_line"),
        )
    ),
    (
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `cya_ledger_txn_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `cya_ledger_txn_custom_roles` CHECK "
        "(json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk("stock_balance", "item_id", "catalog_item", "cya_stock_balance_item_org_fk"),
    _tenant_fk(
        "stock_balance", "variant_id", "catalog_variant", "cya_stock_balance_variant_org_fk"
    ),
    _tenant_fk(
        "stock_balance", "location_id", "storage_location", "cya_stock_balance_location_org_fk"
    ),
    _tenant_fk(
        "ledger_transaction", "command_id", "command_receipt", "cya_ledger_txn_command_org_fk"
    ),
    _tenant_fk("ledger_transaction", "actor_user_id", "user", "cya_ledger_txn_actor_org_fk"),
    _tenant_fk(
        "ledger_transaction", "corrects_id", "ledger_transaction", "cya_ledger_txn_corrects_org_fk"
    ),
    _tenant_fk("ledger_line", "balance_id", "stock_balance", "cya_ledger_line_balance_org_fk"),
    _tenant_fk("ledger_line", "item_id", "catalog_item", "cya_ledger_line_item_org_fk"),
    _tenant_fk("ledger_line", "variant_id", "catalog_variant", "cya_ledger_line_variant_org_fk"),
    _tenant_fk("ledger_line", "location_id", "storage_location", "cya_ledger_line_location_org_fk"),
    _tenant_fk(
        "ledger_line",
        "counterpart_location_id",
        "storage_location",
        "cya_ledger_line_counterpart_org_fk",
    ),
    _tenant_fk(
        "ledger_line", "unit_conversion_id", "unit_conversion", "cya_ledger_line_unit_org_fk"
    ),
    # A stock group is created empty for a stockable item (CAT-2: a variant of the item, or the
    # item itself when it has no variant; PROP-5: never an individually tracked asset) and its
    # identity never changes.
    rf"""CREATE TRIGGER `cya_stock_balance_bi` BEFORE INSERT ON `stock_balance`
FOR EACH ROW BEGIN
IF NEW.quantity <> 0 OR NEW.group_key <> {GROUP_KEY}
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group must start empty with its key';
END IF;
IF NOT EXISTS (SELECT 1 FROM catalog_item c WHERE c.id=NEW.item_id
 AND c.organization_id=NEW.organization_id AND c.kind='INVENTORY'
 AND c.tracking_mode IN ('CONSUMABLE','RETURNABLE'))
 OR (NEW.variant_id IS NULL AND EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.item_id=NEW.item_id))
 OR (NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group must name a stockable target';
END IF;
END""",
    # LED-3: the balance always equals the sum of its posted lines; only sealing them moves it.
    r"""CREATE TRIGGER `cya_stock_balance_bu` BEFORE UPDATE ON `stock_balance`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.lot <=> OLD.lot) OR NOT (NEW.expiry <=> OLD.expiry)
 OR NOT (NEW.group_key <=> OLD.group_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group identity is fixed'; END IF;
IF NEW.quantity <> (SELECT COALESCE(SUM(l.base_quantity),0) FROM ledger_line l
 JOIN ledger_transaction t ON t.id=l.ledger_transaction_id WHERE l.balance_id=OLD.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock balance is derived from the ledger';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_stock_balance_bd` BEFORE DELETE ON `stock_balance` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock groups are never deleted'"
    ),
    # LED-1: a posting writes its lines, then its transaction. Inserting the transaction seals
    # the lines: it is refused unless exactly line_count lines, numbered from 1, are present, each
    # in its agency, at its instant and moving stock in the direction its type allows. A transfer
    # (MOV-7) moves stock and never creates or loses it: each line has its opposite leg, the same
    # item, variant, lot and expiry with the ends swapped and the opposite quantity, and each
    # item, variant, lot and expiry sums to zero. It comes
    # from the command that recorded it, by its actor and at its time; stock operations that post
    # through the ledger add their command types here.
    r"""CREATE TRIGGER `cya_ledger_txn_bi` BEFORE INSERT ON `ledger_transaction`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='LEDGER_POST')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction receipt attribution mismatch';
END IF;
IF (SELECT COUNT(*) FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id) <> NEW.line_count
 OR EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id AND (
  l.organization_id <> NEW.organization_id OR l.effective_at <> NEW.effective_at
  OR l.line_number > NEW.line_count
  OR NOT (
   (NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE','RETURN') AND l.base_quantity > 0
    AND l.counterpart_location_id IS NULL)
   OR (NEW.transaction_type IN ('WITHDRAWAL','DISPOSITION') AND l.base_quantity < 0
    AND l.counterpart_location_id IS NULL)
   OR (NEW.transaction_type = 'TRANSFER' AND l.counterpart_location_id IS NOT NULL
    AND l.counterpart_location_id <> l.location_id AND EXISTS (SELECT 1 FROM ledger_line m
     WHERE m.ledger_transaction_id=NEW.id AND m.location_id=l.counterpart_location_id
     AND m.counterpart_location_id=l.location_id AND m.base_quantity=-l.base_quantity
     AND m.item_id=l.item_id AND m.variant_id <=> l.variant_id AND m.lot=l.lot
     AND m.expiry <=> l.expiry)))))
 OR (NEW.transaction_type = 'TRANSFER' AND EXISTS (SELECT 1 FROM ledger_line l
  WHERE l.ledger_transaction_id=NEW.id
  GROUP BY l.item_id, l.variant_id, l.lot, l.expiry HAVING SUM(l.base_quantity) <> 0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction lines are incomplete or do not fit';
END IF;
END""",
    # LED-3: the sealed lines move their stock groups' balances; the CHECK refuses a negative one.
    r"""CREATE TRIGGER `cya_ledger_txn_ai` AFTER INSERT ON `ledger_transaction`
FOR EACH ROW UPDATE stock_balance b JOIN (SELECT l.balance_id, SUM(l.base_quantity) AS moved
 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id GROUP BY l.balance_id) m
 ON m.balance_id=b.id SET b.quantity = b.quantity + m.moved""",
    (
        "CREATE TRIGGER `cya_ledger_txn_update` BEFORE UPDATE ON `ledger_transaction` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_ledger_txn_delete` BEFORE DELETE ON `ledger_transaction` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    # A line is written only before its transaction exists, and repeats its stock group's identity.
    r"""CREATE TRIGGER `cya_ledger_line_bi` BEFORE INSERT ON `ledger_line`
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.ledger_transaction_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction is already posted';
END IF;
IF NOT EXISTS (SELECT 1 FROM stock_balance b WHERE b.id=NEW.balance_id
 AND b.organization_id=NEW.organization_id AND b.item_id=NEW.item_id
 AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id
 AND b.lot=NEW.lot AND b.expiry <=> NEW.expiry)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger line does not match its stock group';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_ledger_line_update` BEFORE UPDATE ON `ledger_line` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    # A posted line is never deleted; a line no transaction sealed was never posted.
    r"""CREATE TRIGGER `cya_ledger_line_delete` BEFORE DELETE ON `ledger_line`
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=OLD.ledger_transaction_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'; END IF;
END""",
]

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _recipients.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    "ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK "
    f"({_recipients.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_ledger_rows(apps, schema_editor):
    """Refuse to reverse while ledger rows or LEDGER_TRANSACTION audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("StockBalance", "LedgerTransaction", "LedgerLine"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse the inventory ledger while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="LEDGER_TRANSACTION").exists():
        raise RuntimeError(
            "cannot remove LEDGER_TRANSACTION audit target while audit events refer to it"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0013_ledger")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_ledger_rows),
    ]
