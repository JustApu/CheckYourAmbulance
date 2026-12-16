"""Database rules for receipt cost authorship (SPEC 10.8 MOV-1, 10.7 CST-3, AUD-1, AC-49 item 7;
issue #667, cost option B; MariaDB 11.8).

- ``cost_author_id`` is a user of the line's agency.
- A direct change to a line (``cya_inv_receipt_line_bu``) never sets, changes or clears a cost
  author and never clears a stale cost; a change to a costed line's cost-affecting fields or cost marks its cost stale.
  Receipt commands never update a line: they replace the draft's lines.
- A receipt event (``cya_inv_receipt_evt_bi``) binds each line's ``cost_author`` and
  ``cost_stale`` to the live row, like every other field, and a current (not stale) cost whose
  author is not the event's actor must be carried unchanged from the receipt's previous event:
  the same goods, quantity, location, lot, expiry, cost and author, not stale. So a command
  names itself as a cost's author, or keeps a cost exactly as the previous command left it; it
  never moves an author onto a cost that changed, and a stale cost stays stale until a command
  gives the cost again. Whether that command's actor had financial manage is checked by the
  command (cya.inventory.receiving), as for every permission.

The triggers' current text is taken from the migrations that last wrote them (0023 for the line
update trigger, 0027_receipt_type_rules for the event trigger) and changed by exact, counted replacements; reversing
restores that text.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
_rewrite = _types._rewrite

# 0023 created the line update trigger; no later migration rewrote it.
(PREVIOUS_LINE_TRIGGER,) = [
    sql for sql in _receipts.SQL if sql.startswith("CREATE TRIGGER `cya_inv_receipt_line_bu`")
]
_LINE_RULES = r"""IF NOT (NEW.cost_author_id <=> OLD.cost_author_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt line cost author is set only with its cost';
END IF;
IF OLD.cost_stale AND NOT NEW.cost_stale AND NEW.unit_cost IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a stale receipt line cost is cleared only by giving it again';
END IF;
IF NEW.unit_cost IS NOT NULL AND (NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (BINARY NEW.lot <=> BINARY OLD.lot) OR NOT (NEW.expiry <=> OLD.expiry)
 OR NOT (NEW.unit_cost <=> OLD.unit_cost))
THEN SET NEW.cost_stale = TRUE; END IF;
END"""
LINE_TRIGGER = _rewrite(PREVIOUS_LINE_TRIGGER, [("END IF;\nEND", "END IF;\n" + _LINE_RULES)])


def _json(path):
    return f"json_extract(NEW.snapshot,{path})"


def _line(field):
    return f"CONCAT(p,'.{field}')"


_STALE = _json(_line("cost_stale"))
_AUTHOR = _json(_line("cost_author"))
# Each line's cost author and lineage equal the live row's.
_BINDING = (
    "\n  AND "
    + _receipts._maybe_text(_line("cost_author"), "x.cost_author_id")
    + "\n  AND "
    + f"IFNULL(json_type({_STALE})='BOOLEAN'"
    + f" AND json_extract(NEW.snapshot,{_line('cost_stale')}) = IF(x.cost_stale,'true','false'),"
    + " FALSE)"
)
_UNIT_COST_BINDING = _receipts._maybe_cost(_line("unit_cost"), "x.unit_cost")
# The fields a carried cost keeps, compared as the JSON the snapshots hold.
_CARRIED = (
    "item_id",
    "variant_id",
    "unit_conversion_id",
    "quantity",
    "location_id",
    "lot",
    "expiry",
    "unit_cost",
    "cost_author",
    "cost_stale",
)
_SAME = "\n    AND ".join(
    f"BINARY json_extract(prev,CONCAT(q,'.{field}'))"
    f" = BINARY json_extract(NEW.snapshot,CONCAT(p,'.{field}'))"
    for field in _CARRIED
)
_LINEAGE = (
    f""" IF json_type({_AUTHOR})='STRING' AND {_STALE}='false'
  AND BINARY json_unquote({_AUTHOR}) <> BINARY NEW.actor_user_id THEN
  SET carried = FALSE;
  SET j = 0;
  SET m = IFNULL(json_length(prev,'$.lines'), 0);
  WHILE j < m AND NOT carried DO
   SET q = CONCAT('$.lines[', j, ']');
   IF IFNULL("""
    + _SAME
    + """, FALSE) THEN SET carried = TRUE; END IF;
   SET j = j + 1;
  END WHILE;
  IF NOT carried
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line cost author does not match its cost';
  END IF;
 END IF;
 SET i = i + 1;
END WHILE;"""
)
PREVIOUS_EVENT_TRIGGER = _types.RECEIPT_EVENT_TRIGGER
EVENT_TRIGGER = _rewrite(
    PREVIOUS_EVENT_TRIGGER,
    [
        (
            "DECLARE p VARCHAR(32);\n",
            "DECLARE p VARCHAR(32);\nDECLARE j INT DEFAULT 0;\nDECLARE m INT DEFAULT 0;\n"
            "DECLARE q VARCHAR(32);\nDECLARE prev LONGTEXT DEFAULT NULL;\n"
            "DECLARE carried BOOL DEFAULT FALSE;\n",
        ),
        (
            "IFNULL(json_length(NEW.snapshot,p) = 10, FALSE)",
            "IFNULL(json_length(NEW.snapshot,p) = 12, FALSE)",
        ),
        (_UNIT_COST_BINDING, _UNIT_COST_BINDING + _BINDING),
        (
            "WHILE i < n DO\n",
            "SET prev = (SELECT e.snapshot FROM inventory_receipt_event e\n"
            " WHERE e.receipt_id=NEW.receipt_id AND e.sequence=NEW.sequence-1);\n"
            "WHILE i < n DO\n",
        ),
        (" SET i = i + 1;\nEND WHILE;", _LINEAGE),
    ],
)

SQL = [
    _tenant_fk(
        "inventory_receipt_line",
        "cost_author_id",
        "user",
        "cya_inv_receipt_line_author_org_fk",
    ),
]
TRIGGER_SQL = [
    "DROP TRIGGER `cya_inv_receipt_line_bu`",
    LINE_TRIGGER,
    "DROP TRIGGER `cya_inv_receipt_evt_bi`",
    EVENT_TRIGGER,
]
TRIGGER_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_receipt_line_bu`",
    PREVIOUS_LINE_TRIGGER,
    "DROP TRIGGER `cya_inv_receipt_evt_bi`",
    PREVIOUS_EVENT_TRIGGER,
]


# Since 0028 every receipt event snapshot line carries ``cost_author`` and ``cost_stale``, and
# receipt audit snapshots carry ``cost_author``. Commands replace a draft's lines, so this
# history can name a cost author that no current line has; reversing would leave keys the
# earlier triggers and readers do not know in append-only history.
HISTORY_WITH_COST_AUTHORSHIP = (
    ("inventory_receipt_event", "snapshot"),
    ("audit_event", "prior_snapshot"),
    ("audit_event", "new_snapshot"),
)
COST_AUTHORSHIP_IN_JSON = '"(cost_author|cost_stale)":'


def _history_records_cost_authorship(connection):
    with connection.cursor() as cursor:
        for table, column in HISTORY_WITH_COST_AUTHORSHIP:
            cursor.execute(
                f"SELECT 1 FROM `{table}` WHERE `{column}` REGEXP %s LIMIT 1",
                [COST_AUTHORSHIP_IN_JSON],
            )
            if cursor.fetchone():
                return table
    return None


def refuse_reverse_with_cost_authorship(apps, schema_editor):
    """Refuse to drop the columns while any line, or any append-only history, records a cost
    author or a stale cost."""
    alias = schema_editor.connection.alias
    line = apps.get_model("cya_inventory", "InventoryReceiptLine")
    rows = line._default_manager.using(alias)
    if rows.filter(cost_author__isnull=False).exists() or rows.filter(cost_stale=True).exists():
        raise RuntimeError(
            "cannot reverse receipt cost authorship while inventory_receipt_line records it; "
            "restore a backup or rebuild the database instead"
        )
    table = _history_records_cost_authorship(schema_editor.connection)
    if table is not None:
        raise RuntimeError(
            f"cannot reverse receipt cost authorship while {table} history records it; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0028_receipt_cost_author")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=TRIGGER_SQL, reverse_sql=TRIGGER_REVERSE_SQL),
        # Last, so reversing refuses before any trigger is dropped (DDL is not transactional).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_cost_authorship),
    ]
