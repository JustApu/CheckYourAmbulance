"""Database rules of returnable quantity assignments (SPEC 10.13 PROP-5, PROP-6, 10.7 LED-1, LED-2,
CST-2, CST-5, AUD-1, issue #613 part B; MariaDB 11.8): tenant references of the new columns, the
ledger's PROPERTY_ASSIGN and PROPERTY_RETURN transactions, quantity assignment rows and the
quantities their events record. The audit target stays PROPERTY_ASSIGNMENT (0043).

Renumbering note (#613): this migration and 0044_property_quantity_assignments (formerly 0042
and 0041) follow 0043_property_assignment_rules (part A). The ledger trigger rewrite below starts
from the latest writer of ``cya_ledger_txn_bi``, 0040_disposition_rules (#594; 0041 does not
redefine it), and the assignment triggers from their latest writer, 0043_property_assignment_rules.
If these are renumbered again, re-check both.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The latest definition of the ledger transaction trigger (INVENTORY_TRANSFER_POST, #591).
_ledger = importlib.import_module("cya.inventory.migrations.0040_disposition_rules")
# The latest definition of the assignment row and event triggers (#613 part A).
_assignments = importlib.import_module("cya.inventory.migrations.0043_property_assignment_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
_rewrite = _assignments._rewrite
_maybe_text = _withdrawals._maybe_text
_maybe_integer = _withdrawals._maybe_integer

ASSIGN = _assignments.ASSIGN
RETURN = _assignments.RETURN
TYPES = ("PROPERTY_ASSIGN", "PROPERTY_RETURN")
_TYPES = "('PROPERTY_ASSIGN','PROPERTY_RETURN')"
_RESPONSE_TXN = "JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id"


# The ledger (LED-1, LED-2, CST-2) ----------------------------------------------------------------

# Only the assignment commands post the two new types, each naming its transaction in its
# response, as receipts, withdrawals and returns do; the generic LEDGER_POST never posts them. A
# PROPERTY_ASSIGN line leaves its location and a PROPERTY_RETURN line enters one. Lines are written
# before their transaction, so the transaction checks, when it seals them, that a line names an
# assignment exactly when the transaction is of these types, that all its lines name one
# assignment that the command's response names, and that the assignment is a quantity of the
# line's item and variant, taken from its source location. An inactive item or variant cannot be
# issued (CAT-1), so a PROPERTY_ASSIGN line names an active item and, if any, an active variant; a
# PROPERTY_RETURN still brings back what was assigned before it was deactivated (PROP-4).
_PROPERTY_LINES = rf"""IF EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
  AND (l.property_assignment_id IS NULL) = (NEW.transaction_type IN {_TYPES}))
 OR (NEW.transaction_type IN {_TYPES} AND (
  (SELECT COUNT(DISTINCT l.property_assignment_id) FROM ledger_line l
   WHERE l.ledger_transaction_id=NEW.id) <> 1
  OR EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
   AND NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=l.property_assignment_id
    AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL AND g.item_id=l.item_id
    AND g.variant_id <=> l.variant_id
    AND (NEW.transaction_type='PROPERTY_RETURN' OR g.home_location_id=l.location_id)))
  OR NOT EXISTS (SELECT 1 FROM command_receipt r
   JOIN ledger_line l ON l.ledger_transaction_id=NEW.id
   WHERE r.id=NEW.command_id
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=l.property_assignment_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a property ledger line names its assignment and fits it';
END IF;
IF NEW.transaction_type='PROPERTY_ASSIGN' AND EXISTS (SELECT 1 FROM ledger_line l
  WHERE l.ledger_transaction_id=NEW.id
  AND (NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=l.item_id AND i.active=1)
   OR (l.variant_id IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM catalog_variant v WHERE v.id=l.variant_id AND v.active=1))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a property assignment takes an active item and variant';
END IF;
"""

LEDGER_TRIGGER = _rewrite(
    _ledger.LEDGER_TRIGGER,
    [
        (
            " AND r.recorded_at=NEW.recorded_at AND (r.command_type='LEDGER_POST'\n",
            " AND r.recorded_at=NEW.recorded_at AND ((r.command_type='LEDGER_POST'\n"
            f"   AND NEW.transaction_type NOT IN {_TYPES})\n",
        ),
        (
            "  OR (r.command_type='INVENTORY_DISPOSITION_POST' AND NEW.transaction_type='DISPOSITION'\n"
            f"   AND {_RESPONSE_TXN})))",
            "  OR (r.command_type='INVENTORY_DISPOSITION_POST' AND NEW.transaction_type='DISPOSITION'\n"
            f"   AND {_RESPONSE_TXN})\n"
            f"  OR (r.command_type='{ASSIGN}' AND NEW.transaction_type='PROPERTY_ASSIGN'\n"
            f"   AND {_RESPONSE_TXN})\n"
            f"  OR (r.command_type='{RETURN}' AND NEW.transaction_type='PROPERTY_RETURN'\n"
            f"   AND {_RESPONSE_TXN})))",
        ),
        (
            "(NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE','RETURN') AND l.base_quantity > 0",
            "(NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE','RETURN','PROPERTY_RETURN')"
            " AND l.base_quantity > 0",
        ),
        (
            "(NEW.transaction_type IN ('WITHDRAWAL','DISPOSITION') AND l.base_quantity < 0",
            "(NEW.transaction_type IN ('WITHDRAWAL','DISPOSITION','PROPERTY_ASSIGN')"
            " AND l.base_quantity < 0",
        ),
        (
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'ledger transaction lines are incomplete or do not fit';\nEND IF;\nEND",
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'ledger transaction lines are incomplete or do not fit';\nEND IF;\n"
            + _PROPERTY_LINES
            + "END",
        ),
    ],
    "ledger transaction trigger",
)
if (
    LEDGER_TRIGGER.count(f"'{ASSIGN}'") != 1
    or LEDGER_TRIGGER.count(f"'{RETURN}'") != 1
    or LEDGER_TRIGGER.count(_TYPES) != 3
    # 'PROPERTY_ASSIGN': three type lists, its attribution, its direction and the active-item
    # rule; 'PROPERTY_RETURN' also the line rule that lets a return enter any location.
    or LEDGER_TRIGGER.count("'PROPERTY_ASSIGN'") != 6
    or LEDGER_TRIGGER.count("'PROPERTY_RETURN'") != 6
    or any(
        LEDGER_TRIGGER.count(f"'{command}'") != 1
        for command in (
            "INVENTORY_RECEIPT_POST",
            "INVENTORY_WITHDRAWAL_POST",
            "INVENTORY_RETURN_POST",
            "INVENTORY_TRANSFER_POST",
            "INVENTORY_DISPOSITION_POST",
        )
    )
    or "'a property ledger line names its assignment and fits it'" not in LEDGER_TRIGGER
    or "'a property assignment takes an active item and variant'" not in LEDGER_TRIGGER
):
    raise RuntimeError("ledger transaction trigger rewrite did not apply")
LEDGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _ledger.LEDGER_TRIGGER]


# Assignment rows (PROP-5) --------------------------------------------------------------------

# A quantity assignment names a returnable inventory item (and a variant of it); the asset checks
# apply to an asset's assignment only. Its source location and stock are the ledger's (above).
ASSIGNMENT_TRIGGER = _rewrite(
    _assignments.ASSIGNMENT_TRIGGER,
    [
        (
            "IF NOT EXISTS (SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id\n",
            "IF NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset a"
            " WHERE a.id=NEW.asset_id\n",
        ),
        (
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'an assignment names an assignable asset at its home';\nEND IF;\n",
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'an assignment names an assignable asset at its home';\nEND IF;\n"
            "IF NEW.asset_id IS NULL AND NOT EXISTS (SELECT 1 FROM catalog_item i\n"
            " WHERE i.id=NEW.item_id AND i.organization_id=NEW.organization_id\n"
            " AND i.kind='INVENTORY' AND i.tracking_mode='RETURNABLE'\n"
            " AND (NEW.variant_id IS NULL OR EXISTS (SELECT 1 FROM catalog_variant v\n"
            "  WHERE v.id=NEW.variant_id AND v.item_id=i.id)))\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'a quantity assignment names a returnable item';\nEND IF;\n",
        ),
    ],
    "assignment trigger",
)
if (
    ASSIGNMENT_TRIGGER.count("NEW.asset_id IS NOT NULL AND NOT EXISTS") != 1
    or ASSIGNMENT_TRIGGER.count("'a quantity assignment names a returnable item'") != 1
    or "'the asset already has an open assignment'" not in ASSIGNMENT_TRIGGER
    or "'an assignment would make the asset part of itself'" not in ASSIGNMENT_TRIGGER
):
    raise RuntimeError("assignment trigger rewrite did not apply")
ASSIGNMENT_SQL = ["DROP TRIGGER `cya_property_assignment_bi`", ASSIGNMENT_TRIGGER]
ASSIGNMENT_REVERSE_SQL = [
    "DROP TRIGGER `cya_property_assignment_bi`",
    _assignments.ASSIGNMENT_TRIGGER,
]


# Assignment events (PROP-5, PROP-6, CST-5, AUD-1) ----------------------------------------------

# AUD-1: the snapshot also records the subject's item, variant and quantity
# (cya.inventory.assignment.snapshot), thirteen keys in all.
_SUBJECT = [
    _maybe_text("'$.item_id'", "g.item_id"),
    _maybe_text("'$.variant_id'", "g.variant_id"),
    _maybe_integer("'$.quantity'", "g.quantity"),
]
_LAST_SNAPSHOT = _assignments._SNAPSHOT[-1]
_MISMATCH = (
    ")\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'assignment event does not match its assignment';"
)


def _moved(transaction_type):
    """The base quantity the command's ledger transaction of ``transaction_type`` moved for this
    assignment (NULL when it posted none)."""
    return (
        "(SELECT SUM(l.base_quantity) FROM ledger_line l\n"
        "    JOIN ledger_transaction t ON t.id=l.ledger_transaction_id\n"
        f"    WHERE t.command_id=NEW.command_id AND t.transaction_type='{transaction_type}'\n"
        "    AND l.property_assignment_id=NEW.assignment_id)"
    )


# A quantity's events carry what is outstanding and what is permanently issued after them; an
# asset's carry neither. ASSIGNED records the whole quantity (all issued for a permanent issue)
# and follows its PROPERTY_ASSIGN transaction of the same command; RETURNED takes outstanding
# stock first, then issued stock (a voluntary return), and follows its PROPERTY_RETURN
# transaction; CONVERTED moves stock between outstanding and issued with no ledger transaction
# (CST-5), a permanent issue only to a recipient, the kind becoming PERMANENT when nothing is left
# outstanding; POLICY_OVERRIDDEN changes the terms of what is outstanding. A quantity's RETURNED
# event ends it only when nothing is left.
_QUANTITIES = rf"""IF NOT IFNULL(IF(subject_quantity IS NULL,
  NEW.quantity IS NULL AND NEW.outstanding_quantity IS NULL AND NEW.issued_quantity IS NULL,
  NEW.outstanding_quantity IS NOT NULL AND NEW.issued_quantity IS NOT NULL
  AND NEW.prior_status IS NULL AND CASE NEW.event_type
  WHEN 'ASSIGNED' THEN NEW.quantity = subject_quantity
   AND NEW.outstanding_quantity = IF(NEW.kind = 'PERMANENT', 0, subject_quantity)
   AND NEW.issued_quantity = IF(NEW.kind = 'PERMANENT', subject_quantity, 0)
   AND -{_moved("PROPERTY_ASSIGN")} = subject_quantity
  WHEN 'RETURNED' THEN NEW.quantity BETWEEN 1 AND prev_out + prev_issued
   AND NEW.outstanding_quantity = prev_out - LEAST(prev_out, NEW.quantity)
   AND NEW.issued_quantity = prev_issued - (NEW.quantity - LEAST(prev_out, NEW.quantity))
   AND {_moved("PROPERTY_RETURN")} = NEW.quantity
  WHEN 'CONVERTED' THEN NEW.quantity >= 1 AND NEW.policy_overridden <=> prev_overridden
   AND NOT EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.command_id=NEW.command_id)
   AND ((NEW.issued_quantity = prev_issued + NEW.quantity
     AND NEW.outstanding_quantity = prev_out - NEW.quantity
     AND EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
      AND g.assignee_kind='RECIPIENT')
     AND IF(NEW.outstanding_quantity = 0,
      NEW.kind = 'PERMANENT' AND NEW.expected_return_on IS NULL,
      NEW.kind = prev_kind AND NEW.expected_return_on <=> prev_expected))
    OR (NEW.issued_quantity = prev_issued - NEW.quantity
     AND NEW.outstanding_quantity = prev_out + NEW.quantity AND NEW.kind <> 'PERMANENT'))
  WHEN 'POLICY_OVERRIDDEN' THEN NEW.quantity IS NULL AND prev_out > 0
   AND NEW.outstanding_quantity = prev_out AND NEW.issued_quantity = prev_issued
  ELSE FALSE END), FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event quantities do not follow its assignment';
