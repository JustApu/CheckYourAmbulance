"""Guided ledger corrections and hold restoration (SPEC 10.9 LCR-1 to LCR-4, 10.8 MOV-12, 10.7
LED-1, issue #596; MariaDB 11.8).

- The ledger: a CORRECTION transaction names the transaction it corrects (``corrects``) and each
  of its lines the line it takes back (``reverses_line``): a line of that transaction, in the same
  stock group, with the opposite sign and the same other end. A transfer leg is taken back with
  its pair, as a transfer posts it. What a line's reversals take back never exceeds the line. A
  replacement is a transaction of the corrected one's type that names it too. Only the
  ``INVENTORY_CORRECT`` command posts either, named in its response (``correction_id``,
  ``replacement_id``), at the corrected transaction's effective instant. Two-stage transfer legs,
  transit shortfalls and property issues and returns are not corrected here (SPEC 18.6.0, OQ-111).
- Holds: a correction that takes back a disposition gives the held units it disposed back to
  their hold (RESTORED, linked to the DISPOSED event), unless the hold has been released; a
  correction that takes that back again writes UNRESTORED, linked to the RESTORED event. Both
  belong to a running ``INVENTORY_CORRECT`` command whose CORRECTION line in the hold's stock group
  traces back to the disposition (RESTORED) or reverses the restoring correction (UNRESTORED).
  Per DISPOSED event, restored less unrestored never exceeds what it disposed; per RESTORED event,
  unrestored never exceeds what it restored; a quantity hold's outstanding amount is its quantity
  less released, disposed and unrestored, plus restored, and never below zero.
- The audit target LEDGER_CORRECTION is a CORRECTION transaction.

The rewritten triggers' earlier text comes from 0051_two_stage_transfer_rules (the ledger) and
0053_stock_hold_rules (hold events and the audit target), and reversing restores it.
"""

import importlib

from django.db import migrations

_transfers = importlib.import_module("cya.inventory.migrations.0051_two_stage_transfer_rules")
_holds = importlib.import_module("cya.inventory.migrations.0053_stock_hold_rules")
_audit = importlib.import_module("cya.inventory.migrations.0055_property_condition_incident_rules")
_rewrite = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")._rewrite
_tenant_fk = _holds._tenant_fk

COMMAND = "INVENTORY_CORRECT"
COMMAND_TYPES = (COMMAND, "INVENTORY_CORRECTION_RECONCILE")
# SPEC 18.6.0: corrected by their own workflows, never here.
NOT_CORRECTABLE_TYPES = ("TRANSIT_SHORTFALL", "PROPERTY_ASSIGN", "PROPERTY_RETURN")
NOT_CORRECTABLE_COMMANDS = (
    "INVENTORY_TRANSFER_DISPATCH",
    "INVENTORY_TRANSFER_RECEIVE",
    "INVENTORY_TRANSFER_CLOSE",
)


def _quoted(values):
    return ",".join(f"'{value}'" for value in values)


# The ledger ---------------------------------------------------------------------------------

