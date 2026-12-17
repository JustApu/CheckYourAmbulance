"""Command-bound, append-only thresholds and their audit target (SPEC 10.11 RPL-1, RPL-2, AUD-4;
issue #600).

stock_threshold is the immutable identity of one threshold, written only by the running
``STOCK_THRESHOLD_SET`` command whose response names it, before that command's first event. Its
scope shape is a CHECK and its key a stored generated column with a unique index (0061), so one
threshold exists per scope, location, item and variant, AGENCY and parent-item ones included.
The trigger also keeps it to a stock item, a variant of that item and an active ordinary location.

stock_threshold_event is append-only SET/CLEARED history, one event per command, written while
the command runs (every command writes its audit row last, so a command with an audit row has
completed). SET belongs to ``STOCK_THRESHOLD_SET`` and CLEARED to ``STOCK_THRESHOLD_CLEAR``, each
naming the threshold in its response; sequences are consecutive, the first event is the creating
command's SET, CLEARED follows only a SET, and a SET needs the threshold's location still active
and ordinary. The levels themselves are CHECKs from 0061: non-negative, ordered where set, at
least one on a SET and none on a CLEARED.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _withdrawals.ROLES
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks

# --- Audit target rewrite: the one place to re-anchor at a rebase ---------------------------------
# The audit target CHECK and guard are rewritten from their latest writer, #617 B1's 0059, keeping
# every target it allows. If another migration rewrites them first, point _latest, the KEPT_TARGETS
# addition and the two anchors below at that migration instead.
_latest = importlib.import_module("cya.inventory.migrations.0059_property_incident_file_rules")
KEPT_TARGETS = (*_latest.KEPT_TARGETS, *_latest.TARGETS)
AUDIT_TARGET_CHECK = _latest.AUDIT_TARGET_CHECK.replace(
    "'LEDGER_CORRECTION','PROPERTY_INCIDENT_FILE')",
    "'LEDGER_CORRECTION','PROPERTY_INCIDENT_FILE','STOCK_THRESHOLD')",
)
CREATE_AUDIT_TARGET_GUARD = _latest.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM property_incident_file pf WHERE pf.id=NEW.target_id AND "
    "pf.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM property_incident_file pf WHERE pf.id=NEW.target_id AND "
    "pf.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'STOCK_THRESHOLD' AND NOT EXISTS (\n"
    " SELECT 1 FROM stock_threshold t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'STOCK_THRESHOLD'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'STOCK_THRESHOLD'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("stock threshold audit target rewrite did not apply")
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
# --- End of the audit target rewrite --------------------------------------------------------------

THRESHOLD_INSERT_TRIGGER = r"""CREATE TRIGGER `cya_stock_threshold_bi`
BEFORE INSERT ON `stock_threshold`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type='STOCK_THRESHOLD_SET'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.threshold_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)
  AND NOT EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold is created by its command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM catalog_item c WHERE c.id=NEW.item_id AND c.organization_id=NEW.organization_id
  AND c.kind='INVENTORY' AND (c.tracking_mode IS NULL OR c.tracking_mode<>'INDIVIDUAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold is for a stock item'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM catalog_variant v WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id
  AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold variant belongs to its item'; END IF;
IF NEW.location_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id
  AND l.organization_id=NEW.organization_id AND l.kind='ORDINARY' AND l.state='ACTIVE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold location is active and ordinary';
END IF;
END"""

THRESHOLD_EVENT_TRIGGER = r"""CREATE TRIGGER `cya_stock_threshold_event_bi`
BEFORE INSERT ON `stock_threshold_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at
  AND ((NEW.event_type='SET' AND r.command_type='STOCK_THRESHOLD_SET')
   OR (NEW.event_type='CLEARED' AND r.command_type='STOCK_THRESHOLD_CLEAR'))
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.threshold_id'))=NEW.threshold_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs its command'; END IF;
IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs a running command';
END IF;
IF EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'one threshold event per command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM stock_threshold t WHERE t.id=NEW.threshold_id
  AND t.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs its threshold'; END IF;
IF NEW.sequence <> (
 SELECT IFNULL(MAX(e.sequence),0)+1 FROM stock_threshold_event e
  WHERE e.threshold_id=NEW.threshold_id AND e.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'threshold event sequence mismatch'; END IF;
IF NEW.sequence=1 AND (NEW.event_type<>'SET' OR NEW.command_id <> (
 SELECT t.command_id FROM stock_threshold t WHERE t.id=NEW.threshold_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold starts with its own SET'; END IF;
IF NEW.event_type='CLEARED' AND NOT EXISTS (
 SELECT 1 FROM stock_threshold_event e WHERE e.threshold_id=NEW.threshold_id
  AND e.sequence=NEW.sequence-1 AND e.event_type='SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a set threshold is cleared'; END IF;
IF NEW.event_type='SET' AND EXISTS (
 SELECT 1 FROM stock_threshold t JOIN storage_location l ON l.id=t.location_id
  WHERE t.id=NEW.threshold_id AND NOT (l.kind='ORDINARY' AND l.state='ACTIVE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold location is active and ordinary';
END IF;
END"""

COMMAND_TYPES = ("STOCK_THRESHOLD_SET", "STOCK_THRESHOLD_CLEAR")

SQL = [
    f"ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_threshold_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_threshold_roles` CHECK {ROLES}",
    "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_threshold_custom` "
    "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    _tenant_fk("stock_threshold", "location_id", "storage_location", "stock_thr_location_org_fk"),
    _tenant_fk("stock_threshold", "item_id", "catalog_item", "stock_thr_item_org_fk"),
    _tenant_fk("stock_threshold", "variant_id", "catalog_variant", "stock_thr_variant_org_fk"),
    _tenant_fk("stock_threshold", "command_id", "command_receipt", "stock_thr_command_org_fk"),
    _tenant_fk("stock_threshold", "actor_user_id", "user", "stock_thr_actor_org_fk"),
    THRESHOLD_INSERT_TRIGGER,
    THRESHOLD_EVENT_TRIGGER,
    *_event_checks("stock_threshold_event", "stock_thr_evt"),
    _tenant_fk(
        "stock_threshold_event", "threshold_id", "stock_threshold", "stock_thr_evt_thr_org_fk"
    ),
    *_append_only("stock_threshold", "cya_stock_threshold"),
    *_append_only("stock_threshold_event", "cya_stock_threshold_evt"),
    *AUDIT_SQL,
]
# Reversed as #703 taught for 0053: the composite tenant foreign keys first, then the indexes InnoDB
# made for them (DROP FOREIGN KEY leaves them behind; IF EXISTS where a key reused an index), the
# audit statements, then every trigger and CHECK this migration made, so it can be unapplied and
# applied again.
_TENANT_FKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in SQL
    if " FOREIGN KEY (organization_id," in statement
]
_THRESHOLD_SQL = [statement for statement in SQL if statement not in AUDIT_SQL]
_CHECKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in _THRESHOLD_SQL
    if statement.startswith("ALTER TABLE")
    and " ADD CONSTRAINT " in statement
    and " FOREIGN KEY " not in statement
]
_TRIGGERS = [
    statement.split("`")[1]
    for statement in _THRESHOLD_SQL
    if statement.startswith("CREATE TRIGGER")
]
REVERSE_SQL = [
    *(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`" for table, name in _TENANT_FKS),
    *(f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`" for table, name in _TENANT_FKS),
    *AUDIT_REVERSE_SQL,
    *(f"DROP TRIGGER `{name}`" for name in reversed(_TRIGGERS)),
    *(f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`" for table, name in reversed(_CHECKS)),
]


def refuse_reverse_with_threshold_rows(apps, schema_editor):
    """Refuse to drop thresholds while identities, their history or their commands exist."""
    alias = schema_editor.connection.alias
    for name in ("StockThreshold", "StockThresholdEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse stock thresholds while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="STOCK_THRESHOLD").exists():
        raise RuntimeError("cannot reverse stock thresholds while audit events refer to them")
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError("cannot reverse stock thresholds while threshold command receipts exist")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0061_stock_thresholds")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_threshold_rows),
    ]
