"""Tenant references, fixed discrepancy facts, append-only history, no deletion and the
INVENTORY_DISCREPANCY audit target (SPEC 10.10 DSC-1, DSC-2, issue #589; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_ledger = importlib.import_module("cya.inventory.migrations.0014_ledger_rules")
_scan = importlib.import_module("cya.inventory.migrations.0016_scan_label_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _scan.AUDIT_TARGET_CHECK.replace(
    "'LEDGER_TRANSACTION','SCAN_LABEL')",
    "'LEDGER_TRANSACTION','SCAN_LABEL','INVENTORY_DISCREPANCY')",
)
CREATE_AUDIT_TARGET_GUARD = _scan.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM scan_label l WHERE l.id=NEW.target_id AND "
    "l.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM scan_label l WHERE l.id=NEW.target_id AND "
    "l.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_DISCREPANCY' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.target_id AND "
    "d.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _scan.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _scan.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("discrepancy audit target rewrite did not apply")

SQL = [
    f"ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_discrepancy_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT "
        "`cya_inv_disc_evt_custom_roles` CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk(
        "inventory_discrepancy", "location_id", "storage_location", "cya_inv_disc_location_org_fk"
    ),
    _tenant_fk("inventory_discrepancy", "item_id", "catalog_item", "cya_inv_disc_item_org_fk"),
    _tenant_fk(
        "inventory_discrepancy", "variant_id", "catalog_variant", "cya_inv_disc_variant_org_fk"
    ),
    _tenant_fk(
        "inventory_discrepancy",
        "source_transaction_id",
        "ledger_transaction",
        "cya_inv_disc_source_org_fk",
    ),
    _tenant_fk("inventory_discrepancy", "assignee_id", "user", "cya_inv_disc_assignee_org_fk"),
    _tenant_fk(
        "inventory_discrepancy_event",
        "discrepancy_id",
        "inventory_discrepancy",
        "cya_inv_disc_evt_disc_org_fk",
    ),
    _tenant_fk(
        "inventory_discrepancy_event",
        "command_id",
        "command_receipt",
        "cya_inv_disc_evt_command_org_fk",
    ),
    _tenant_fk(
        "inventory_discrepancy_event", "actor_user_id", "user", "cya_inv_disc_evt_actor_org_fk"
    ),
    _tenant_fk(
        "inventory_discrepancy_event", "assignee_id", "user", "cya_inv_disc_evt_assignee_org_fk"
    ),
    _tenant_fk(
        "inventory_discrepancy_event",
        "correction_transaction_id",
        "ledger_transaction",
        "cya_inv_disc_evt_correction_org_fk",
    ),
    # DSC-1: a discrepancy opens unassigned and open; a variant belongs to its item.
    r"""CREATE TRIGGER `cya_inv_discrepancy_bi` BEFORE INSERT ON `inventory_discrepancy`
FOR EACH ROW BEGIN
IF NEW.status <> 'OPEN' OR NEW.revision <> 1 OR NEW.assignee_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a discrepancy opens open and unassigned'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy variant mismatch'; END IF;
END""",
    # What a discrepancy is about never changes; each change moves the revision by one.
    r"""CREATE TRIGGER `cya_inv_discrepancy_bu` BEFORE UPDATE ON `inventory_discrepancy`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.location_id <=> OLD.location_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (BINARY NEW.lot <=> BINARY OLD.lot)
 OR NOT (NEW.expiry <=> OLD.expiry) OR NOT (NEW.quantity <=> OLD.quantity)
 OR NOT (BINARY NEW.summary <=> BINARY OLD.summary)
 OR NOT (NEW.source_transaction_id <=> OLD.source_transaction_id)
 OR NOT (NEW.opened_at <=> OLD.opened_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy facts are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy revision mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_discrepancy_bd` BEFORE DELETE ON `inventory_discrepancy` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
        "'discrepancies are never deleted'"
    ),
    # Each event is attributed to its command's receipt, numbered in order (the first is the
    # opening), and records the header's state after the change.
    r"""CREATE TRIGGER `cya_inv_disc_evt_bi` BEFORE INSERT ON `inventory_discrepancy_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='OPENED' AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
    JOIN ledger_transaction t ON t.id=d.source_transaction_id
    WHERE d.id=NEW.discrepancy_id AND t.command_id<>NEW.command_id)) OR
  (NEW.event_type='STATUS_CHANGED' AND r.command_type='INVENTORY_DISCREPANCY_SET_STATUS') OR
  (NEW.event_type='ASSIGNED' AND r.command_type='INVENTORY_DISCREPANCY_ASSIGN') OR
  (NEW.event_type='NOTE_ADDED' AND r.command_type='INVENTORY_DISCREPANCY_NOTE') OR
  (NEW.event_type='CORRECTION_LINKED'
   AND r.command_type='INVENTORY_DISCREPANCY_LINK_CORRECTION')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event receipt attribution mismatch';
END IF;
IF NEW.correction_transaction_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger_transaction t
 WHERE t.id=NEW.correction_transaction_id AND t.corrects_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked correction corrects a transaction';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_discrepancy_event e
 WHERE e.discrepancy_id=NEW.discrepancy_id)
 OR (NEW.sequence = 1) <> (NEW.event_type = 'OPENED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id
 AND d.status=NEW.status AND d.assignee_id <=> NEW.assignee_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event state mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_disc_evt_update` BEFORE UPDATE ON "
        "`inventory_discrepancy_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_inv_disc_evt_delete` BEFORE DELETE ON "
        "`inventory_discrepancy_event` "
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
    _scan.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_scan.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_discrepancy_rows(apps, schema_editor):
    """Refuse to reverse while discrepancy rows or INVENTORY_DISCREPANCY audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("InventoryDiscrepancy", "InventoryDiscrepancyEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse inventory discrepancies while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="INVENTORY_DISCREPANCY").exists():
        raise RuntimeError(
            "cannot remove INVENTORY_DISCREPANCY audit target while audit events refer to it"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0017_discrepancies")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_discrepancy_rows),
    ]
