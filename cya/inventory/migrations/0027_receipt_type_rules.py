"""Tenant references, no deletion, the append-only receipt-type history, the receipt triggers on
``receipt_type_id`` and the RECEIPT_TYPE audit target (SPEC 10.8 MOV-1, AUD-1, AC-50 item 8;
issue #668; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The receipt triggers and the audit target check and guard as the latest migration left them.
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
_types = importlib.import_module("cya.inventory.migrations.0026_receipt_types")
# The audit target list and guard as 0025_property_rules (#611) left them.
_audit = importlib.import_module("cya.inventory.migrations.0025_property_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID


def _rewrite(sql, replacements):
    """``sql`` with each (old, new) applied; each old text must occur exactly once."""
    for old, new in replacements:
        if sql.count(old) != 1:
            raise RuntimeError(f"receipt trigger rewrite did not apply: {old[:60]!r}")
        sql = sql.replace(old, new)
    return sql


AUDIT_TARGET_CHECK = _rewrite(
    _audit.AUDIT_TARGET_CHECK,
    [("'PROPERTY_ASSET')", "'PROPERTY_ASSET','RECEIPT_TYPE')")],
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _audit.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            " SELECT 1 FROM property_asset a WHERE a.id=NEW.target_id AND "
            "a.organization_id=NEW.organization_id)) THEN",
            " SELECT 1 FROM property_asset a WHERE a.id=NEW.target_id AND "
            "a.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'RECEIPT_TYPE' AND NOT EXISTS (\n"
            " SELECT 1 FROM receipt_type t WHERE t.id=NEW.target_id AND "
            "t.organization_id=NEW.organization_id)) THEN",
        )
    ],
)

# MOV-1: a new receipt takes an active type of its agency; a draft may keep its type after the
# type is deactivated, and may be posted with it, but a changed type must be active. The share
# lock serializes with a deactivation (as cya_catalog_source_bi does for suppliers).
_TYPE_ACTIVE_ON_INSERT = r"""SELECT t.active INTO type_active FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id LOCK IN SHARE MODE;
IF type_active IS NULL OR NOT type_active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new receipt needs an active receipt type';
END IF;
END"""
_TYPE_ACTIVE_ON_CHANGE = r"""IF NOT (NEW.receipt_type_id <=> OLD.receipt_type_id) THEN
 SELECT t.active INTO type_active FROM receipt_type t
  WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id LOCK IN SHARE MODE;
 IF type_active IS NULL OR NOT type_active
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a changed receipt type must be active';
 END IF;
