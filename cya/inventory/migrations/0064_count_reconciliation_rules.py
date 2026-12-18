"""Count reconciliation, adjustments and recount requests (SPEC 10.10 CNT-4, DSC-1, 10.7 LED-1,
issue #599; MariaDB 11.8).

- A reconciliation run is written only by ``INVENTORY_COUNT_RECONCILE``, as the next run of a
  finished count. Each result is one current line of that count, its expected quantity the
  ledger's balance of the line's stock group at the line's ``counted_at`` (as recorded when the
  run reads it) and its difference the counted quantity less that; a result names only an open
  COUNT_DIFFERENCE discrepancy of that line and of that size.
- A COUNT_ADJUSTMENT ledger transaction is posted only by ``INVENTORY_COUNT_LINE_ADJUST``, effective
  when posted, with one line in the stock group of the current, reconciled count line it names
  (``count_line``), of that line's latest difference. It is not corrected by INVENTORY_CORRECT: a
  wrong adjustment is answered by a recount. LEDGER_POST never posts one.
- A recount request is written only by ``INVENTORY_COUNT_LINE_RECOUNT`` for a current line of a
  finished count.
- A finished count changes only its revision, by those three commands; their history events
  (RECONCILED, ADJUSTED, RECOUNT_REQUESTED) carry the results and the line concerned.
- Discrepancies gain ``source_count_line``: a COUNT_DIFFERENCE is opened only by the reconciliation
  of its line's count, about that line's stock group. A count adjustment links its line's
  discrepancy in the same command; INVENTORY_DISCREPANCY_LINK_CORRECTION may link one too.

The rewritten triggers' earlier text comes from 0020_discrepancy_rules (discrepancies),
0034_count_rules (counts) and 0057_ledger_correction_rules (the ledger), and reversing restores it.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_discrepancies = importlib.import_module("cya.inventory.migrations.0020_discrepancy_rules")
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
_counts = importlib.import_module("cya.inventory.migrations.0034_count_rules")
_corrections = importlib.import_module("cya.inventory.migrations.0057_ledger_correction_rules")
_rewrite = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")._rewrite
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _counts.ROLES

RECONCILE = "INVENTORY_COUNT_RECONCILE"
ADJUST = "INVENTORY_COUNT_LINE_ADJUST"
RECOUNT = "INVENTORY_COUNT_LINE_RECOUNT"
COMMAND_TYPES = (RECONCILE, ADJUST, RECOUNT)
REVIEW_EVENTS = "('RECONCILED','ADJUSTED','RECOUNT_REQUESTED')"

_text = _receipts._text
_maybe_text = _receipts._maybe_text
_integer = _receipts._integer

# A line ``y`` that no later line replaces.
_CURRENT = "NOT EXISTS (SELECT 1 FROM inventory_count_line z WHERE z.replaces_id=y.id)"


def _old(module, name):
    (sql,) = [sql for sql in module.SQL if sql.startswith(f"CREATE TRIGGER `{name}`")]
    return sql


# New tables ---------------------------------------------------------------------------------

_TENANT_FKS = (
    ("inventory_count_reconciliation", "count_id", "inventory_count", "cya_inv_count_rec_count_fk"),
    ("inventory_count_reconciliation", "command_id", "command_receipt", "cya_inv_count_rec_cmd_fk"),
    ("inventory_count_reconciliation", "actor_user_id", "user", "cya_inv_count_rec_actor_fk"),
    (
        "inventory_count_line_result",
        "reconciliation_id",
        "inventory_count_reconciliation",
        "cya_inv_count_res_rec_fk",
    ),
    ("inventory_count_line_result", "count_id", "inventory_count", "cya_inv_count_res_count_fk"),
    ("inventory_count_line_result", "line_id", "inventory_count_line", "cya_inv_count_res_line_fk"),
    (
        "inventory_count_line_result",
        "discrepancy_id",
        "inventory_discrepancy",
        "cya_inv_count_res_disc_fk",
    ),
    (
        "inventory_count_recount_request",
        "count_id",
        "inventory_count",
        "cya_inv_count_rcr_count_fk",
    ),
    (
        "inventory_count_recount_request",
        "line_id",
        "inventory_count_line",
        "cya_inv_count_rcr_line_fk",
    ),
    (
        "inventory_count_recount_request",
        "command_id",
        "command_receipt",
        "cya_inv_count_rcr_cmd_fk",
    ),
    ("inventory_count_recount_request", "actor_user_id", "user", "cya_inv_count_rcr_actor_fk"),
    ("ledger_transaction", "count_line_id", "inventory_count_line", "ledger_txn_count_line_org_fk"),
    (
        "inventory_discrepancy",
        "source_count_line_id",
        "inventory_count_line",
        "cya_inv_discrepancy_count_line_fk",
    ),
)

_CHECKS = [
    f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK (cast(`id` as char charset binary) {UUID})"
    for table, name in (
        ("inventory_count_reconciliation", "cya_inv_count_rec_uuid"),
        ("inventory_count_line_result", "cya_inv_count_res_uuid"),
        ("inventory_count_recount_request", "cya_inv_count_rcr_uuid"),
    )
]
for _table, _prefix in (
    ("inventory_count_reconciliation", "cya_inv_count_rec"),
    ("inventory_count_recount_request", "cya_inv_count_rcr"),
):
    _CHECKS += [
        f"ALTER TABLE `{_table}` ADD CONSTRAINT `{_prefix}_roles` CHECK {ROLES}",
        f"ALTER TABLE `{_table}` ADD CONSTRAINT `{_prefix}_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    ]


def _append_only(table, name):
    return _counts._append_only(table, name)


# CNT-4: a run is written only by its reconcile command, as the next run of a finished count.
RECONCILIATION_TRIGGER = rf"""CREATE TRIGGER `cya_inv_count_rec_bi` BEFORE INSERT ON `inventory_count_reconciliation`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='{RECONCILE}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reconciliation_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a reconciliation is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id
  AND c.organization_id=NEW.organization_id AND c.status='FINISHED')
 OR NEW.run_number <> (SELECT COALESCE(MAX(n.run_number),0)+1
  FROM inventory_count_reconciliation n WHERE n.count_id=NEW.count_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a reconciliation is the next run of a finished count';
END IF;
END"""

# CNT-4: a result belongs to the running reconciliation of its count; it is a current line of that
# count, its expected quantity the ledger's balance of the line's stock group at the line's
# counted_at, its difference the counted quantity less that; it names only an open
# COUNT_DIFFERENCE discrepancy of that line, of that size.
RESULT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_count_res_bi` BEFORE INSERT ON `inventory_count_line_result`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_count_reconciliation n
  JOIN inventory_count c ON c.id=n.count_id
  WHERE n.id=NEW.reconciliation_id AND n.organization_id=NEW.organization_id
  AND n.count_id=NEW.count_id AND c.status='FINISHED'
  AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=n.command_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result belongs to its running reconciliation';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count_line y WHERE y.id=NEW.line_id
  AND y.count_id=NEW.count_id AND {_CURRENT}
  AND NEW.difference = y.counted_quantity - NEW.expected_quantity
  AND NEW.expected_quantity = (SELECT IFNULL(SUM(l.base_quantity),0) FROM ledger_line l
   WHERE l.organization_id=y.organization_id AND l.item_id=y.item_id
   AND l.variant_id <=> y.variant_id AND l.location_id=y.location_id
   AND BINARY l.lot = BINARY y.lot AND l.expiry <=> y.expiry AND l.effective_at <= y.recorded_at
   AND EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=l.ledger_transaction_id)))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result is a current line against the ledger at its count';
END IF;
IF NEW.discrepancy_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
  WHERE d.id=NEW.discrepancy_id AND d.kind='COUNT_DIFFERENCE' AND d.source_count_line_id=NEW.line_id
  AND d.quantity=ABS(NEW.difference) AND d.status NOT IN ('RESOLVED','DISMISSED'))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result names an open discrepancy of its difference';
END IF;
END"""

# CNT-4: a recount request is written only by its command, for a current line of a finished count.
RECOUNT_TRIGGER = rf"""CREATE TRIGGER `cya_inv_count_rcr_bi` BEFORE INSERT ON `inventory_count_recount_request`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='{RECOUNT}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.line_id'))=NEW.line_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recount request is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count_line y JOIN inventory_count c ON c.id=y.count_id
  WHERE y.id=NEW.line_id AND y.count_id=NEW.count_id AND y.organization_id=NEW.organization_id
  AND c.status='FINISHED' AND {_CURRENT})
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a recount request names a current line of a finished count';
END IF;
END"""

NEW_TABLE_SQL = [
    *(_tenant_fk(*fk) for fk in _TENANT_FKS),
    *_CHECKS,
    RECONCILIATION_TRIGGER,
    *_append_only("inventory_count_reconciliation", "cya_inv_count_rec"),
    RESULT_TRIGGER,
    *_append_only("inventory_count_line_result", "cya_inv_count_res"),
    RECOUNT_TRIGGER,
    *_append_only("inventory_count_recount_request", "cya_inv_count_rcr"),
]
NEW_TABLE_REVERSE_SQL = [
    *(_reverse(sql) for sql in reversed(NEW_TABLE_SQL)),
    # InnoDB keeps the index it created for each foreign key; drop it too (#703).
    *(
        f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`"
        for table, _c, _t, name in _TENANT_FKS
    ),
]


# Counts -------------------------------------------------------------------------------------

OLD_COUNT_UPDATE_TRIGGER = _old(_counts, "cya_inv_count_bu")
COUNT_UPDATE_TRIGGER = _rewrite(
    OLD_COUNT_UPDATE_TRIGGER,
    [
        (
            "FOR EACH ROW BEGIN\n",
            "FOR EACH ROW BEGIN\nIF OLD.status = 'FINISHED' THEN\n"
            + _counts._in_flight(
                "NEW.organization_id",
                "NEW.id",
                COMMAND_TYPES,
                "a finished count changes only by its review",
            )
            + "IF NEW.status <> 'FINISHED' OR NOT (NEW.finished_by_id <=> OLD.finished_by_id)\n"
            " OR NOT (NEW.finished_at <=> OLD.finished_at)\n"
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finished count stays finished';\n"
            "END IF;\nELSE\n",
        ),
        (
            "IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)",
            "END IF;\n"
            "IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)",
        ),
    ],
)

_RESULT = [
    _text("CONCAT(p,'.line_id')", "x.line_id"),
    _integer("CONCAT(p,'.line_number')", "y.line_number"),
    _text("CONCAT(p,'.location_id')", "y.location_id"),
    _integer("CONCAT(p,'.expected_quantity')", "x.expected_quantity"),
    _integer("CONCAT(p,'.difference')", "x.difference"),
    _maybe_text("CONCAT(p,'.discrepancy_id')", "x.discrepancy_id"),
]
_SUBJECT_LINE = (
    "(CASE NEW.event_type"
    " WHEN 'ADJUSTED' THEN (SELECT t.count_line_id FROM ledger_transaction t"
    " JOIN inventory_count_line y ON y.id=t.count_line_id WHERE t.command_id=NEW.command_id"
    " AND t.transaction_type='COUNT_ADJUSTMENT' AND y.count_id=NEW.count_id)"
    " WHEN 'RECOUNT_REQUESTED' THEN (SELECT q.line_id FROM inventory_count_recount_request q"
    " WHERE q.command_id=NEW.command_id AND q.count_id=NEW.count_id)"
    " ELSE NULL END)"
)
COUNT_EVENT_TRIGGER = _rewrite(
    _counts.COUNT_EVENT_TRIGGER,
    [
        (
            "r.command_type='INVENTORY_COUNT_CANCEL')))\n",
            "r.command_type='INVENTORY_COUNT_CANCEL') OR\n"
            f"  (NEW.event_type='RECONCILED' AND r.command_type='{RECONCILE}') OR\n"
            f"  (NEW.event_type='ADJUSTED' AND r.command_type='{ADJUST}') OR\n"
            f"  (NEW.event_type='RECOUNT_REQUESTED' AND r.command_type='{RECOUNT}')))\n",
        ),
        (
            "WHEN 'CANCELLED' THEN 'CANCELLED' ELSE 'OPEN' END)",
            "WHEN 'CANCELLED' THEN 'CANCELLED'\n"
            "  WHEN 'RECONCILED' THEN 'FINISHED' WHEN 'ADJUSTED' THEN 'FINISHED'\n"
            "  WHEN 'RECOUNT_REQUESTED' THEN 'FINISHED' ELSE 'OPEN' END)",
        ),
        (
            "AND IFNULL(json_length(NEW.snapshot) = 18, FALSE)",
            "AND IFNULL(json_length(NEW.snapshot) =\n"
            f"  IF(NEW.event_type IN {REVIEW_EVENTS}, 20, 18), FALSE)",
        ),
        (
            "OR ((NEW.event_type = 'LINES_RECORDED' OR k = 'SPOT') AND n = 0)",
            "OR ((NEW.event_type = 'LINES_RECORDED' OR (k = 'SPOT' AND NEW.event_type = 'FINISHED'))"
            " AND n = 0)",
        ),
        (
            "END WHILE;\nEND",
            "END WHILE;\n"
            f"IF NEW.event_type IN {REVIEW_EVENTS} THEN\n"
            " SET n = (SELECT COUNT(*) FROM inventory_count_line_result x\n"
            "  JOIN inventory_count_reconciliation q ON q.id=x.reconciliation_id\n"
            "  WHERE q.command_id=NEW.command_id AND q.count_id=NEW.count_id);\n"
            " IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.results'))='ARRAY'\n"
            "   AND json_length(NEW.snapshot,'$.results') = n, FALSE)\n"
            "  OR (NEW.event_type = 'RECONCILED' AND n <> (SELECT COUNT(*)\n"
            "   FROM inventory_count_line y WHERE y.count_id=NEW.count_id AND " + _CURRENT + "))\n"
            "  OR (NEW.event_type <> 'RECONCILED' AND n <> 0)\n"
            "  OR (NEW.event_type = 'RECONCILED') <>\n"
            "   IFNULL(json_type(json_extract(NEW.snapshot,'$.line_id'))='NULL', FALSE)\n"
            "  OR NOT "
            + _maybe_text("'$.line_id'", _SUBJECT_LINE)
            + "\n THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event results do not match';\n"
            " END IF;\n"
            " SET i = 0;\n"
            " SET prev_number = 0;\n"
            " WHILE i < n DO\n"
            "  SET p = CONCAT('$.results[', i, ']');\n"
            "  IF NOT EXISTS (SELECT 1 FROM inventory_count_line_result x\n"
            "   JOIN inventory_count_reconciliation q ON q.id=x.reconciliation_id\n"
            "   JOIN inventory_count_line y ON y.id=x.line_id\n"
            "   WHERE q.command_id=NEW.command_id AND y.line_number > prev_number\n"
            "   AND IFNULL(json_length(NEW.snapshot,p) = 6, FALSE)\n"
            "   AND " + "\n   AND ".join(_RESULT) + ")\n"
            "  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event results do not match';\n"
            "  END IF;\n"
            "  SET prev_number = json_extract(NEW.snapshot, CONCAT(p, '.line_number'));\n"
            "  SET i = i + 1;\n"
            " END WHILE;\n"
            "END IF;\n"
            "END",
        ),
    ],
)

COUNT_SQL = [
    "DROP TRIGGER `cya_inv_count_bu`",
    COUNT_UPDATE_TRIGGER,
    "DROP TRIGGER `cya_inv_count_evt_bi`",
    COUNT_EVENT_TRIGGER,
]
COUNT_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_count_evt_bi`",
    _counts.COUNT_EVENT_TRIGGER,
    "DROP TRIGGER `cya_inv_count_bu`",
    OLD_COUNT_UPDATE_TRIGGER,
]


# The ledger ---------------------------------------------------------------------------------

_LAST_ATTRIBUTION = (
    "     AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.replacement_id'))=NEW.id)))))"
)
_TRANSIT_END = (
    "THEN SIGNAL SQLSTATE '45000'\n"
    " SET MESSAGE_TEXT = 'stock moves in transit only by its two-stage transfer';\nEND IF;\n"
)
LEDGER_TRIGGER = _rewrite(
    _corrections.LEDGER_TRIGGER,
    [
        (
            "AND NEW.transaction_type <> 'CORRECTION'\n",
            "AND NEW.transaction_type NOT IN ('CORRECTION','COUNT_ADJUSTMENT')\n",
        ),
        (
            _LAST_ATTRIBUTION,
            _LAST_ATTRIBUTION[:-2] + "\n"
            f"  OR (r.command_type='{ADJUST}' AND NEW.transaction_type='COUNT_ADJUSTMENT'\n"
            "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id\n"
            "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.line_id'))=NEW.count_line_id)))",
        ),
        # A count adjustment line raises or lowers one stock group, with no other end.
        (
            "   OR (NEW.transaction_type = 'CORRECTION' AND EXISTS (SELECT 1\n",
            "   OR (NEW.transaction_type = 'COUNT_ADJUSTMENT' AND l.base_quantity <> 0\n"
            "    AND l.counterpart_location_id IS NULL)\n"
            "   OR (NEW.transaction_type = 'CORRECTION' AND EXISTS (SELECT 1\n",
        ),
        # A count adjustment is answered by a recount, never corrected (CNT-4).
        (
            "AND o.transaction_type NOT IN ('TRANSIT_SHORTFALL','PROPERTY_ASSIGN','PROPERTY_RETURN')",
            "AND o.transaction_type NOT IN ('TRANSIT_SHORTFALL','PROPERTY_ASSIGN','PROPERTY_RETURN',"
            "'COUNT_ADJUSTMENT')",
        ),
        (
            _TRANSIT_END,
            _TRANSIT_END
            + r"""IF (NEW.transaction_type='COUNT_ADJUSTMENT') <> (NEW.count_line_id IS NOT NULL)
 OR (NEW.count_line_id IS NOT NULL AND (NEW.line_count <> 1 OR NEW.effective_at <> NEW.recorded_at
  OR NOT EXISTS (SELECT 1 FROM ledger_line l
   JOIN inventory_count_line y ON y.id=NEW.count_line_id
   JOIN inventory_count c ON c.id=y.count_id
   WHERE l.ledger_transaction_id=NEW.id AND y.organization_id=NEW.organization_id
   AND c.status='FINISHED' AND """
            + _CURRENT
            + r"""
   AND l.location_id=y.location_id AND l.item_id=y.item_id AND l.variant_id <=> y.variant_id
   AND BINARY l.lot = BINARY y.lot AND l.expiry <=> y.expiry
   AND l.base_quantity=(SELECT x.difference FROM inventory_count_line_result x
    JOIN inventory_count_reconciliation n ON n.id=x.reconciliation_id
    WHERE x.line_id=y.id ORDER BY n.run_number DESC LIMIT 1))))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count adjustment brings its stock group to its reconciled count line';
END IF;
""",
        ),
    ],
)
if LEDGER_TRIGGER.count(f"r.command_type='{ADJUST}'") != 1:
    raise RuntimeError("count adjustment ledger trigger rewrite did not apply")
LEDGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _corrections.LEDGER_TRIGGER]


# Discrepancies ------------------------------------------------------------------------------

OLD_DISCREPANCY_INSERT = _old(_discrepancies, "cya_inv_discrepancy_bi")
OLD_DISCREPANCY_UPDATE = _old(_discrepancies, "cya_inv_discrepancy_bu")
OLD_DISCREPANCY_EVENT = _old(_discrepancies, "cya_inv_disc_evt_bi")
_VARIANT_END = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy variant mismatch'; END IF;\n"
)
DISCREPANCY_INSERT = _rewrite(
    OLD_DISCREPANCY_INSERT,
    [
        (
            _VARIANT_END,
            _VARIANT_END
            + rf"""IF NEW.source_count_line_id IS NOT NULL AND NOT EXISTS (SELECT 1
  FROM inventory_count_line y JOIN inventory_count c ON c.id=y.count_id
  JOIN command_receipt r ON r.organization_id=NEW.organization_id AND r.command_type='{RECONCILE}'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=c.id
   AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id)
  WHERE y.id=NEW.source_count_line_id AND y.organization_id=NEW.organization_id
  AND c.status='FINISHED' AND NEW.kind='COUNT_DIFFERENCE' AND NEW.opened_at=r.recorded_at
  AND NEW.location_id=y.location_id AND NEW.item_id <=> y.item_id
  AND NEW.variant_id <=> y.variant_id AND BINARY NEW.lot <=> BINARY y.lot
  AND NEW.expiry <=> y.expiry AND NEW.quantity IS NOT NULL)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count difference is opened by its count reconciliation';
END IF;
""",
        )
    ],
)
DISCREPANCY_UPDATE = _rewrite(
    OLD_DISCREPANCY_UPDATE,
    [
        (
            " OR NOT (NEW.source_transaction_id <=> OLD.source_transaction_id)\n",
            " OR NOT (NEW.source_transaction_id <=> OLD.source_transaction_id)\n"
            " OR NOT (NEW.source_count_line_id <=> OLD.source_count_line_id)\n",
        )
    ],
)
_LINKED_END = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked correction corrects a transaction';\n"
    "END IF;\n"
)
DISCREPANCY_EVENT = _rewrite(
    OLD_DISCREPANCY_EVENT,
    [
        (
            "    WHERE d.id=NEW.discrepancy_id AND t.command_id<>NEW.command_id)) OR\n",
            "    WHERE d.id=NEW.discrepancy_id AND t.command_id<>NEW.command_id)\n"
            "   AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id\n"
            f"    AND d.source_count_line_id IS NOT NULL AND r.command_type<>'{RECONCILE}')) OR\n",
        ),
        (
            "   AND r.command_type='INVENTORY_DISCREPANCY_LINK_CORRECTION')))\n",
            f"   AND r.command_type IN ('INVENTORY_DISCREPANCY_LINK_CORRECTION','{ADJUST}'))))\n",
        ),
        (
            " WHERE t.id=NEW.correction_transaction_id AND t.corrects_id IS NOT NULL)\n",
            " WHERE t.id=NEW.correction_transaction_id\n"
            " AND (t.corrects_id IS NOT NULL OR t.transaction_type='COUNT_ADJUSTMENT'))\n",
        ),
        (
            _LINKED_END,
            _LINKED_END
            + rf"""IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.command_type='{ADJUST}')
 AND NOT (NEW.event_type='CORRECTION_LINKED' AND EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN inventory_discrepancy d ON d.id=NEW.discrepancy_id
  WHERE t.id=NEW.correction_transaction_id AND t.command_id=NEW.command_id
  AND t.count_line_id=d.source_count_line_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count adjustment links the discrepancy of its own line';
END IF;
""",
        ),
    ],
)
DISCREPANCY_SQL = [
    "DROP TRIGGER `cya_inv_discrepancy_bi`",
    DISCREPANCY_INSERT,
    "DROP TRIGGER `cya_inv_discrepancy_bu`",
    DISCREPANCY_UPDATE,
    "DROP TRIGGER `cya_inv_disc_evt_bi`",
    DISCREPANCY_EVENT,
]
DISCREPANCY_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_disc_evt_bi`",
    OLD_DISCREPANCY_EVENT,
    "DROP TRIGGER `cya_inv_discrepancy_bu`",
    OLD_DISCREPANCY_UPDATE,
    "DROP TRIGGER `cya_inv_discrepancy_bi`",
    OLD_DISCREPANCY_INSERT,
]

SQL = [*NEW_TABLE_SQL, *COUNT_SQL, *LEDGER_SQL, *DISCREPANCY_SQL]
# The composite tenant foreign keys go first (in NEW_TABLE_REVERSE_SQL's drops of the new tables'
# statements): a surviving one would refuse 0058's column drops.
REVERSE_SQL = [
    *DISCREPANCY_REVERSE_SQL,
    *LEDGER_REVERSE_SQL,
    *COUNT_REVERSE_SQL,
    *NEW_TABLE_REVERSE_SQL,
]


def refuse_reverse_with_reconciliation(apps, schema_editor):
    """Refuse to reverse while reconciliations, results, recount requests, count adjustments,
    count-difference discrepancies, review events or their commands' receipts exist."""
    alias = schema_editor.connection.alias

    def rows(name):
        return apps.get_model("cya_inventory", name)._default_manager.using(alias)

    checks = (
        rows("InventoryCountReconciliation").exists(),
        rows("InventoryCountLineResult").exists(),
        rows("InventoryCountRecountRequest").exists(),
        rows("LedgerTransaction").filter(transaction_type="COUNT_ADJUSTMENT").exists(),
        rows("InventoryDiscrepancy").filter(source_count_line__isnull=False).exists(),
        rows("InventoryCountEvent")
        .filter(event_type__in=("RECONCILED", "ADJUSTED", "RECOUNT_REQUESTED"))
        .exists(),
        apps.get_model("cya_core", "CommandReceipt")
        .objects.using(alias)
        .filter(command_type__in=COMMAND_TYPES)
        .exists(),
    )
    if any(checks):
        raise RuntimeError(
            "cannot reverse count reconciliation while its records exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0063_count_reconciliation")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_reconciliation),
    ]
