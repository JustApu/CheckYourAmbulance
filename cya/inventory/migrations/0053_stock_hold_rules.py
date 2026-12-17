"""Command-bound append-only holds and their audit target (SPEC 10.8 MOV-12, issue #595).

stock_hold is an immutable placement. stock_hold_event is append-only PLACED/RELEASED/DISPOSED
history; a quantity hold's outstanding amount is its placed quantity less released/disposed
quantities. Placement rows and PLACED events belong to STOCK_HOLD_PLACE; release events to
STOCK_HOLD_RELEASE; a posted disposition writes DISPOSED events for the quantity holds it consumes.
A DISPOSED event belongs to a command that is still running: every command writes its SUCCEEDED
audit row last, after its effects, so a command with an audit row has completed and its receipt
cannot be reused, whatever the timestamps say (two instants can be equal). The running command
needs a DISPOSITION ledger transaction of its own, recorded no earlier than the hold, and its
DISPOSED events for a stock group never exceed what that transaction removed from the group; it
may write several DISPOSED events.
The placement trigger checks every row against its command's response batch, actor and instant,
with no event yet, so all rows of a multi-group quantity hold are inserted before its events.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_latest = importlib.import_module("cya.inventory.migrations.0047_item_catalog_map_rules")
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _withdrawals.ROLES
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks

# The audit target CHECK and guard are rewritten from their latest writer, #610's 0047, keeping
# every target it allows.
KEPT_TARGETS = (*_latest.KEPT_TARGETS, "INSPECTION_ITEM_CATALOG_MAP")

AUDIT_TARGET_CHECK = _latest.AUDIT_TARGET_CHECK.replace(
    "'INSPECTION_ITEM_CATALOG_MAP')",
    "'INSPECTION_ITEM_CATALOG_MAP','STOCK_HOLD')",
)
CREATE_AUDIT_TARGET_GUARD = _latest.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inspection_item_catalog_map m WHERE m.id=NEW.target_id AND "
    "m.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inspection_item_catalog_map m WHERE m.id=NEW.target_id AND "
    "m.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'STOCK_HOLD' AND NOT EXISTS (\n"
    " SELECT 1 FROM stock_hold h WHERE h.id=NEW.target_id AND "
    "h.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'STOCK_HOLD'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'STOCK_HOLD'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("stock hold audit target rewrite did not apply")

HOLD_INSERT_TRIGGER = r"""CREATE TRIGGER `cya_stock_hold_bi`
BEFORE INSERT ON `stock_hold`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('STOCK_HOLD_PLACE')
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.hold_batch_id'))=NEW.batch_id
  AND NOT EXISTS (SELECT 1 FROM stock_hold_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold is placed by its command'; END IF;
IF NEW.target_kind='QUANTITY' THEN
 IF NEW.quantity IS NULL OR NEW.quantity<1 OR NEW.balance_id IS NULL THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a quantity hold names its stock group';
 END IF;
ELSEIF NEW.target_kind IN ('ITEM','LOT') THEN
 IF NEW.quantity IS NOT NULL OR NEW.balance_id IS NOT NULL THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item or lot hold has no quantity';
 END IF;
END IF;
END"""

HOLD_EVENT_TRIGGER = r"""CREATE TRIGGER `cya_stock_hold_event_bi`
BEFORE INSERT ON `stock_hold_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at
  AND r.command_type IN ('STOCK_HOLD_PLACE','STOCK_HOLD_RELEASE','INVENTORY_DISPOSITION_POST','LEDGER_POST'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold event needs its command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM stock_hold h WHERE h.id=NEW.hold_id AND h.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold event needs its hold'; END IF;
IF NEW.sequence <> (
 SELECT IFNULL(MAX(e.sequence),0)+1 FROM stock_hold_event e
  WHERE e.hold_id=NEW.hold_id AND e.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hold event sequence mismatch'; END IF;
IF NEW.event_type='PLACED' THEN
 IF NEW.sequence<>1 OR NEW.command_id <> (
  SELECT h.command_id FROM stock_hold h WHERE h.id=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold starts with its placement'; END IF;
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)='QUANTITY'
  AND NOT (NEW.quantity <=> (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a quantity hold starts whole'; END IF;
ELSEIF NEW.event_type='RELEASED' THEN
 IF NEW.sequence<2 OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.hold_id'))=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold release names its hold'; END IF;
ELSEIF NEW.event_type='DISPOSED' THEN
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)<>'QUANTITY'
  OR NEW.quantity IS NULL OR NEW.quantity<1
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only quantity holds are disposed'; END IF;
 IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal needs a running disposition';
 END IF;
 IF NOT EXISTS (
  SELECT 1 FROM ledger_transaction t JOIN stock_hold h ON h.id=NEW.hold_id
   WHERE t.command_id=NEW.command_id AND t.organization_id=NEW.organization_id
    AND t.transaction_type='DISPOSITION' AND h.recorded_at<=t.recorded_at)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal needs its disposition'; END IF;
 IF (SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e JOIN stock_hold x ON x.id=e.hold_id
      WHERE e.command_id=NEW.command_id AND e.event_type='DISPOSED'
       AND x.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
    + NEW.quantity > (
     SELECT IFNULL(-SUM(l.base_quantity),0) FROM ledger_line l
      JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
      WHERE t.command_id=NEW.command_id AND t.transaction_type='DISPOSITION'
       AND l.base_quantity<0
       AND l.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal exceeds its disposed stock';
 END IF;
END IF;
IF NEW.event_type IN ('RELEASED','DISPOSED')
 AND (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)='QUANTITY' THEN
 IF NEW.quantity IS NULL OR NEW.quantity<1 OR (
  SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e
   WHERE e.hold_id=NEW.hold_id AND e.event_type IN ('RELEASED','DISPOSED'))
  + NEW.quantity > (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hold release exceeds its quantity'; END IF;
END IF;
END"""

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

COMMAND_TYPES = ("STOCK_HOLD_PLACE", "STOCK_HOLD_RELEASE")

SQL = [
    f"ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_batch_uuid` CHECK "
    f"(cast(`batch_id` as char charset binary) {UUID})",
    f"ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_roles` CHECK {ROLES}",
    "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_custom` "
    "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    _tenant_fk("stock_hold", "location_id", "storage_location", "stock_hold_location_org_fk"),
    _tenant_fk("stock_hold", "item_id", "catalog_item", "stock_hold_item_org_fk"),
    _tenant_fk("stock_hold", "variant_id", "catalog_variant", "stock_hold_variant_org_fk"),
    _tenant_fk("stock_hold", "balance_id", "stock_balance", "stock_hold_balance_org_fk"),
    _tenant_fk("stock_hold", "command_id", "command_receipt", "stock_hold_command_org_fk"),
    _tenant_fk("stock_hold", "actor_user_id", "user", "stock_hold_actor_org_fk"),
    HOLD_INSERT_TRIGGER,
    HOLD_EVENT_TRIGGER,
    *_event_checks("stock_hold_event", "stock_hold_evt"),
    _tenant_fk("stock_hold_event", "hold_id", "stock_hold", "stock_hold_evt_hold_org_fk"),
    *_append_only("stock_hold", "cya_stock_hold"),
    *_append_only("stock_hold_event", "cya_stock_hold_evt"),
    *AUDIT_SQL,
]
# The composite tenant foreign keys are dropped first: InnoDB backs each with 0050's indexes, and
# Django's reverse of 0050 knows only its own foreign keys, so a surviving one refuses the index
# drop (MariaDB 1553) on an empty database.
_TENANT_FKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in SQL
    if " FOREIGN KEY (organization_id," in statement
]
# Every CHECK and trigger the forward SQL creates for the hold tables is dropped too, so 0053 alone
# can be unapplied and applied again (issue #703: the CHECKs survived and re-applying hit MariaDB
# 1826). The audit statements are left to AUDIT_REVERSE_SQL, which restores 0052's audit guard.
_HOLD_SQL = [statement for statement in SQL if statement not in AUDIT_SQL]
_CHECKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in _HOLD_SQL
    if statement.startswith("ALTER TABLE")
    and " ADD CONSTRAINT " in statement
    and " FOREIGN KEY " not in statement
]
_TRIGGERS = [
    statement.split("`")[1] for statement in _HOLD_SQL if statement.startswith("CREATE TRIGGER")
]
# InnoDB names the index it creates for a foreign key after the key, and DROP FOREIGN KEY leaves
# that index behind; where a key reused an existing index there is none, hence IF EXISTS.
REVERSE_SQL = [
    *(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`" for table, name in _TENANT_FKS),
    *(f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`" for table, name in _TENANT_FKS),
    *AUDIT_REVERSE_SQL,
    *(f"DROP TRIGGER `{name}`" for name in reversed(_TRIGGERS)),
    *(f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`" for table, name in reversed(_CHECKS)),
]


def refuse_reverse_with_hold_rows(apps, schema_editor):
    """Refuse to drop holds while placements, their history or commands exist."""
    alias = schema_editor.connection.alias
    for name in ("StockHold", "StockHoldEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse stock holds while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="STOCK_HOLD").exists():
        raise RuntimeError("cannot reverse stock holds while audit events refer to them")
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError("cannot reverse stock holds while hold command receipts exist")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0052_stock_holds")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_hold_rows),
    ]