END IF;
END"""
RECEIPT_INSERT_TRIGGER = _rewrite(
    _types.OLD_TRIGGER_SQL["cya_inv_receipt_bi"],
    [
        (
            "FOR EACH ROW BEGIN\n",
            "FOR EACH ROW BEGIN\nDECLARE type_active BOOL DEFAULT NULL;\n",
        ),
        ("END IF;\nEND", "END IF;\n" + _TYPE_ACTIVE_ON_INSERT),
    ],
)
RECEIPT_UPDATE_TRIGGER = _rewrite(
    _types.OLD_TRIGGER_SQL["cya_inv_receipt_bu"],
    [
        (
            "FOR EACH ROW BEGIN\n",
            "FOR EACH ROW BEGIN\nDECLARE type_active BOOL DEFAULT NULL;\n",
        ),
        (
            "OR NOT (NEW.receipt_type <=> OLD.receipt_type)",
            "OR NOT (NEW.receipt_type_id <=> OLD.receipt_type_id)",
        ),
        ("END IF;\nEND", "END IF;\n" + _TYPE_ACTIVE_ON_CHANGE),
    ],
)
# AUD-1: the event snapshot's ``receipt_type`` is the type's id, bound to the live column.
RECEIPT_EVENT_TRIGGER = _rewrite(
    _types.OLD_TRIGGER_SQL["cya_inv_receipt_evt_bi"],
    [("= BINARY h.receipt_type, FALSE)", "= BINARY h.receipt_type_id, FALSE)")],
)
if any(
    "h.receipt_type," in sql or "OLD.receipt_type)" in sql
    for sql in (RECEIPT_INSERT_TRIGGER, RECEIPT_UPDATE_TRIGGER, RECEIPT_EVENT_TRIGGER)
):
    raise RuntimeError("a receipt trigger still reads the old receipt_type column")


# MOV-1, AUD-1: every change to a type is bound to its event. The update and set-active commands
# write the event first, its snapshot (name, sort_order, active, revision) describing the row after
# the change, then update the row; the create command inserts the row (at revision 1) and then its
# CREATED event. ``cya_receipt_type_evt_bi`` binds the snapshot to the live row, and
# ``cya_receipt_type_bu`` lets a row change only to the snapshot of its type's latest event, at the
# next revision. Seeding inserts rows without events; a seeded row's first change is event 1.
def _snapshot_text(doc, path, value):
    j = f"json_extract({doc},'{path}')"
    return f"IFNULL(json_type({j})='STRING' AND BINARY json_unquote({j}) = BINARY {value}, FALSE)"


def _snapshot_integer(doc, path, value):
    j = f"json_extract({doc},'{path}')"
    return f"IFNULL(json_type({j})='INTEGER' AND {j} = {value}, FALSE)"


def _snapshot_boolean(doc, path, value):
    j = f"json_extract({doc},'{path}')"
    # JSON true/false come back as the text 'true'/'false'; compared as bytes, as _snapshot_text.
    return (
        f"IFNULL(json_type({j})='BOOLEAN'"
        f" AND BINARY json_unquote({j}) = BINARY IF({value},'true','false'), FALSE)"
    )


def _snapshot_is(doc, *, name, sort_order, active, revision):
    """SQL that is true when the snapshot ``doc`` holds exactly these four values."""
    return " AND ".join(
        [
            f"IFNULL(json_length({doc}) = 4, FALSE)",
            _snapshot_text(doc, "$.name", name),
            _snapshot_integer(doc, "$.sort_order", sort_order),
            _snapshot_boolean(doc, "$.active", active),
            _snapshot_integer(doc, "$.revision", revision),
        ]
    )


# MOV-1: a type is inserted only by its create command or by seeding. An agency-added row (no
# seed_key) needs the receipt of the RECEIPT_TYPE_CREATE command whose response names its id
# (run_command appends the receipt, in the same transaction, before the command inserts the row;
# a refused command rolls both back, and the id is the primary key, so a receipt admits one row),
# and starts active at revision 1. A seeded row
# (seeding writes no command) must be exactly its key's default, as 0024 froze them in SEEDS;
# the unique (organization, seed_key) allows one per agency.
_SEEDED_DEFAULT = " OR ".join(
    f"(BINARY NEW.seed_key = BINARY '{seed_key}' AND BINARY NEW.name = BINARY '{name}'"
    f" AND BINARY NEW.name_key = BINARY '{key}' AND NEW.sort_order = {sort_order})"
    for seed_key, name, key, sort_order in _types.SEEDS
)
TYPE_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_receipt_type_bi` BEFORE INSERT ON `receipt_type`
FOR EACH ROW BEGIN
IF NEW.seed_key IS NULL THEN
 IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
  AND r.command_type='RECEIPT_TYPE_CREATE'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_type_id'))=NEW.id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new receipt type needs its create command';
 END IF;
ELSEIF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT ({_SEEDED_DEFAULT})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a seeded receipt type must be its default';
END IF;
END"""

