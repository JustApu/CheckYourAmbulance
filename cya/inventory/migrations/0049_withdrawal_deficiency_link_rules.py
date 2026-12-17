"""Database rules for a withdrawal's problem link (SPEC 10.16 INT-3, INT-4, AUD-1; issue #610;
MariaDB 11.8).

- ``deficiency_id`` names a problem (deficiency) of the withdrawal's agency (a tenant key).
- A linked withdrawal goes to the problem's vehicle: its destination is AMBULANCE and its
  ``vehicle_id`` is the problem's, on insert (``cya_inv_withdrawal_bi``) and on every change
  (``cya_inv_withdrawal_bu``). The kind is also a CHECK (0041).
- The link is set only on insert: an update never sets, changes or clears it.
- The withdrawal event (``cya_inv_withdrawal_evt_bi``) records it: the snapshot grows from ten to
  eleven header keys, and ``deficiency_id`` is bound to the live row like every other key.

The triggers' current text is taken from the migration that last wrote them (0031_withdrawal_rules
for all three; no later migration through 0041 rewrites them: returns (0036) and transfers (0038)
add their own triggers and leave these alone) and changed by exact, counted replacements;
reversing restores that text.

Renumbering note (#610): first written as placeholder 0038, then 0042; renumbered to 0049 after
0048_withdrawal_deficiency_link. The insert trigger is rewritten from its latest writer,
0041_document_creator_rules (#684, its creator check stays after the link check); the update and
event triggers from 0031_withdrawal_rules, still their latest writer.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
# The latest writer of the withdrawal update and event triggers, and the helpers (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The latest writer of the withdrawal insert trigger (its creator check, #684).
_creators = importlib.import_module("cya.inventory.migrations.0041_document_creator_rules")
# The catalog mapping rules, whose reverse guard this one repeats (see below).
_maps = importlib.import_module("cya.inventory.migrations.0047_item_catalog_map_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
_rewrite = _types._rewrite


def _created(name):
    (sql,) = [sql for sql in _withdrawals.SQL if sql.startswith(f"CREATE TRIGGER `{name}`")]
    return sql


PREVIOUS_INSERT_TRIGGER = _creators.WITHDRAWAL_INSERT_TRIGGER
PREVIOUS_UPDATE_TRIGGER = _created("cya_inv_withdrawal_bu")
PREVIOUS_EVENT_TRIGGER = _withdrawals.WITHDRAWAL_EVENT_TRIGGER

# INT-3: a linked withdrawal goes to the vehicle of its problem, in the same agency.
_LINK_VEHICLE = r"""IF NEW.deficiency_id IS NOT NULL AND (NEW.destination <> 'AMBULANCE'
 OR NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
  AND d.organization_id=NEW.organization_id AND d.vehicle_id <=> NEW.vehicle_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked withdrawal goes to the vehicle of its problem';
END IF;
"""
_LINK_FIXED = r"""IF NOT (NEW.deficiency_id <=> OLD.deficiency_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal problem link never changes';
END IF;
"""

_DRAFT_START = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal starts as a draft'; END IF;\n"
)
INSERT_TRIGGER = _rewrite(PREVIOUS_INSERT_TRIGGER, [(_DRAFT_START, _DRAFT_START + _LINK_VEHICLE)])

_REVISION = (
    "IF NEW.revision <> OLD.revision + 1\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal revision mismatch'; END IF;\n"
)
UPDATE_TRIGGER = _rewrite(
    PREVIOUS_UPDATE_TRIGGER, [(_REVISION, _REVISION + _LINK_FIXED + _LINK_VEHICLE)]
)

# The event snapshot: eleven header keys, the eleventh bound to the live link.
_POSTED_AT = _withdrawals._HEADER[-1]
_MISMATCH = (
    ")\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'withdrawal event does not match its withdrawal';"
)
_DEFICIENCY = _withdrawals._maybe_text("'$.deficiency_id'", "h.deficiency_id")
EVENT_TRIGGER = _rewrite(
    PREVIOUS_EVENT_TRIGGER,
    [
        (
            "AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)",
            "AND IFNULL(json_length(NEW.snapshot) = 11, FALSE)",
        ),
        (_POSTED_AT + _MISMATCH, _POSTED_AT + "\n AND " + _DEFICIENCY + _MISMATCH),
    ],
)
if (
    INSERT_TRIGGER.count("NEW.deficiency_id") != 2
    or UPDATE_TRIGGER.count("NEW.deficiency_id") != 3
    or EVENT_TRIGGER.count(_DEFICIENCY) != 1
    or EVENT_TRIGGER.count("json_length(NEW.snapshot) = 11") != 1
):
    raise RuntimeError("withdrawal link trigger rewrite did not apply")

SQL = [
    _tenant_fk(
        "inventory_withdrawal",
        "deficiency_id",
        "deficiency",
        "cya_inv_withdrawal_deficiency_org_fk",
    ),
]
TRIGGER_SQL = [
    "DROP TRIGGER `cya_inv_withdrawal_bi`",
    INSERT_TRIGGER,
    "DROP TRIGGER `cya_inv_withdrawal_bu`",
    UPDATE_TRIGGER,
    "DROP TRIGGER `cya_inv_withdrawal_evt_bi`",
    EVENT_TRIGGER,
]
TRIGGER_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_withdrawal_bi`",
    PREVIOUS_INSERT_TRIGGER,
    "DROP TRIGGER `cya_inv_withdrawal_bu`",
    PREVIOUS_UPDATE_TRIGGER,
    "DROP TRIGGER `cya_inv_withdrawal_evt_bi`",
    PREVIOUS_EVENT_TRIGGER,
]

# Since this migration every withdrawal event snapshot, and every withdrawal audit snapshot, has
# a ``deficiency_id`` key. That history is append-only; reversing would leave a key the earlier
# trigger and readers do not know (the 0029 precedent).
LINK_IN_JSON = '"deficiency_id":'


def _history_records_the_link(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM `inventory_withdrawal_event` WHERE `snapshot` REGEXP %s LIMIT 1",
            [LINK_IN_JSON],
        )
        if cursor.fetchone():
            return "inventory_withdrawal_event"
        cursor.execute(
            "SELECT 1 FROM `audit_event` WHERE `target_type` = 'INVENTORY_WITHDRAWAL'"
            " AND (`prior_snapshot` REGEXP %s OR `new_snapshot` REGEXP %s) LIMIT 1",
            [LINK_IN_JSON, LINK_IN_JSON],
        )
        if cursor.fetchone():
            return "audit_event"
    return None


def refuse_reverse_with_links(apps, schema_editor):
    """Refuse to drop the column while any withdrawal is linked to a problem, or while any
    withdrawal history records the link key.

    It also refuses whatever 0047's guard refuses (catalog mappings, their audit events or
    receipts): this is the first migration a reverse past 0047 unapplies, and MariaDB does not
    roll back DDL, so a refusal only at 0047 would come after this migration and 0048 were
    already reversed (the #613 host finding, 2026-12-17)."""
    alias = schema_editor.connection.alias
    withdrawal = apps.get_model("cya_inventory", "InventoryWithdrawal")
    if withdrawal._default_manager.using(alias).filter(deficiency__isnull=False).exists():
        raise RuntimeError(
            "cannot reverse withdrawal problem links while inventory_withdrawal links a problem; "
            "restore a backup or rebuild the database instead"
        )
    table = _history_records_the_link(schema_editor.connection)
    if table is not None:
        raise RuntimeError(
            f"cannot reverse withdrawal problem links while {table} history records them; "
            "restore a backup or rebuild the database instead"
        )
    _maps.refuse_reverse_with_map_rows(apps, schema_editor)


class Migration(migrations.Migration):
    # Renumbering note (#610): follows 0048_withdrawal_deficiency_link (0041 before #594, #684
    # and #613; placeholder 0037 before that).
    dependencies = [("cya_inventory", "0048_withdrawal_deficiency_link")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=TRIGGER_SQL, reverse_sql=TRIGGER_REVERSE_SQL),
        # Last, so reversing refuses before any trigger is dropped (DDL is not transactional).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_links),
    ]
