"""Tenant references, one agency-wide internal-id namespace, immutable catalog history and the
CATALOG_ITEM audit target (SPEC 10.6 CAT-1 to CAT-5, issue #580; MariaDB 11.8)."""

import importlib
import re

from django.db import migrations

_previous = importlib.import_module("cya.inventory.migrations.0003_audit_storage_location_target")

UUID = "regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"


def _uuid_check(table, column, name, nullable=False):
    test = f"cast(`{column}` as char charset binary) {UUID}"
    if nullable:
        test = f"`{column}` IS NULL OR {test}"
    return f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({test})"


def _tenant_fk(table, column, target, name, target_column="id"):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY (organization_id,{column}) "
        f"REFERENCES `{target}` (organization_id,{target_column}) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


def _shared_namespace_trigger(name, table, other, timing):
    # Lock the agency row first (as the commands do), then use a locking read: a plain read
    # sees the transaction's snapshot and could miss a concurrent writer's committed row.
    return rf"""CREATE TRIGGER `{name}` BEFORE {timing} ON `{table}`
FOR EACH ROW BEGIN
DECLARE held INT DEFAULT 0;
DECLARE clash INT DEFAULT 0;
SELECT 1 INTO held FROM `organization` g WHERE g.id=NEW.organization_id FOR UPDATE;
SELECT COUNT(*) INTO clash FROM `{other}` o WHERE o.organization_id=NEW.organization_id
 AND o.internal_id=NEW.internal_id LOCK IN SHARE MODE;
IF clash > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog internal id already used'; END IF;
END"""


AUDIT_TARGET_CHECK = _previous.AUDIT_TARGET_CHECK.replace(
    "'STORAGE_LOCATION')", "'STORAGE_LOCATION','CATALOG_ITEM')"
)
CREATE_AUDIT_TARGET_GUARD = _previous.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM storage_location l WHERE l.id=NEW.target_id AND "
    "l.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM storage_location l WHERE l.id=NEW.target_id AND "
    "l.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'CATALOG_ITEM' AND NOT EXISTS (\n"
    " SELECT 1 FROM catalog_item c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _previous.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _previous.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("catalog audit target rewrite did not apply")

EVENT_COMMANDS = (
    ("ITEM_CREATED", "CATALOG_ITEM_CREATE"),
    ("ITEM_UPDATED", "CATALOG_ITEM_UPDATE"),
    ("ITEM_DEACTIVATED", "CATALOG_ITEM_SET_ACTIVE"),
    ("ITEM_REACTIVATED", "CATALOG_ITEM_SET_ACTIVE"),
    ("VARIANT_CREATED", "CATALOG_VARIANT_CREATE"),
    ("VARIANT_UPDATED", "CATALOG_VARIANT_UPDATE"),
    ("VARIANT_DEACTIVATED", "CATALOG_VARIANT_SET_ACTIVE"),
    ("VARIANT_REACTIVATED", "CATALOG_VARIANT_SET_ACTIVE"),
    ("BARCODE_ADDED", "CATALOG_BARCODE_ADD"),
    ("BARCODE_RETIRED", "CATALOG_BARCODE_RETIRE"),
)
_EVENT_COMMAND_SQL = " OR\n  ".join(
    f"(NEW.event_type='{event}' AND r.command_type='{command}')"
    for event, command in EVENT_COMMANDS
)

