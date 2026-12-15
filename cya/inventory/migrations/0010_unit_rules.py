"""Packaging units: tenant references, retired-never-edited conversions, a fixed base unit while
packaging units are active, and packaging-unit barcodes (SPEC 10.6 CAT-6, CAT-7, CAT-9;
issue #581; MariaDB 11.8)."""

import importlib

from django.db import migrations

_catalog = importlib.import_module("cya.inventory.migrations.0006_catalog_rules")
_previous = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_reverse = _previous._reverse
_tenant_fk = _previous._tenant_fk
UUID = _previous.UUID

SQL = [
    f"ALTER TABLE `unit_conversion` ADD CONSTRAINT `cya_unit_conversion_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `unit_conversion` ADD CONSTRAINT `cya_unit_conversion_variant_key` "
        "CHECK ((`variant_id` IS NULL AND `variant_key` = '') OR "
        "(`variant_id` IS NOT NULL AND `variant_key` = `variant_id`))"
    ),
    (
        "ALTER TABLE `unit_conversion` ADD CONSTRAINT `cya_unit_conversion_base_unit` "
        "CHECK (`base_unit` regexp '[^[:space:]]')"
    ),
    _tenant_fk("unit_conversion", "item_id", "catalog_item", "cya_unit_conversion_item_org_fk"),
    _tenant_fk(
        "unit_conversion", "variant_id", "catalog_variant", "cya_unit_conversion_variant_org_fk"
    ),
    _tenant_fk(
        "catalog_barcode",
        "unit_conversion_id",
        "unit_conversion",
        "cya_catalog_barcode_unit_org_fk",
    ),
    _tenant_fk(
        "catalog_event", "unit_conversion_id", "unit_conversion", "cya_catalog_evt_unit_org_fk"
    ),
    # A conversion names its item's current base unit and belongs to the item's variant.
    # Every unit rule that reads another table first locks the item row (FOR UPDATE), then reads
    # with a locking read, which sees the latest committed rows rather than the transaction's
    # snapshot. Concurrent direct writes for one item therefore run one after the other, and the
    # later one sees the earlier one's row.
    r"""CREATE TRIGGER `cya_unit_conversion_bi` BEFORE INSERT ON `unit_conversion`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=NEW.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM catalog_item i
 WHERE i.id=NEW.item_id AND BINARY i.base_unit = BINARY NEW.base_unit LOCK IN SHARE MODE;
IF NEW.state <> 'ACTIVE' OR n = 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit base unit mismatch'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit variant mismatch'; END IF;
IF NEW.variant_id IS NOT NULL THEN
 SELECT COUNT(*) INTO n FROM catalog_barcode b JOIN unit_conversion u ON u.id=b.unit_conversion_id
  WHERE b.variant_id=NEW.variant_id AND b.state='ACTIVE' AND u.variant_id IS NULL
  AND u.unit_key=NEW.unit_key LOCK IN SHARE MODE;
 IF n > 0
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit replaces one with barcodes';
 END IF;
END IF;
END""",
    # CAT-7: a conversion is retired, never edited; its barcodes are retired first (CAT-9), so a
    # scan never resolves to a retired unit.
    r"""CREATE TRIGGER `cya_unit_conversion_bu` BEFORE UPDATE ON `unit_conversion`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (NEW.variant_key <=> OLD.variant_key)
 OR NOT (BINARY NEW.unit <=> BINARY OLD.unit) OR NOT (NEW.unit_key <=> OLD.unit_key)
 OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (BINARY NEW.base_unit <=> BINARY OLD.base_unit)
 OR OLD.state <> 'ACTIVE' OR NEW.state <> 'RETIRED'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging units are retired, never edited';
END IF;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=OLD.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM catalog_barcode b
 WHERE b.unit_conversion_id=OLD.id AND b.state='ACTIVE' LOCK IN SHARE MODE;
IF n > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit has active barcodes'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_unit_conversion_bd` BEFORE DELETE ON `unit_conversion` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'"
    ),
    # Conversions are counted in the base unit, so it stays fixed while any is active.
    # The update already holds the item row; the locking read sees committed conversions.
    r"""CREATE TRIGGER `cya_catalog_item_unit_bu` BEFORE UPDATE ON `catalog_item`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
IF NOT (BINARY NEW.base_unit <=> BINARY OLD.base_unit) THEN
 SELECT COUNT(*) INTO n FROM unit_conversion u
  WHERE u.item_id=OLD.id AND u.state='ACTIVE' LOCK IN SHARE MODE;
 IF n > 0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'base unit has active packaging units';
 END IF;
