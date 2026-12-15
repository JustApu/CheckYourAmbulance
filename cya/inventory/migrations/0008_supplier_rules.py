"""Tenant references, immutable supplier history, no deletion and the SUPPLIER audit target
(SPEC 10.6 CAT-8, issue #582; MariaDB 11.8)."""

import importlib
import re

from django.db import migrations

_previous = importlib.import_module("cya.inventory.migrations.0006_catalog_rules")

UUID = "regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"

AUDIT_TARGET_CHECK = _previous.AUDIT_TARGET_CHECK.replace(
    "'CATALOG_ITEM')", "'CATALOG_ITEM','SUPPLIER')"
)
CREATE_AUDIT_TARGET_GUARD = _previous.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM catalog_item c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM catalog_item c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'SUPPLIER' AND NOT EXISTS (\n"
    " SELECT 1 FROM supplier s WHERE s.id=NEW.target_id AND "
    "s.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _previous.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _previous.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("supplier audit target rewrite did not apply")


def _tenant_fk(table, column, target, name):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY (organization_id,{column}) "
        f"REFERENCES `{target}` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


SQL = [
    f"ALTER TABLE `supplier` ADD CONSTRAINT `cya_supplier_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_snapshot` CHECK "
        "(json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    _tenant_fk("supplier_event", "supplier_id", "supplier", "cya_supplier_evt_supplier_org_fk"),
    _tenant_fk("supplier_event", "actor_user_id", "user", "cya_supplier_evt_actor_org_fk"),
    _tenant_fk(
        "supplier_event", "command_id", "command_receipt", "cya_supplier_evt_command_org_fk"
    ),
    f"ALTER TABLE `catalog_supplier_item` ADD CONSTRAINT `cya_catalog_source_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `catalog_supplier_item` ADD CONSTRAINT `cya_catalog_source_variant_key` "
        "CHECK ((`variant_id` IS NULL AND `variant_key` = '') OR "
        "(`variant_id` IS NOT NULL AND `variant_key` = `variant_id`))"
    ),
    _tenant_fk(
        "catalog_supplier_item", "item_id", "catalog_item", "cya_catalog_source_item_org_fk"
    ),
    _tenant_fk(
        "catalog_supplier_item",
        "variant_id",
        "catalog_variant",
        "cya_catalog_source_variant_org_fk",
    ),
    _tenant_fk(
        "catalog_supplier_item", "supplier_id", "supplier", "cya_catalog_source_supplier_org_fk"
    ),
    _tenant_fk(
        "catalog_event",
        "supplier_item_id",
        "catalog_supplier_item",
        "cya_catalog_evt_source_org_fk",
    ),
    # A link names an active supplier (CAT-8); the share lock serializes with a deactivation.
    r"""CREATE TRIGGER `cya_catalog_source_bi` BEFORE INSERT ON `catalog_supplier_item`
FOR EACH ROW BEGIN
DECLARE supplier_active BOOL DEFAULT NULL;
SELECT s.active INTO supplier_active FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id LOCK IN SHARE MODE;
IF supplier_active IS NULL OR NOT supplier_active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item needs an active supplier'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item variant mismatch'; END IF;
END""",
    r"""CREATE TRIGGER `cya_catalog_source_bu` BEFORE UPDATE ON `catalog_supplier_item`
FOR EACH ROW BEGIN
DECLARE supplier_active BOOL DEFAULT NULL;
IF NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.variant_key <=> OLD.variant_key) OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item subject is fixed'; END IF;
IF NEW.active AND NOT OLD.active THEN
 SELECT s.active INTO supplier_active FROM supplier s WHERE s.id=NEW.supplier_id LOCK IN SHARE MODE;
 IF supplier_active IS NULL OR NOT supplier_active
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item needs an active supplier'; END IF;
END IF;
END""",
    (
        "CREATE TRIGGER `cya_catalog_source_bd` BEFORE DELETE ON `catalog_supplier_item` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier items are never deleted'"
    ),
    (
        "CREATE TRIGGER `cya_supplier_bd` BEFORE DELETE ON `supplier` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suppliers are never deleted'"
    ),
    r"""CREATE TRIGGER `cya_supplier_evt_bi` BEFORE INSERT ON `supplier_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='SUPPLIER_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='SUPPLIER_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='SUPPLIER_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM supplier_event e
 WHERE e.supplier_id=NEW.supplier_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event sequence mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_supplier_evt_update` BEFORE UPDATE ON `supplier_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_supplier_evt_delete` BEFORE DELETE ON `supplier_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
]


def _reverse(sql):
    """The statement that removes what ``sql`` adds, so the migration unapplies cleanly."""
    match = re.match(r"ALTER TABLE (`\w+`) ADD CONSTRAINT (`\w+`) (FOREIGN KEY|CHECK)", sql)
    if match:
        table, name, kind = match.groups()
        drop = "FOREIGN KEY" if kind == "FOREIGN KEY" else "CONSTRAINT"
        return f"ALTER TABLE {table} DROP {drop} {name}"
    match = re.match(r"CREATE TRIGGER (`\w+`)", sql)
    if match:
        return f"DROP TRIGGER IF EXISTS {match.group(1)}"
    raise RuntimeError(f"no reverse for migration statement: {sql[:60]}")


# The catalog history trigger learns the supplier-item events (CAT-8): each comes from its
# command, names its link, and the link belongs to the event's item and variant.
(_PREVIOUS_EVENT_TRIGGER,) = [
    sql for sql in _previous.SQL if sql.startswith("CREATE TRIGGER `cya_catalog_evt_bi`")
]
_SOURCE_COMMANDS = (
    " OR\n  (NEW.event_type='SOURCE_ADDED' AND r.command_type='CATALOG_SOURCE_ADD') OR\n"
    "  (NEW.event_type='SOURCE_UPDATED' AND r.command_type='CATALOG_SOURCE_UPDATE') OR\n"
    "  (NEW.event_type IN ('SOURCE_DEACTIVATED','SOURCE_REACTIVATED') AND "
    "r.command_type='CATALOG_SOURCE_SET_ACTIVE')"
)
_SOURCE_RULES = r"""IF (NEW.event_type LIKE 'SOURCE\_%') <> (NEW.supplier_item_id IS NOT NULL)
 OR (NEW.event_type LIKE 'SOURCE\_%' AND NEW.barcode_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;
IF NEW.supplier_item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_supplier_item s
 WHERE s.id=NEW.supplier_item_id AND s.item_id=NEW.item_id AND s.variant_id <=> NEW.variant_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event supplier item mismatch'; END IF;
"""
EVENT_TRIGGER = _PREVIOUS_EVENT_TRIGGER.replace(
    _previous._EVENT_COMMAND_SQL, _previous._EVENT_COMMAND_SQL + _SOURCE_COMMANDS
).replace(
    "IF NEW.variant_id IS NOT NULL AND NOT EXISTS",
    _SOURCE_RULES + "IF NEW.variant_id IS NOT NULL AND NOT EXISTS",
)
if (
    EVENT_TRIGGER.count("CATALOG_SOURCE_ADD") != 1
    or EVENT_TRIGGER.count("supplier item mismatch") != 1
):
    raise RuntimeError("catalog event trigger rewrite did not apply")
EVENT_TRIGGER_SQL = ["DROP TRIGGER `cya_catalog_evt_bi`", EVENT_TRIGGER]
EVENT_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_catalog_evt_bi`", _PREVIOUS_EVENT_TRIGGER]

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _previous.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_previous.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_supplier_rows(apps, schema_editor):
    """Refuse to reverse while supplier rows or SUPPLIER audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("Supplier", "SupplierEvent", "CatalogSupplierItem"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse the supplier directory while {model._meta.db_table} holds "
                "rows; restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="SUPPLIER").exists():
        raise RuntimeError("cannot remove SUPPLIER audit target while audit events refer to it")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0007_suppliers")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        migrations.RunSQL(sql=EVENT_TRIGGER_SQL, reverse_sql=EVENT_TRIGGER_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_supplier_rows),
    ]
