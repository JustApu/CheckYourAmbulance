"""Tenant references, one label per target, receipt attribution, append-only labels and the
SCAN_LABEL audit target (SPEC 10.6 CAT-9, issue #583; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_ledger = importlib.import_module("cya.inventory.migrations.0014_ledger_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _ledger.AUDIT_TARGET_CHECK.replace(
    "'RECIPIENT','LEDGER_TRANSACTION')", "'RECIPIENT','LEDGER_TRANSACTION','SCAN_LABEL')"
)
CREATE_AUDIT_TARGET_GUARD = _ledger.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'SCAN_LABEL' AND NOT EXISTS (\n"
    " SELECT 1 FROM scan_label l WHERE l.id=NEW.target_id AND "
    "l.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _ledger.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _ledger.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("scan label audit target rewrite did not apply")

# The identity cya.inventory.scanning.target_key hashes, in the same order.
TARGET_KEY = (
    "SHA2(CONCAT_WS('|', NEW.kind, COALESCE(NEW.item_id,''), COALESCE(NEW.variant_id,''), "
    "COALESCE(NEW.unit_conversion_id,''), COALESCE(NEW.location_id,''), "
    "COALESCE(DATE_FORMAT(NEW.expiry,'%Y-%m-%d'),''), CONVERT(NEW.lot USING utf8mb4)), 256)"
)

SQL = [
    f"ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_custom_roles` CHECK "
        "(json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk("scan_label", "item_id", "catalog_item", "cya_scan_label_item_org_fk"),
    _tenant_fk("scan_label", "variant_id", "catalog_variant", "cya_scan_label_variant_org_fk"),
    _tenant_fk("scan_label", "unit_conversion_id", "unit_conversion", "cya_scan_label_unit_org_fk"),
    _tenant_fk("scan_label", "location_id", "storage_location", "cya_scan_label_location_org_fk"),
    _tenant_fk("scan_label", "command_id", "command_receipt", "cya_scan_label_command_org_fk"),
    _tenant_fk("scan_label", "actor_user_id", "user", "cya_scan_label_actor_org_fk"),
    # CAT-9: a label is issued by its command, once per target, names a consistent target, and
    # never takes a code the catalog assigns.
    rf"""CREATE TRIGGER `cya_scan_label_bi` BEFORE INSERT ON `scan_label`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SCAN_LABEL_ISSUE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label receipt attribution mismatch';
END IF;
IF NOT (NEW.target_key <=> {TARGET_KEY})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label target key mismatch'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label unit is not of its target';
END IF;
IF EXISTS (SELECT 1 FROM catalog_barcode b WHERE b.organization_id=NEW.organization_id
 AND b.code=NEW.code)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label code is a catalog barcode';
END IF;
END""",
    (
        "CREATE TRIGGER `cya_scan_label_update` BEFORE UPDATE ON `scan_label` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_scan_label_delete` BEFORE DELETE ON `scan_label` "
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
    _ledger.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_ledger.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_label_rows(apps, schema_editor):
    """Refuse to reverse while labels or SCAN_LABEL audit targets exist."""
    alias = schema_editor.connection.alias
    if apps.get_model("cya_inventory", "ScanLabel")._default_manager.using(alias).exists():
        raise RuntimeError(
            "cannot reverse scan labels while scan_label holds rows; restore a backup or "
            "rebuild the database instead"
        )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="SCAN_LABEL").exists():
        raise RuntimeError("cannot remove SCAN_LABEL audit target while audit events refer to it")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0015_scan_labels")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_label_rows),
    ]
