"""Tenant references, asset identity rules, acyclic attachment, receipt-attributed asset history
and the PROPERTY_ASSET audit target (SPEC 10.13 PROP-1 to PROP-3, CST-3, issue #611; MariaDB 11.8).
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The latest migration that extends the audit target (INVENTORY_RECEIPT).
_previous = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _previous.AUDIT_TARGET_CHECK.replace(
    "'SCAN_LABEL','INVENTORY_DISCREPANCY','INVENTORY_RECEIPT')",
    "'SCAN_LABEL','INVENTORY_DISCREPANCY','INVENTORY_RECEIPT','PROPERTY_ASSET')",
)
CREATE_AUDIT_TARGET_GUARD = _previous.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_receipt r WHERE r.id=NEW.target_id AND "
    "r.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_receipt r WHERE r.id=NEW.target_id AND "
    "r.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'PROPERTY_ASSET' AND NOT EXISTS (\n"
    " SELECT 1 FROM property_asset a WHERE a.id=NEW.target_id AND "
    "a.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'PROPERTY_ASSET'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'PROPERTY_ASSET'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in ("INVENTORY_DISCREPANCY", "INVENTORY_RECEIPT")
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("property asset audit target rewrite did not apply")

ROLES = (
    "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
    "json_length(`actor_roles_at_time`) <= 6 and "
    'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
    '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
)

# What an asset's identity must satisfy on every write: an individually tracked inventory item
# (PROP-1, INVM-3), held as a variant when the item has variants (CAT-2), and a barcode that the
# catalog does not assign (CAT-9: a code names one record).
ASSET_IDENTITY = """IF NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='INDIVIDUAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item is not individually tracked';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset variant is not of its item'; END IF;
IF NEW.variant_id IS NULL AND EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset of an item with variants needs one';
END IF;
IF NEW.barcode IS NOT NULL AND EXISTS (SELECT 1 FROM catalog_barcode b
 WHERE b.organization_id=NEW.organization_id AND b.active_code=NEW.barcode)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset barcode is a catalog barcode'; END IF;"""

# The command that writes each kind of asset event.
EVENT_COMMANDS = (
    ("CREATED", "PROPERTY_ASSET_CREATE"),
    ("UPDATED", "PROPERTY_ASSET_UPDATE"),
    ("MOVED", "PROPERTY_ASSET_MOVE"),
    ("CUSTODY_CHANGED", "PROPERTY_ASSET_CUSTODY"),
    ("RESPONSIBILITY_CHANGED", "PROPERTY_ASSET_RESPONSIBILITY"),
    ("REHOMED", "PROPERTY_ASSET_REHOME"),
    ("ATTACHED", "PROPERTY_ASSET_ATTACH"),
    ("DETACHED", "PROPERTY_ASSET_ATTACH"),
    ("STATUS_CHANGED", "PROPERTY_ASSET_STATUS"),
    ("COST_CORRECTED", "PROPERTY_ASSET_COST_CORRECT"),
)
EVENT_ATTRIBUTION = " OR\n".join(
    f"  (NEW.event_type='{event}' AND r.command_type='{command}')"
    for event, command in EVENT_COMMANDS
)


def _json(source, path):
    return f"json_extract({source},'{path}')"


def _text(source, path, value):
    j = _json(source, path)
    return f"IFNULL(json_type({j})='STRING' AND BINARY json_unquote({j}) = BINARY {value}, FALSE)"


def _maybe_text(source, path, value):
    j = _json(source, path)
    return (
        f"IFNULL(IF({value} IS NULL, json_type({j})='NULL', json_type({j})='STRING'"
        f" AND BINARY json_unquote({j}) = BINARY {value}), FALSE)"
    )


# PROP-2, AUD-1: every change to an asset is bound to its event. A command that changes an asset
# writes the event first, recording the row as the change leaves it at the next revision, then
# updates the row; the create command inserts the row (at revision 1) and then its CREATED event.
# ``cya_property_asset_evt_bi`` binds each event to the live row, and ``cya_property_asset_bu``
# lets the row change only to the asset's latest event, at the next revision.

