"""Bind every supplier change to its command and event at the database (SPEC 10.6 CAT-8, AUD-1;
issue #675; MariaDB 11.8).

- ``cya_supplier_bi``: a supplier is inserted only by its running SUPPLIER_CREATE command (the
  agency's receipt whose response names the row's id and that has no event yet), active at
  revision 1, so its first fields are the CREATED event's snapshot.
- ``cya_supplier_bu``: a supplier's id and agency never change, and any other change must move the
  revision by one and leave the row equal to the snapshot of the supplier's latest
  ``supplier_event``. The update and set-active commands write the event first, then the row; the
  create command inserts the row (at revision 1) and then its CREATED event.
- ``cya_supplier_evt_bi`` also requires the command's response ``supplier_id`` to name the event's
  supplier, a supplier's first event, and only it, to be CREATED, and the snapshot to be exactly the supplier's nine
  fields, name_key, active and revision: a CREATED snapshot equals the live row; any other is the
  row at its next revision, keeps what its event type does not change, and follows an event the
  row already took, so snapshot revisions run without gaps.

The create command has always written its CREATED event with the row, so every supplier has one
and no supplier needs a first event of another type.

The event trigger's current text is 0008's (no later migration rewrote it), changed by exact,
counted replacements; reversing restores that text and drops the insert and update triggers
(0031 had neither). Reversing loses no data and orphans no history (rows and events written under
these rules also satisfy 0008's), so no reverse guard is needed.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_reverse = _suppliers._reverse
_rewrite = _types._rewrite
_snapshot_text = _types._snapshot_text
_snapshot_integer = _types._snapshot_integer
_snapshot_boolean = _types._snapshot_boolean

# The supplier's own fields, in cya.inventory.suppliers.FIELDS order.
TEXT_FIELDS = (
    "name",
    "supplier_type",
    "contact_person",
    "email",
    "phone",
    "address",
    "website",
    "account_number",
    "notes",
)
# The text a snapshot binds: the fields and name_key (the matching key the command derives from
# the name), so a change cannot commit a key its history does not record. With active and revision
# they are the whole snapshot (cya.inventory.suppliers.snapshot).
BOUND_FIELDS = (*TEXT_FIELDS, "name_key")
SNAPSHOT_LENGTH = len(BOUND_FIELDS) + 2


def _snapshot_is(doc, row, *, active, revision):
    """SQL that is true when the snapshot ``doc`` holds exactly the bound text fields of ``row``
    (a table alias or NEW), byte for byte, and these active and revision values."""
    return " AND ".join(
        [
            f"IFNULL(json_length({doc}) = {SNAPSHOT_LENGTH}, FALSE)",
            *(_snapshot_text(doc, f"$.{field}", f"{row}.{field}") for field in BOUND_FIELDS),
            _snapshot_boolean(doc, "$.active", active),
            _snapshot_integer(doc, "$.revision", revision),
        ]
    )


# CAT-8, AUD-1: a supplier is inserted only by its create command, while it runs. The command
# decides the id before it runs and puts it in its response; run_command appends the receipt, in
# the same transaction, before the command inserts the row; and the command writes its CREATED
# event last, so a receipt without its event is the running command's (a refused command rolls
# back all three). The id is the primary key, so a receipt admits one row. The row starts active
# at revision 1. name_key is derived by the command (NFC normalization and case folding, which SQL
# cannot repeat); the CREATED snapshot, bound to the live row, records it.
INSERT_TRIGGER = r"""CREATE TRIGGER `cya_supplier_bi` BEFORE INSERT ON `supplier`
FOR EACH ROW BEGIN
IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='SUPPLIER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.supplier_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM supplier_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new supplier needs its create command';
END IF;
END"""

_CHANGED = "\n OR ".join(
    f"NOT (BINARY NEW.{field} <=> BINARY OLD.{field})" for field in BOUND_FIELDS
)

UPDATE_TRIGGER = rf"""CREATE TRIGGER `cya_supplier_bu` BEFORE UPDATE ON `supplier`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier identity is fixed'; END IF;
IF {_CHANGED}
 OR NOT (NEW.active <=> OLD.active) OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (SELECT 1 FROM supplier_event e
  WHERE e.supplier_id=NEW.id AND e.organization_id=NEW.organization_id
  AND e.sequence=(SELECT MAX(m.sequence) FROM supplier_event m WHERE m.supplier_id=NEW.id)
  AND {_snapshot_is("e.snapshot", "NEW", active="NEW.active", revision="NEW.revision")})
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier change needs its event'; END IF;
END IF;
END"""

_UPDATED_SHAPE = "\n  AND ".join(
    [
        f"IFNULL(json_length(NEW.snapshot) = {SNAPSHOT_LENGTH}, FALSE)",
        *(
            f"IFNULL(json_type(json_extract(NEW.snapshot,'$.{field}'))='STRING', FALSE)"
            for field in BOUND_FIELDS
        ),
        _snapshot_boolean("NEW.snapshot", "$.active", "s.active"),
        _snapshot_integer("NEW.snapshot", "$.revision", "s.revision + 1"),
    ]
)
_SNAPSHOT_RULES = rf"""SELECT s.revision INTO live_revision FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM supplier_event e
 WHERE e.supplier_id=NEW.supplier_id AND e.sequence=NEW.sequence-1
 AND NOT {_snapshot_integer("e.snapshot", "$.revision", "live_revision")})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN {_snapshot_is("NEW.snapshot", "s", active="s.active", revision="s.revision")}
 WHEN 'UPDATED' THEN {_UPDATED_SHAPE}
 WHEN 'DEACTIVATED' THEN s.active AND {
    _snapshot_is("NEW.snapshot", "s", active="FALSE", revision="s.revision + 1")
}
 WHEN 'REACTIVATED' THEN NOT s.active AND {
    _snapshot_is("NEW.snapshot", "s", active="TRUE", revision="s.revision + 1")
}
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event snapshot mismatch'; END IF;
END"""

# 0008 created the event trigger; no later migration rewrote it.
(PREVIOUS_EVENT_TRIGGER,) = [
    sql for sql in _suppliers.SQL if sql.startswith("CREATE TRIGGER `cya_supplier_evt_bi`")
]
EVENT_TRIGGER = _rewrite(
    PREVIOUS_EVENT_TRIGGER,
    [
        (
            "FOR EACH ROW BEGIN\n",
            "FOR EACH ROW BEGIN\nDECLARE live_revision INT UNSIGNED DEFAULT NULL;\n",
        ),
        (
            " AND r.recorded_at=NEW.recorded_at AND (\n",
            " AND r.recorded_at=NEW.recorded_at\n"
            " AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.supplier_id'))=NEW.supplier_id"
            " AND (\n",
        ),
        (
            " WHERE e.supplier_id=NEW.supplier_id)\nTHEN",
            " WHERE e.supplier_id=NEW.supplier_id)\n OR ((NEW.event_type = 'CREATED') <> "
            "(NEW.sequence = 1))\nTHEN",
        ),
        (
            "'supplier event sequence mismatch'; END IF;\nEND",
            "'supplier event sequence mismatch'; END IF;\n" + _SNAPSHOT_RULES,
        ),
    ],
)
EVENT_TRIGGER_SQL = ["DROP TRIGGER `cya_supplier_evt_bi`", EVENT_TRIGGER]
EVENT_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_supplier_evt_bi`", PREVIOUS_EVENT_TRIGGER]


class Migration(migrations.Migration):
    # Rebased onto the latest inventory migration when the PR before it merges.
    dependencies = [("cya_inventory", "0031_withdrawal_rules")]
    operations = [
        migrations.RunSQL(INSERT_TRIGGER, reverse_sql=_reverse(INSERT_TRIGGER)),
        migrations.RunSQL(UPDATE_TRIGGER, reverse_sql=_reverse(UPDATE_TRIGGER)),
        migrations.RunSQL(sql=EVENT_TRIGGER_SQL, reverse_sql=EVENT_TRIGGER_REVERSE_SQL),
    ]