END IF;
END""",
]

# A barcode of a packaging unit names an active unit its item or variant uses: the variant's own,
# or one of the item's that the variant does not replace (CAT-2, CAT-6); the unit it names never
# changes. The unit_conversion insert trigger above keeps a variant from later replacing an item
# unit that its active barcodes name.
(_PREVIOUS_BARCODE_BI,) = [
    sql for sql in _catalog.SQL if sql.startswith("CREATE TRIGGER `cya_catalog_barcode_bi`")
]
(_PREVIOUS_BARCODE_BU,) = [
    sql for sql in _catalog.SQL if sql.startswith("CREATE TRIGGER `cya_catalog_barcode_bu`")
]
# Like the unit triggers, it locks the item row and then uses locking reads (separate statements,
# since a locking clause does not reach a nested subquery).
_BARCODE_UNIT_RULE = r"""IF NEW.unit_conversion_id IS NOT NULL THEN BEGIN
DECLARE n INT DEFAULT 0;
DECLARE replaced INT DEFAULT 0;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=NEW.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM unit_conversion u WHERE u.id=NEW.unit_conversion_id
 AND u.item_id=NEW.item_id AND u.state='ACTIVE'
 AND (u.variant_id <=> NEW.variant_id OR u.variant_id IS NULL) LOCK IN SHARE MODE;
IF NEW.variant_id IS NOT NULL THEN
 SELECT COUNT(*) INTO replaced FROM unit_conversion u JOIN unit_conversion o
  ON o.item_id=u.item_id AND o.active_unit_key=u.unit_key
  WHERE u.id=NEW.unit_conversion_id AND u.variant_id IS NULL AND o.variant_id=NEW.variant_id
  LOCK IN SHARE MODE;
END IF;
IF n = 0 OR replaced > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode packaging unit mismatch'; END IF;
END; END IF;
END"""
BARCODE_BI = _PREVIOUS_BARCODE_BI.removesuffix("END") + _BARCODE_UNIT_RULE
BARCODE_BU = _PREVIOUS_BARCODE_BU.replace(
    "OR NOT (NEW.variant_id <=> OLD.variant_id)",
    "OR NOT (NEW.variant_id <=> OLD.variant_id)\n"
    " OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)",
)
if BARCODE_BI.count("packaging unit mismatch") != 1 or BARCODE_BU == _PREVIOUS_BARCODE_BU:
    raise RuntimeError("catalog barcode trigger rewrite did not apply")
BARCODE_SQL = [
    "DROP TRIGGER `cya_catalog_barcode_bi`",
    BARCODE_BI,
    "DROP TRIGGER `cya_catalog_barcode_bu`",
    BARCODE_BU,
]
BARCODE_REVERSE_SQL = [
    "DROP TRIGGER `cya_catalog_barcode_bi`",
    _PREVIOUS_BARCODE_BI,
    "DROP TRIGGER `cya_catalog_barcode_bu`",
    _PREVIOUS_BARCODE_BU,
]

# The catalog history trigger learns the packaging-unit events: each comes from its command and
# names its unit, which belongs to the event's item and variant. Retiring a unit also retires
# its barcodes, so BARCODE_RETIRED may come from the unit-retire command.
_PREVIOUS_EVENT_TRIGGER = _previous.EVENT_TRIGGER
_UNIT_COMMANDS = (
    " OR\n  (NEW.event_type='UNIT_ADDED' AND r.command_type='CATALOG_UNIT_ADD') OR\n"
    "  (NEW.event_type IN ('UNIT_RETIRED','BARCODE_RETIRED') AND "
    "r.command_type='CATALOG_UNIT_RETIRE')"
)
_UNIT_RULES = r"""IF (NEW.event_type LIKE 'UNIT\_%') <> (NEW.unit_conversion_id IS NOT NULL)
 OR (NEW.event_type LIKE 'UNIT\_%' AND (NEW.barcode_id IS NOT NULL
  OR NEW.supplier_item_id IS NOT NULL))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id AND u.variant_id <=> NEW.variant_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event packaging unit mismatch'; END IF;
"""
EVENT_TRIGGER = _PREVIOUS_EVENT_TRIGGER.replace(
    _catalog._EVENT_COMMAND_SQL + _previous._SOURCE_COMMANDS,
    _catalog._EVENT_COMMAND_SQL + _previous._SOURCE_COMMANDS + _UNIT_COMMANDS,
).replace(
    "IF NEW.variant_id IS NOT NULL AND NOT EXISTS",
    _UNIT_RULES + "IF NEW.variant_id IS NOT NULL AND NOT EXISTS",
)
if (
    EVENT_TRIGGER.count("CATALOG_UNIT_ADD") != 1
    or EVENT_TRIGGER.count("packaging unit mismatch") != 1
):
    raise RuntimeError("catalog event trigger rewrite did not apply")
EVENT_TRIGGER_SQL = ["DROP TRIGGER `cya_catalog_evt_bi`", EVENT_TRIGGER]
EVENT_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_catalog_evt_bi`", _PREVIOUS_EVENT_TRIGGER]


def refuse_reverse_with_unit_rows(apps, schema_editor):
    """Refuse to reverse while packaging units exist: their history would lose its subject."""
    alias = schema_editor.connection.alias
    model = apps.get_model("cya_inventory", "UnitConversion")
    if model._default_manager.using(alias).exists():
        raise RuntimeError(
            "cannot reverse packaging units while unit_conversion holds rows; restore a backup "
            "or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0009_units")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=BARCODE_SQL, reverse_sql=BARCODE_REVERSE_SQL),
        migrations.RunSQL(sql=EVENT_TRIGGER_SQL, reverse_sql=EVENT_TRIGGER_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_unit_rows),
    ]