_LEDGER_POST = (
    "AND r.recorded_at=NEW.recorded_at AND ((r.command_type='LEDGER_POST'\n"
    "   AND NEW.transaction_type NOT IN ('PROPERTY_ASSIGN','PROPERTY_RETURN'))"
)
_LAST_ATTRIBUTION = (
    "  OR (r.command_type='INVENTORY_TRANSFER_CLOSE' AND NEW.transaction_type='TRANSIT_SHORTFALL'\n"
    "   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)))"
)
_SHAPES = (
    "   OR (NEW.transaction_type = 'TRANSIT_SHORTFALL' AND l.base_quantity < 0\n"
    "    AND l.counterpart_location_id IS NULL AND EXISTS (SELECT 1 FROM storage_location s\n"
    "     WHERE s.id=l.location_id AND s.kind='IN_TRANSIT'))\n"
)
_FIT = (
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = "
    "'ledger transaction lines are incomplete or do not fit';\nEND IF;\n"
)
LEDGER_TRIGGER = _rewrite(
    _transfers.LEDGER_TRIGGER,
    [
        # A direct posting never corrects anything.
        (
            _LEDGER_POST,
            _LEDGER_POST[:-1] + " AND NEW.transaction_type <> 'CORRECTION'\n"
            "   AND NEW.corrects_id IS NULL)",
        ),
        (
            _LAST_ATTRIBUTION,
            _LAST_ATTRIBUTION[:-2]
            + "\n"
            + f"  OR (r.command_type='{COMMAND}' AND NEW.corrects_id IS NOT NULL\n"
            "   AND ((NEW.transaction_type='CORRECTION'\n"
            "     AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.correction_id'))=NEW.id)\n"
            "    OR (NEW.transaction_type<>'CORRECTION'\n"
            "     AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.replacement_id'))=NEW.id)))))",
        ),
        # LCR-1: a CORRECTION line takes back part or all of one line of the corrected
        # transaction, in its stock group, with the opposite sign and the same other end; a
        # transfer leg is taken back with its pair, as a transfer posts it.
        (
            _SHAPES,
            _SHAPES + "   OR (NEW.transaction_type = 'CORRECTION' AND EXISTS (SELECT 1\n"
            "     FROM ledger_line o WHERE o.id=l.reverses_line_id\n"
            "     AND o.ledger_transaction_id=NEW.corrects_id AND o.balance_id=l.balance_id\n"
            "     AND SIGN(o.base_quantity)=-SIGN(l.base_quantity)\n"
            "     AND o.counterpart_location_id <=> l.counterpart_location_id)\n"
            "    AND (l.counterpart_location_id IS NULL OR EXISTS (SELECT 1 FROM ledger_line m\n"
            "     WHERE m.ledger_transaction_id=NEW.id AND m.location_id=l.counterpart_location_id\n"
            "     AND m.counterpart_location_id=l.location_id AND m.base_quantity=-l.base_quantity\n"
            "     AND m.item_id=l.item_id AND m.variant_id <=> l.variant_id AND m.lot=l.lot\n"
            "     AND m.expiry <=> l.expiry)))\n",
        ),
        (
            _FIT,
            _FIT
            + r"""IF EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
  AND (l.reverses_line_id IS NULL) = (NEW.transaction_type='CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a correction line takes back a line';
END IF;
IF EXISTS (SELECT 1 FROM ledger_line l JOIN ledger_line o ON o.id=l.reverses_line_id
  WHERE l.ledger_transaction_id=NEW.id AND ABS(o.base_quantity) < ABS((SELECT SUM(x.base_quantity)
   FROM ledger_line x WHERE x.reverses_line_id=o.id AND (x.ledger_transaction_id=NEW.id
    OR EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=x.ledger_transaction_id)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a correction takes back more than its line';
END IF;
IF (NEW.corrects_id IS NOT NULL) <> EXISTS (SELECT 1 FROM command_receipt r
  WHERE r.id=NEW.command_id AND r.command_type='"""
            + COMMAND
            + r"""')
 OR (NEW.corrects_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger_transaction o
  JOIN command_receipt c ON c.id=o.command_id
  WHERE o.id=NEW.corrects_id AND o.organization_id=NEW.organization_id
  AND o.effective_at=NEW.effective_at
  AND o.transaction_type NOT IN ("""
            + _quoted(NOT_CORRECTABLE_TYPES)
            + r""")
  AND c.command_type NOT IN ("""
            + _quoted(NOT_CORRECTABLE_COMMANDS)
            + r""")
  AND (NEW.transaction_type='CORRECTION' OR NEW.transaction_type=o.transaction_type)))
 OR (NEW.corrects_id IS NOT NULL AND NEW.reason NOT REGEXP '[^[:space:]]')
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a correction names a correctable transaction at its instant, with a reason';
END IF;
""",
        ),
    ],
)
if (
    LEDGER_TRIGGER.count(f"  OR (r.command_type='{COMMAND}' AND NEW.transaction_type=") != 0
    or LEDGER_TRIGGER.count(f"r.command_type='{COMMAND}'") != 2
):
    raise RuntimeError("ledger correction trigger rewrite did not apply")