# The snapshot keeps the asset's identity and descriptive fields (``cya.inventory.property.
# snapshot``): these ten keys and no others, never the cost.
IDENTITY_KEYS = (("$.item_id", "item_id", _text), ("$.variant_id", "variant_id", _maybe_text))
DESCRIPTIVE_KEYS = (
    ("$.asset_tag", "asset_tag", _text),
    ("$.serial_number", "serial_number", _text),
    ("$.make", "make", _text),
    ("$.model_name", "model_name", _text),
    ("$.barcode", "barcode", _maybe_text),
    ("$.acquired_on", None, _maybe_text),
    ("$.condition", "`condition`", _text),
)


def _keys(doc, row, keys):
    return [
        check(
            doc,
            path,
            f"DATE_FORMAT({row}acquired_on,'%Y-%m-%d')" if column is None else row + column,
        )
        for path, column, check in keys
    ]


def _revision_is(doc, value):
    j = _json(doc, "$.revision")
    return f"IFNULL(json_type({j})='INTEGER' AND {j} = {value}, FALSE)"


def _snapshot_is(doc, row, revision):
    """True when the snapshot ``doc`` is exactly the asset ``row`` (an alias with its dot, or
    ``NEW.``) at ``revision``."""
    return "\n AND ".join(
        [
            f"IFNULL(json_length({doc}) = 10, FALSE)",
            *_keys(doc, row, IDENTITY_KEYS),
            *_keys(doc, row, DESCRIPTIVE_KEYS),
            _revision_is(doc, revision),
        ]
    )


# The event's columns repeat the asset's place, people, status and cost; each kind of change may
# change only its own column (an UPDATED event only the descriptive snapshot keys).
COLUMN_KINDS = (
    ("status", ("STATUS_CHANGED",)),
    ("home_location_id", ("REHOMED",)),
    ("location_id", ("MOVED",)),
    ("custodian_id", ("CUSTODY_CHANGED",)),
    ("responsible_id", ("RESPONSIBILITY_CHANGED",)),
    ("parent_id", ("ATTACHED", "DETACHED")),
    ("acquisition_cost", ("COST_CORRECTED",)),
)


def _columns_are(event, row):
    return "\n AND ".join(f"{event}{column} <=> {row}{column}" for column, _kinds in COLUMN_KINDS)


def _kept_columns(event, row):
    return "\n AND ".join(
        f"(NEW.event_type IN ({', '.join(repr(k) for k in kinds)})"
        f" OR {event}{column} <=> {row}{column})"
        for column, kinds in COLUMN_KINDS
    )


# A non-CREATED event: the next revision of the live row ``a``, its identity unchanged, and only
# what its kind changes changed.
CHANGE_MATCH = "\n AND ".join(
    [
        "IFNULL(json_length(NEW.snapshot) = 10, FALSE)",
        *_keys("NEW.snapshot", "a.", IDENTITY_KEYS),
        _revision_is("NEW.snapshot", "a.revision + 1"),
        "(NEW.event_type='UPDATED' OR ("
        + "\n AND ".join(_keys("NEW.snapshot", "a.", DESCRIPTIVE_KEYS))
        + "))",
        "(NEW.event_type<>'UPDATED' OR ("
        + "\n AND ".join(
            f"IFNULL(json_type({_json('NEW.snapshot', path)}) IN ({types}), FALSE)"
            for path, types in (
                ("$.asset_tag", "'STRING'"),
                ("$.serial_number", "'STRING'"),
                ("$.make", "'STRING'"),
                ("$.model_name", "'STRING'"),
                ("$.barcode", "'STRING','NULL'"),
                ("$.acquired_on", "'STRING','NULL'"),
                ("$.condition", "'STRING'"),
            )
        )
        + "))",
        _kept_columns("NEW.", "a."),
        # An attachment attaches (to a parent it did not have) and a detachment detaches.
        "(NEW.event_type<>'ATTACHED'"
        " OR (NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> a.parent_id)))",
        "(NEW.event_type<>'DETACHED' OR (NEW.parent_id IS NULL AND a.parent_id IS NOT NULL))",
        # ... to the parent its command names (the attach command's receipt names it, or null).
        "(NEW.event_type NOT IN ('ATTACHED','DETACHED') OR EXISTS (SELECT 1 FROM command_receipt"
        " r WHERE r.id=NEW.command_id AND "
        + _maybe_text("r.response_body", "$.parent_id", "NEW.parent_id")
        + "))",
    ]
)
# The command that wrote the event was a command on this asset (its receipt names it).
RECEIPT_TARGET = _text("r.response_body", "$.asset_id", "NEW.asset_id")