END IF;
"""

_LATEST = "(SELECT e.{column} FROM property_assignment_event e\n WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1)"

ASSIGNMENT_EVENT_TRIGGER = _rewrite(
    _assignments.ASSIGNMENT_EVENT_TRIGGER,
    [
        (
            "DECLARE prev_prior VARCHAR(20) DEFAULT NULL;\n",
            "DECLARE prev_prior VARCHAR(20) DEFAULT NULL;\n"
            "DECLARE prev_out BIGINT DEFAULT NULL;\n"
            "DECLARE prev_issued BIGINT DEFAULT NULL;\n"
            "DECLARE subject_quantity BIGINT DEFAULT NULL;\n",
        ),
        (
            "IF prev_type = 'RETURNED'\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'a returned assignment does not change'; END IF;\n",
            f"SET prev_out = {_LATEST.format(column='outstanding_quantity')};\n"
            f"SET prev_issued = {_LATEST.format(column='issued_quantity')};\n"
            "SET subject_quantity = (SELECT g.quantity FROM property_assignment g\n"
            " WHERE g.id=NEW.assignment_id);\n"
            "IF prev_type = 'RETURNED' AND COALESCE(prev_out,0) + COALESCE(prev_issued,0) = 0\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'a returned assignment does not change'; END IF;\n",
        ),
        (
            "IFNULL(json_length(NEW.snapshot) = 10, FALSE)",
            "IFNULL(json_length(NEW.snapshot) = 13, FALSE)",
        ),
        (
            _LAST_SNAPSHOT + _MISMATCH,
            _LAST_SNAPSHOT + "\n AND " + "\n AND ".join(_SUBJECT) + _MISMATCH,
        ),
        (
            # A quantity's conversion may leave its kind as it is; its rule is below.
            " WHEN 'CONVERTED' THEN (prev_kind = 'PERMANENT') <> (NEW.kind = 'PERMANENT')\n",
            " WHEN 'CONVERTED' THEN subject_quantity IS NOT NULL\n"
            "  OR (prev_kind = 'PERMANENT') <> (NEW.kind = 'PERMANENT')\n",
        ),
        (
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'assignment event does not follow its assignment';\nEND IF;\nEND",
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
            "'assignment event does not follow its assignment';\nEND IF;\n" + _QUANTITIES + "END",
        ),
    ],
    "assignment event trigger",
)
if (
    ASSIGNMENT_EVENT_TRIGGER.count("json_length(NEW.snapshot) = 13") != 1
    # The new snapshot keys: one check each, ``_maybe_text``/``_maybe_integer`` naming the path
    # three times.
    or ASSIGNMENT_EVENT_TRIGGER.count("'$.quantity'") != 3
    or ASSIGNMENT_EVENT_TRIGGER.count("'$.item_id'") != 3
    or ASSIGNMENT_EVENT_TRIGGER.count("subject_quantity IS NOT NULL") != 1
    or ASSIGNMENT_EVENT_TRIGGER.count("'assignment event quantities do not follow its assignment'")
    != 1
    or "'assignment event attribution mismatch'" not in ASSIGNMENT_EVENT_TRIGGER
):
    raise RuntimeError("assignment event trigger rewrite did not apply")
ASSIGNMENT_EVENT_SQL = ["DROP TRIGGER `cya_property_assignment_evt_bi`", ASSIGNMENT_EVENT_TRIGGER]
ASSIGNMENT_EVENT_REVERSE_SQL = [
    "DROP TRIGGER `cya_property_assignment_evt_bi`",
    _assignments.ASSIGNMENT_EVENT_TRIGGER,
]


SQL = [
    _tenant_fk(
        "property_assignment", "item_id", "catalog_item", "cya_property_assignment_item_org_fk"
    ),
    _tenant_fk(
        "property_assignment",
        "variant_id",
        "catalog_variant",
        "cya_property_assignment_variant_org_fk",
    ),
    _tenant_fk(
        "ledger_line",
        "property_assignment_id",
        "property_assignment",
        "cya_ledger_line_assignment_org_fk",
    ),
]


def refuse_reverse_with_quantity_rows(apps, schema_editor):
    """Refuse to reverse while returnable quantity assignments, their quantities or their ledger
    transactions exist: 0044 then could not drop the columns that name them, or restore the
    ledger's list of transaction types.

    It also refuses whatever 0043's guard refuses (any assignment, event, return policy, their
    audit events or command receipts). This migration is the first one a reverse past it
    unapplies, and MariaDB does not roll back DDL: if only 0043 refused, a reverse to 0042 would
    first commit this migration's and 0044's reversal and then stop with assignments in place (host
    M691, 2026-12-17)."""
    alias = schema_editor.connection.alias
    checks = (
        ("PropertyAssignment", {"asset__isnull": True}),
        ("PropertyAssignmentEvent", {"outstanding_quantity__isnull": False}),
        ("LedgerTransaction", {"transaction_type__in": TYPES}),
        ("LedgerLine", {"property_assignment__isnull": False}),
    )
    for name, condition in checks:
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).filter(**condition).exists():
            raise RuntimeError(
                f"cannot reverse returnable quantity assignments while {model._meta.db_table} "
                "holds their rows; restore a backup or rebuild the database instead"
            )
    _assignments.refuse_reverse_with_assignment_rows(apps, schema_editor)


class Migration(migrations.Migration):
    # Renumbering note (#613): formerly 0042, after 0044_property_quantity_assignments.
    dependencies = [("cya_inventory", "0044_property_quantity_assignments")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=LEDGER_SQL, reverse_sql=LEDGER_REVERSE_SQL),
        migrations.RunSQL(sql=ASSIGNMENT_SQL, reverse_sql=ASSIGNMENT_REVERSE_SQL),
        migrations.RunSQL(sql=ASSIGNMENT_EVENT_SQL, reverse_sql=ASSIGNMENT_EVENT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_quantity_rows),
    ]