TYPE_UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_receipt_type_bu` BEFORE UPDATE ON `receipt_type`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (BINARY NEW.seed_key <=> BINARY OLD.seed_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name) OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.sort_order <=> OLD.sort_order) OR NOT (NEW.active <=> OLD.active)
 OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (SELECT 1 FROM receipt_type_event e
  WHERE e.receipt_type_id=NEW.id AND e.organization_id=NEW.organization_id
  AND e.sequence=(SELECT MAX(m.sequence) FROM receipt_type_event m WHERE m.receipt_type_id=NEW.id)
  AND {
    _snapshot_is(
        "e.snapshot",
        name="NEW.name",
        sort_order="NEW.sort_order",
        active="NEW.active",
        revision="NEW.revision",
    )
})
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type change needs its event'; END IF;
END IF;
END"""

# AUD-1: the history is append-only; each event comes from the command that changed its type (the
# command's response names the type), in sequence, and only a type's first event may be CREATED.
# A CREATED snapshot equals the live row (inserted just before); any other snapshot is the row at
# its next revision (updated just after, under cya_receipt_type_bu), keeps what its kind does not
# change, and follows an event the row already took, so snapshot revisions run without gaps.
TYPE_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_receipt_type_evt_bi` BEFORE INSERT ON `receipt_type_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_type_id'))=NEW.receipt_type_id AND (
  (NEW.event_type='CREATED' AND r.command_type='RECEIPT_TYPE_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='RECEIPT_TYPE_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='RECEIPT_TYPE_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM receipt_type_event e
 WHERE e.receipt_type_id=NEW.receipt_type_id)
 OR (NEW.event_type = 'CREATED' AND NEW.sequence <> 1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event sequence mismatch'; END IF;
SELECT t.revision INTO live_revision FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM receipt_type_event e
 WHERE e.receipt_type_id=NEW.receipt_type_id AND e.sequence=NEW.sequence-1
 AND NOT {_snapshot_integer("e.snapshot", "$.revision", "live_revision")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN {
    _snapshot_is(
        "NEW.snapshot",
        name="t.name",
        sort_order="t.sort_order",
        active="t.active",
        revision="t.revision",
    )
}
 WHEN 'UPDATED' THEN IFNULL(json_length(NEW.snapshot) = 4, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER', FALSE)
  AND {_snapshot_boolean("NEW.snapshot", "$.active", "t.active")}
  AND {_snapshot_integer("NEW.snapshot", "$.revision", "t.revision + 1")}
 WHEN 'DEACTIVATED' THEN t.active AND {
    _snapshot_is(
        "NEW.snapshot",
        name="t.name",
        sort_order="t.sort_order",
        active="FALSE",
        revision="t.revision + 1",
    )
}
 WHEN 'REACTIVATED' THEN NOT t.active AND {
    _snapshot_is(
        "NEW.snapshot",
        name="t.name",
        sort_order="t.sort_order",
        active="TRUE",
        revision="t.revision + 1",
    )
}
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event snapshot mismatch'; END IF;
END"""


SQL = [
    f"ALTER TABLE `receipt_type` ADD CONSTRAINT `cya_receipt_type_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_snapshot` CHECK "
        "(json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk(
        "receipt_type_event",
        "receipt_type_id",
        "receipt_type",
        "cya_receipt_type_evt_type_org_fk",
    ),
    _tenant_fk("receipt_type_event", "actor_user_id", "user", "cya_receipt_type_evt_actor_org_fk"),
    _tenant_fk(
        "receipt_type_event",
        "command_id",
        "command_receipt",
        "cya_receipt_type_evt_command_org_fk",
    ),
    # A receipt names a type of its own agency (MOV-1: a type of another agency is never used).
    _tenant_fk(
        "inventory_receipt", "receipt_type_id", "receipt_type", "cya_inv_receipt_type_org_fk"
    ),
    # A type is inserted by its create command or as its seeded default; it is deactivated,
    # never deleted, a seeded row stays the seeded row, and every other change is bound to the
    # type's latest event.
    TYPE_INSERT_TRIGGER,
    (
        "CREATE TRIGGER `cya_receipt_type_bd` BEFORE DELETE ON `receipt_type` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt types are never deleted'"
    ),
    TYPE_UPDATE_TRIGGER,
    TYPE_EVENT_TRIGGER,
    (
        "CREATE TRIGGER `cya_receipt_type_evt_update` BEFORE UPDATE ON `receipt_type_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_receipt_type_evt_delete` BEFORE DELETE ON `receipt_type_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    # The receipt triggers 0024 dropped, now reading receipt_type_id. Reversing drops them, and
    # 0024's reverse restores 0023's.
    RECEIPT_INSERT_TRIGGER,
    RECEIPT_UPDATE_TRIGGER,
    RECEIPT_EVENT_TRIGGER,
]

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _audit.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_audit.AUDIT_TARGET_CHECK})",
]


# Append-only history that names a receipt type by id: receipt event snapshots, audit
# snapshots and command responses written since 0026. Before 0026 a receipt's type was a fixed
# word (PURCHASE, DONATION, OTHER), so an id there means the history depends on receipt_type.
HISTORY_NAMING_A_TYPE = (
    ("inventory_receipt_event", "snapshot"),
    ("audit_event", "prior_snapshot"),
    ("audit_event", "new_snapshot"),
    ("command_receipt", "response_body"),
)
TYPE_ID_IN_JSON = '"receipt_type(_id)?": ?"[0-9a-f]{8}-[0-9a-f]{4}-'


def _history_names_a_receipt_type(connection):
    with connection.cursor() as cursor:
        for table, column in HISTORY_NAMING_A_TYPE:
            cursor.execute(
                f"SELECT 1 FROM `{table}` WHERE `{column}` REGEXP %s LIMIT 1", [TYPE_ID_IN_JSON]
            )
            if cursor.fetchone():
                return table
    return None


def refuse_reverse_with_receipt_type_changes(apps, schema_editor):
    """Refuse to reverse once an agency added a type, the list changed or was audited, or any
    append-only history names a receipt type by id (reversing would orphan it)."""
    alias = schema_editor.connection.alias
    receipt_type = apps.get_model("cya_inventory", "ReceiptType")
    if receipt_type.objects.using(alias).filter(seed_key__isnull=True).exists():
        raise RuntimeError(
            "cannot reverse receipt types while an agency-added type exists; restore a backup "
            "or rebuild the database instead"
        )
    event = apps.get_model("cya_inventory", "ReceiptTypeEvent")
    if event.objects.using(alias).exists():
        raise RuntimeError(
            "cannot reverse receipt types while receipt_type_event holds rows; restore a backup "
            "or rebuild the database instead"
        )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="RECEIPT_TYPE").exists():
        raise RuntimeError("cannot remove RECEIPT_TYPE audit target while audit events refer to it")
    table = _history_names_a_receipt_type(schema_editor.connection)
    if table is not None:
        raise RuntimeError(
            f"cannot reverse receipt types while {table} history names a receipt type by id; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0026_receipt_types")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_receipt_type_changes),
    ]