SQL = [
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{short}_uuid` CHECK "
        f"(cast(`id` as char charset binary) {UUID})"
        for table, short in (
            ("property_asset", "property_asset"),
            ("property_asset_event", "property_asset_evt"),
        )
    ),
    (
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_snapshot` "
        "CHECK (json_type(`snapshot`) = 'OBJECT')"
    ),
    f"ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_roles` CHECK "
    f"{ROLES}",
    (
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT "
        "`cya_property_asset_evt_custom_roles` CHECK "
        "(json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk("property_asset", "item_id", "catalog_item", "cya_property_asset_item_org_fk"),
    _tenant_fk(
        "property_asset", "variant_id", "catalog_variant", "cya_property_asset_variant_org_fk"
    ),
    _tenant_fk(
        "property_asset", "home_location_id", "storage_location", "cya_property_asset_home_org_fk"
    ),
    _tenant_fk(
        "property_asset", "location_id", "storage_location", "cya_property_asset_location_org_fk"
    ),
    _tenant_fk(
        "property_asset", "custodian_id", "recipient", "cya_property_asset_custodian_org_fk"
    ),
    _tenant_fk(
        "property_asset", "responsible_id", "recipient", "cya_property_asset_responsible_org_fk"
    ),
    _tenant_fk("property_asset", "parent_id", "property_asset", "cya_property_asset_parent_org_fk"),
    _tenant_fk(
        "property_asset_event", "asset_id", "property_asset", "cya_property_asset_evt_asset_org_fk"
    ),
    _tenant_fk(
        "property_asset_event", "actor_user_id", "user", "cya_property_asset_evt_actor_org_fk"
    ),
    _tenant_fk(
        "property_asset_event",
        "command_id",
        "command_receipt",
        "cya_property_asset_evt_command_org_fk",
    ),
    _tenant_fk(
        "property_asset_event",
        "home_location_id",
        "storage_location",
        "cya_property_asset_evt_home_org_fk",
    ),
    _tenant_fk(
        "property_asset_event",
        "location_id",
        "storage_location",
        "cya_property_asset_evt_location_org_fk",
    ),
    _tenant_fk(
        "property_asset_event", "custodian_id", "recipient", "cya_property_asset_evt_cust_org_fk"
    ),
    _tenant_fk(
        "property_asset_event", "responsible_id", "recipient", "cya_property_asset_evt_resp_org_fk"
    ),
    _tenant_fk(
        "property_asset_event",
        "parent_id",
        "property_asset",
        "cya_property_asset_evt_parent_org_fk",
    ),
    # A new asset needs the receipt of its create command (run_command appends it, in the same
    # transaction, before the command inserts the row; a refused command rolls both back, and the
    # id is the primary key, so a receipt admits one row).
    rf"""CREATE TRIGGER `cya_property_asset_bi` BEFORE INSERT ON `property_asset`
FOR EACH ROW BEGIN
IF NEW.revision <> 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'new asset revision is 1'; END IF;
{ASSET_IDENTITY}
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='PROPERTY_ASSET_CREATE' AND {_text("r.response_body", "$.asset_id", "NEW.id")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new asset needs its create command'; END IF;
END""",
    # The item and variant are the asset's identity and never change (PROP-1, PROP-3); every
    # change is the next revision and exactly the asset's latest event (PROP-2); an attachment
    # never makes an asset part of itself (PROP-3).
    rf"""CREATE TRIGGER `cya_property_asset_bu` BEFORE UPDATE ON `property_asset`
FOR EACH ROW BEGIN
DECLARE ancestor CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;
DECLARE depth INT DEFAULT 0;
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item and variant are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset revision mismatch'; END IF;
{ASSET_IDENTITY}
IF NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> OLD.parent_id) THEN
 SET ancestor = NEW.parent_id;
 WHILE ancestor IS NOT NULL DO
  IF ancestor = NEW.id
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment would contain itself';
  END IF;
  SET depth = depth + 1;
  IF depth > 10000
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment chain too deep'; END IF;
  SET ancestor = (SELECT p.parent_id FROM property_asset p WHERE p.id=ancestor);
 END WHILE;
END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset_event e WHERE e.asset_id=NEW.id
 AND e.organization_id=NEW.organization_id
 AND e.sequence=(SELECT MAX(m.sequence) FROM property_asset_event m WHERE m.asset_id=NEW.id)
 AND {_columns_are("e.", "NEW.")}
 AND {_snapshot_is("e.snapshot", "NEW.", "NEW.revision")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset change needs its event'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_property_asset_bd` BEFORE DELETE ON `property_asset` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assets are never deleted'"
    ),
    # Each event comes from its command, for this asset, and is the asset's next. A CREATED event
    # repeats the row as inserted; any other is the row at its next revision (updated just after,
    # under cya_property_asset_bu), changes only what its kind changes, and follows an event the
    # row already took, so snapshot revisions run without gaps. A cost correction, and issuing
    # permanently or undoing it, has a reason.
    rf"""CREATE TRIGGER `cya_property_asset_evt_bi` BEFORE INSERT ON `property_asset_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND {RECEIPT_TARGET} AND (
{EVENT_ATTRIBUTION}))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_asset_event e
 WHERE e.asset_id=NEW.asset_id) OR (NEW.event_type='CREATED') <> (NEW.sequence=1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event sequence mismatch'; END IF;
SELECT a.revision INTO live_revision FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM property_asset_event e
 WHERE e.asset_id=NEW.asset_id AND e.sequence=NEW.sequence-1
 AND NOT {_revision_is("e.snapshot", "live_revision")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset has an event it never took'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id
 AND a.organization_id=NEW.organization_id AND IF(NEW.event_type='CREATED',
 {_columns_are("NEW.", "a.")}
 AND {_snapshot_is("NEW.snapshot", "a.", "a.revision")},
 {CHANGE_MATCH}))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event does not match the asset'; END IF;
IF NEW.reason NOT REGEXP '[^[:space:]]' AND (NEW.event_type='COST_CORRECTED'
 OR (NEW.event_type='STATUS_CHANGED' AND (NEW.status='PERMANENTLY_ISSUED'
  OR (SELECT e.status FROM property_asset_event e WHERE e.asset_id=NEW.asset_id
   ORDER BY e.sequence DESC LIMIT 1)='PERMANENTLY_ISSUED')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event needs a reason'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_property_asset_evt_update` BEFORE UPDATE ON `property_asset_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_property_asset_evt_delete` BEFORE DELETE ON `property_asset_event` "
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
    _previous.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_previous.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_property_rows(apps, schema_editor):
    """Refuse to reverse while asset rows or PROPERTY_ASSET audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("PropertyAsset", "PropertyAssetEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse accountable property while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="PROPERTY_ASSET").exists():
        raise RuntimeError(
            "cannot remove PROPERTY_ASSET audit target while audit events refer to it"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0024_property")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_property_rows),
    ]