SQL = [
    _uuid_check("catalog_item", "id", "cya_catalog_item_uuid"),
    _uuid_check("catalog_variant", "id", "cya_catalog_variant_uuid"),
    _uuid_check("catalog_barcode", "id", "cya_catalog_barcode_uuid"),
    _uuid_check("catalog_event", "id", "cya_catalog_evt_uuid"),
    (
        "ALTER TABLE `catalog_item` ADD CONSTRAINT `cya_catalog_item_names` CHECK "
        "(json_type(`alternate_names`) = 'ARRAY' and json_length(`alternate_names`) <= 20)"
    ),
    (
        "ALTER TABLE `catalog_variant` ADD CONSTRAINT `cya_catalog_variant_attributes` CHECK "
        "(json_type(`attributes`) = 'OBJECT' and json_length(`attributes`) between 1 and 10)"
    ),
    (
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_snapshot` CHECK "
        "(json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    _tenant_fk("catalog_variant", "item_id", "catalog_item", "cya_catalog_variant_item_org_fk"),
    _tenant_fk("catalog_barcode", "item_id", "catalog_item", "cya_catalog_barcode_item_org_fk"),
    _tenant_fk(
        "catalog_barcode", "variant_id", "catalog_variant", "cya_catalog_barcode_variant_org_fk"
    ),
    _tenant_fk("catalog_event", "item_id", "catalog_item", "cya_catalog_evt_item_org_fk"),
    _tenant_fk("catalog_event", "variant_id", "catalog_variant", "cya_catalog_evt_variant_org_fk"),
    _tenant_fk("catalog_event", "barcode_id", "catalog_barcode", "cya_catalog_evt_barcode_org_fk"),
    _tenant_fk("catalog_event", "actor_user_id", "user", "cya_catalog_evt_actor_org_fk"),
    _tenant_fk("catalog_event", "command_id", "command_receipt", "cya_catalog_evt_command_org_fk"),
    # CAT-2: items and variants share one internal-id namespace in the agency. Commands check
    # it under the agency lock; these triggers refuse any other writer.
    _shared_namespace_trigger(
        "cya_catalog_item_id_bi", "catalog_item", "catalog_variant", "INSERT"
    ),
    _shared_namespace_trigger(
        "cya_catalog_item_id_bu", "catalog_item", "catalog_variant", "UPDATE"
    ),
    _shared_namespace_trigger(
        "cya_catalog_variant_id_bi", "catalog_variant", "catalog_item", "INSERT"
    ),
    _shared_namespace_trigger(
        "cya_catalog_variant_id_bu", "catalog_variant", "catalog_item", "UPDATE"
    ),
    r"""CREATE TRIGGER `cya_catalog_barcode_bi` BEFORE INSERT ON `catalog_barcode`
FOR EACH ROW BEGIN
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode variant mismatch'; END IF;
END""",
    r"""CREATE TRIGGER `cya_catalog_barcode_bu` BEFORE UPDATE ON `catalog_barcode`
FOR EACH ROW BEGIN
IF NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (BINARY NEW.code <=> BINARY OLD.code) OR OLD.state <> 'ACTIVE' OR NEW.state <> 'RETIRED'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode is retired, never edited'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_catalog_barcode_bd` BEFORE DELETE ON `catalog_barcode` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'"
    ),
    (
        "CREATE TRIGGER `cya_catalog_item_bd` BEFORE DELETE ON `catalog_item` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'"
    ),
    (
        "CREATE TRIGGER `cya_catalog_variant_bd` BEFORE DELETE ON `catalog_variant` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'"
    ),
    rf"""CREATE TRIGGER `cya_catalog_evt_bi` BEFORE INSERT ON `catalog_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  {_EVENT_COMMAND_SQL}))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM catalog_event e
 WHERE e.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event sequence mismatch'; END IF;
IF (NEW.event_type LIKE 'VARIANT\_%' AND (NEW.variant_id IS NULL OR NEW.barcode_id IS NOT NULL))
 OR (NEW.event_type LIKE 'BARCODE\_%' AND NEW.barcode_id IS NULL)
 OR (NEW.event_type LIKE 'ITEM\_%' AND (NEW.variant_id IS NOT NULL OR NEW.barcode_id IS NOT NULL))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event variant mismatch'; END IF;
IF NEW.barcode_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_barcode b
 WHERE b.id=NEW.barcode_id AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event barcode mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_catalog_evt_update` BEFORE UPDATE ON `catalog_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_catalog_evt_delete` BEFORE DELETE ON `catalog_event` "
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


def refuse_reverse_with_catalog_rows(apps, schema_editor):
    """Refuse to reverse while catalog rows or CATALOG_ITEM audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("CatalogItem", "CatalogVariant", "CatalogBarcode", "CatalogEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse the catalog while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="CATALOG_ITEM").exists():
        raise RuntimeError("cannot remove CATALOG_ITEM audit target while audit events refer to it")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0005_catalog")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_catalog_rows),
    ]