LEDGER_TRIGGER_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", LEDGER_TRIGGER]
LEDGER_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_ledger_txn_bi`", _transfers.LEDGER_TRIGGER]


# Hold events --------------------------------------------------------------------------------

# The running command's CORRECTION lines in the hold's stock group.
_CORRECTION_LINES = (
    "SELECT l.id, l.reverses_line_id, l.base_quantity FROM ledger_line l\n"
    "   JOIN ledger_transaction t ON t.id=l.ledger_transaction_id\n"
    "   WHERE t.command_id=NEW.command_id AND t.transaction_type='CORRECTION'\n"
    "    AND l.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id)"
)
_HOLD_COMMANDS = (
    "'STOCK_HOLD_PLACE','STOCK_HOLD_RELEASE','INVENTORY_DISPOSITION_POST','LEDGER_POST'"
)
_HOLD_CONSUMED = (
    " IF NEW.quantity IS NULL OR NEW.quantity<1 OR (\n"
    "  SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e\n"
    "   WHERE e.hold_id=NEW.hold_id AND e.event_type IN ('RELEASED','DISPOSED'))\n"
    "  + NEW.quantity > (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id)\n"
)
_HOLD_LAST_BRANCH = (
    " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal exceeds its disposed stock';\n"
    " END IF;\n"
    "END IF;\n"
)
HOLD_EVENT_TRIGGER = _rewrite(
    _holds.HOLD_EVENT_TRIGGER,
    [
        (_HOLD_COMMANDS, _HOLD_COMMANDS + f",'{COMMAND}'"),
        (
            "IF NEW.event_type IN ('RELEASED','DISPOSED')\n",
            "IF NEW.event_type IN ('RELEASED','DISPOSED','UNRESTORED')\n",
        ),
        (
            _HOLD_CONSUMED,
            " IF NEW.quantity IS NULL OR NEW.quantity<1 OR (\n"
            "  SELECT IFNULL(SUM(CASE WHEN e.event_type='RESTORED' THEN -e.quantity\n"
            "   ELSE e.quantity END),0) FROM stock_hold_event e\n"
            "   WHERE e.hold_id=NEW.hold_id\n"
            "    AND e.event_type IN ('RELEASED','DISPOSED','RESTORED','UNRESTORED'))\n"
            "  + NEW.quantity > (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id)\n",
        ),
        (
            _HOLD_LAST_BRANCH,
            _HOLD_LAST_BRANCH[: -len("END IF;\n")]
            + r"""ELSEIF NEW.event_type IN ('RESTORED','UNRESTORED') THEN
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)<>'QUANTITY'
  OR NEW.quantity IS NULL OR NEW.quantity<1
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only quantity holds are restored'; END IF;
 IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
  OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
   AND r.command_type='"""
            + COMMAND
            + r"""')
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration needs a running correction';
 END IF;
END IF;
IF NEW.event_type='RESTORED' THEN
 IF EXISTS (SELECT 1 FROM stock_hold_event e WHERE e.hold_id=NEW.hold_id
  AND e.event_type='RELEASED')
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a released hold is not restored'; END IF;
 IF NOT EXISTS (
  WITH RECURSIVE chain (id, reverses_line_id) AS (
   SELECT c.id, c.reverses_line_id FROM ("""
            + _CORRECTION_LINES
            + r""") c
    WHERE c.base_quantity > 0
   UNION ALL SELECT x.id, x.reverses_line_id FROM ledger_line x JOIN chain ON x.id=chain.reverses_line_id)
  SELECT 1 FROM chain JOIN ledger_line o ON o.id=chain.id
   JOIN ledger_transaction t ON t.id=o.ledger_transaction_id
   JOIN stock_hold_event d ON d.id=NEW.restores_event_id
   WHERE chain.reverses_line_id IS NULL AND t.transaction_type='DISPOSITION'
    AND t.command_id=d.command_id AND d.hold_id=NEW.hold_id AND d.event_type='DISPOSED'
    AND o.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration takes back its disposition';
 END IF;
 IF (SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e
      WHERE e.restores_event_id=NEW.restores_event_id AND e.event_type='RESTORED')
  - (SELECT IFNULL(SUM(u.quantity),0) FROM stock_hold_event u JOIN stock_hold_event e
      ON e.id=u.restores_event_id
      WHERE e.restores_event_id=NEW.restores_event_id AND u.event_type='UNRESTORED')
  + NEW.quantity > (SELECT d.quantity FROM stock_hold_event d WHERE d.id=NEW.restores_event_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration exceeds its disposal';
 END IF;
ELSEIF NEW.event_type='UNRESTORED' THEN
 IF NOT EXISTS (SELECT 1 FROM ("""
            + _CORRECTION_LINES
            + r""") c
   JOIN ledger_line o ON o.id=c.reverses_line_id
   JOIN ledger_transaction t ON t.id=o.ledger_transaction_id
   JOIN stock_hold_event e ON e.id=NEW.restores_event_id
   WHERE c.base_quantity < 0 AND t.transaction_type='CORRECTION' AND t.command_id=e.command_id
    AND e.hold_id=NEW.hold_id AND e.event_type='RESTORED')
 THEN SIGNAL SQLSTATE '45000'
  SET MESSAGE_TEXT = 'a hold unrestoration takes back its restoring correction';
 END IF;
 IF (SELECT IFNULL(SUM(u.quantity),0) FROM stock_hold_event u
      WHERE u.restores_event_id=NEW.restores_event_id AND u.event_type='UNRESTORED')
  + NEW.quantity > (SELECT e.quantity FROM stock_hold_event e WHERE e.id=NEW.restores_event_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold unrestoration exceeds its restoration';
 END IF;
ELSEIF NEW.restores_event_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a restoration names a hold event';
END IF;
""",
        ),
    ],
)
HOLD_TRIGGER_SQL = ["DROP TRIGGER `cya_stock_hold_event_bi`", HOLD_EVENT_TRIGGER]
HOLD_TRIGGER_REVERSE_SQL = ["DROP TRIGGER `cya_stock_hold_event_bi`", _holds.HOLD_EVENT_TRIGGER]


# The audit target ---------------------------------------------------------------------------

KEPT_TARGETS = (*_audit.KEPT_TARGETS, *_audit.TARGETS)
AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    "'PROPERTY_INCIDENT')", "'PROPERTY_INCIDENT','LEDGER_CORRECTION')"
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM property_incident pi WHERE pi.id=NEW.target_id AND "
    "pi.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM property_incident pi WHERE pi.id=NEW.target_id AND "
    "pi.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'LEDGER_CORRECTION' AND NOT EXISTS (\n"
    " SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id AND t.transaction_type='CORRECTION')) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'LEDGER_CORRECTION'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'LEDGER_CORRECTION'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("ledger correction audit target rewrite did not apply")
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

_TENANT_FKS = (
    ("ledger_line", "reverses_line_id", "ledger_line", "ledger_line_reverses_org_fk"),
    ("stock_hold_event", "restores_event_id", "stock_hold_event", "stock_hold_evt_restores_org_fk"),
)
SQL = [
    *(_tenant_fk(*fk) for fk in _TENANT_FKS),
    *LEDGER_TRIGGER_SQL,
    *HOLD_TRIGGER_SQL,
    *AUDIT_SQL,
]
# The composite tenant foreign keys go first: a surviving one would refuse 0056's column drops.
REVERSE_SQL = [
    *(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`" for table, _c, _t, name in _TENANT_FKS),
    # InnoDB keeps the index it created for each foreign key; drop it too (#703).
    *(
        f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`"
        for table, _c, _t, name in _TENANT_FKS
    ),
    *AUDIT_REVERSE_SQL,
    *HOLD_TRIGGER_REVERSE_SQL,
    *LEDGER_TRIGGER_REVERSE_SQL,
]


def refuse_reverse_with_corrections(apps, schema_editor):
    """Refuse to drop corrections while any correction, restoration or their commands exist."""
    alias = schema_editor.connection.alias
    transactions = apps.get_model("cya_inventory", "LedgerTransaction")._default_manager.using(
        alias
    )
    if (
        transactions.filter(transaction_type="CORRECTION").exists()
        or transactions.filter(corrects__isnull=False).exists()
    ):
        raise RuntimeError(
            "cannot reverse ledger corrections while corrections are posted; "
            "restore a backup or rebuild the database instead"
        )
    lines = apps.get_model("cya_inventory", "LedgerLine")._default_manager.using(alias)
    if lines.filter(reverses_line__isnull=False).exists():
        raise RuntimeError("cannot reverse ledger corrections while correction lines exist")
    events = apps.get_model("cya_inventory", "StockHoldEvent")._default_manager.using(alias)
    if events.filter(event_type__in=("RESTORED", "UNRESTORED")).exists():
        raise RuntimeError("cannot reverse ledger corrections while hold restorations exist")
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="LEDGER_CORRECTION").exists():
        raise RuntimeError("cannot reverse ledger corrections while audit events refer to them")
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError("cannot reverse ledger corrections while correction receipts exist")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0056_ledger_corrections")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_corrections),
    ]
