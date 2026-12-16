"""Tenant references, the lifecycle of counts, their fixed opening worklist, append-only count
lines and history bound to their commands, and the INVENTORY_COUNT audit target (SPEC 10.10
CNT-1 to CNT-3, AUD-1, issue #598; MariaDB 11.8).

Counting never writes the ledger or a balance (CNT-2, CNT-3). The worklist
(``inventory_count_group``) is only the blind session worklist, a membership snapshot: it holds no
quantity and is not a reconciliation baseline. Issue #599 computes each line's expected quantity
from the ledger at that line's ``counted_at`` (CNT-4).

Renumbering note (#598): this migration and 0033_counts now follow 0032_supplier_rules (#675). The
audit rewrite below starts from 0031_withdrawal_rules (#590), the latest audit-target writer
(0032 changes no audit text), and the kept-target assert includes its withdrawal and destination
targets.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The snapshot helpers (#587).
_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
# The latest migration that extends the audit target (INVENTORY_WITHDRAWAL and
# INVENTORY_DESTINATION, #590).
_audit = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
# The CHECK on attribution roles (#611); no later migration through 0032 redefines it.
ROLES = importlib.import_module("cya.inventory.migrations.0025_property_rules").ROLES

KEPT_TARGETS = (
    "INVENTORY_DISCREPANCY",
    "INVENTORY_RECEIPT",
    "PROPERTY_ASSET",
    "RECEIPT_TYPE",
    "INVENTORY_WITHDRAWAL",
    "INVENTORY_DESTINATION",
)

AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    "'PROPERTY_ASSET','RECEIPT_TYPE','INVENTORY_WITHDRAWAL','INVENTORY_DESTINATION')",
    "'PROPERTY_ASSET','RECEIPT_TYPE','INVENTORY_WITHDRAWAL','INVENTORY_DESTINATION',"
    "'INVENTORY_COUNT')",
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM inventory_destination g WHERE g.id=NEW.target_id AND "
    "g.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM inventory_destination g WHERE g.id=NEW.target_id AND "
    "g.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_COUNT' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_count c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_COUNT'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_COUNT'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("count audit target rewrite did not apply")

_text = _receipts._text
_maybe_text = _receipts._maybe_text
_integer = _receipts._integer
_json = _receipts._json


def _at(var, field):
    return f"CONCAT({var},'.{field}')"


INSTANT = "'%Y-%m-%dT%H:%i:%s.%fZ'"
DATE = "'%Y-%m-%d'"

COMMAND_TYPES = (
    "INVENTORY_COUNT_OPEN",
    "INVENTORY_COUNT_RECORD",
    "INVENTORY_COUNT_FINISH",
    "INVENTORY_COUNT_CANCEL",
    "INVENTORY_SPOT_COUNT",
)

_HEADER = [
    _text("'$.kind'", "h.kind"),
    _text("'$.status'", "h.status"),
    _integer("'$.revision'", "h.revision"),
    _text("'$.location_id'", "h.location_id"),
    _text("'$.category'", "h.category"),
    _maybe_text("'$.item_id'", "h.item_id"),
    _maybe_text("'$.variant_id'", "h.variant_id"),
    _text("'$.title'", "h.title"),
    _text("'$.note'", "h.note"),
    _text("'$.opened_by_id'", "h.opened_by_id"),
    _text("'$.opened_at'", f"DATE_FORMAT(h.opened_at,{INSTANT})"),
    _maybe_text("'$.finished_by_id'", "h.finished_by_id"),
    _maybe_text("'$.finished_at'", f"DATE_FORMAT(h.finished_at,{INSTANT})"),
    _maybe_text("'$.cancelled_by_id'", "h.cancelled_by_id"),
    _maybe_text("'$.cancelled_at'", f"DATE_FORMAT(h.cancelled_at,{INSTANT})"),
    _text("'$.cancel_reason'", "h.cancel_reason"),
]
_GROUP = [
    _integer(_at("p", "group_number"), "g.group_number"),
    _text(_at("p", "group_id"), "g.id"),
    _text(_at("p", "balance_id"), "g.balance_id"),
    _text(_at("p", "location_id"), "g.location_id"),
    _text(_at("p", "item_id"), "g.item_id"),
    _maybe_text(_at("p", "variant_id"), "g.variant_id"),
    _text(_at("p", "lot"), "g.lot"),
    _maybe_text(_at("p", "expiry"), f"DATE_FORMAT(g.expiry,{DATE})"),
]
_LINE = [
    _text(_at("p", "line_id"), "x.id"),
    _integer(_at("p", "line_number"), "x.line_number"),
    _text(_at("p", "location_id"), "x.location_id"),
    _text(_at("p", "item_id"), "x.item_id"),
    _maybe_text(_at("p", "variant_id"), "x.variant_id"),
    _text(_at("p", "lot"), "x.lot"),
    _maybe_text(_at("p", "expiry"), f"DATE_FORMAT(x.expiry,{DATE})"),
    _integer(_at("p", "counted_quantity"), "x.counted_quantity"),
    _text(_at("p", "finding"), "x.finding"),
    _maybe_text(_at("p", "group_id"), "x.group_id"),
    _maybe_text(_at("p", "balance_id"), "x.balance_id"),
    _text(_at("p", "counter_id"), "x.actor_user_id"),
    _text(_at("p", "counted_at"), f"DATE_FORMAT(x.recorded_at,{INSTANT})"),
    _maybe_text(_at("p", "replaces_line_id"), "x.replaces_id"),
]

# AUD-1: the count history is append-only, one event per command, written last by that command.
# The OPENED event lists the whole worklist the session captured; every event lists exactly the
# lines its own command recorded, and the header as that command left it.
COUNT_EVENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_inv_count_evt_bi` BEFORE INSERT ON `inventory_count_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE prev_number INT DEFAULT 0;
DECLARE k VARCHAR(7);
DECLARE p VARCHAR(32);
SET k = (SELECT c.kind FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND k IS NOT NULL
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id AND (
  (NEW.event_type='OPENED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_OPEN') OR
  (NEW.event_type='LINES_RECORDED' AND k='SESSION'
   AND r.command_type='INVENTORY_COUNT_RECORD') OR
  (NEW.event_type='FINISHED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_FINISH') OR
  (NEW.event_type='FINISHED' AND k='SPOT' AND r.command_type='INVENTORY_SPOT_COUNT') OR
  (NEW.event_type='CANCELLED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_CANCEL')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_count_event e
 WHERE e.count_id=NEW.count_id)
 OR (NEW.sequence = 1) <> (NEW.event_type = IF(k='SPOT','FINISHED','OPENED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count h WHERE h.id=NEW.count_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'FINISHED' THEN 'FINISHED'
  WHEN 'CANCELLED' THEN 'CANCELLED' ELSE 'OPEN' END)
 AND IFNULL(json_length(NEW.snapshot) = 18, FALSE)
 AND """
    + "\n AND ".join(_HEADER)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event does not match its count';
END IF;
SET n = IF(NEW.event_type = 'OPENED',
 (SELECT COUNT(*) FROM inventory_count_group g WHERE g.count_id=NEW.count_id), 0);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.groups'))='ARRAY'
 AND json_length(NEW.snapshot,'$.groups') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event worklist does not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.groups[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_count_group g WHERE g.count_id=NEW.count_id
  AND g.group_number = i + 1 AND IFNULL(json_length(NEW.snapshot,p) = 8, FALSE)
  AND """
    + "\n  AND ".join(_GROUP)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event worklist does not match';
 END IF;
 SET i = i + 1;
END WHILE;
SET n = (SELECT COUNT(*) FROM inventory_count_line x WHERE x.count_id=NEW.count_id
 AND x.command_id=NEW.command_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
 OR ((NEW.event_type = 'LINES_RECORDED' OR k = 'SPOT') AND n = 0)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event lines do not match';
END IF;
SET i = 0;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_count_line x WHERE x.count_id=NEW.count_id
  AND x.command_id=NEW.command_id AND x.line_number > prev_number
  AND IFNULL(json_length(NEW.snapshot,p) = 14, FALSE)
  AND """
    + "\n  AND ".join(_LINE)
    + r""")
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event lines do not match';
 END IF;
 SET prev_number = json_extract(NEW.snapshot, CONCAT(p, '.line_number'));
 SET i = i + 1;
END WHILE;
END"""
)


def _in_flight(organization, target, commands, message, extra=""):
    """SQL refusing a write unless a command of ``commands`` naming the count ``target`` in its
    response is running now: its receipt is appended before its rows change and its event is
    written last, so a receipt without its event is the current command's (a refused command
    rolls back both, and every committed command has its event). A raw write outside a command
    finds none. ``extra`` adds conditions on that receipt ``r``."""
    types = ",".join(f"'{command}'" for command in commands)
    return (
        f"IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id={organization}\n"
        f" AND r.command_type IN ({types})\n"
        f" AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))={target}\n"
        f" AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id){extra})\n"
        f"THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


def _within_scope(location, message):
    """SQL refusing ``location`` unless it is the count's scope location or beneath it (STO-1):
    it walks up the parents from ``location``. Needs the variables ``cur``, ``scope``, ``depth``
    and ``scope`` set to the count's location."""
    return (
        f"SET cur = {location};\n"
        "SET depth = 0;\n"
        "WHILE cur IS NOT NULL AND cur <> scope AND depth < 1000 DO\n"
        " SET cur = (SELECT l.parent_id FROM storage_location l WHERE l.id=cur);\n"
        " SET depth = depth + 1;\n"
        "END WHILE;\n"
        "IF cur IS NULL OR cur <> scope\n"
        f"THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


# The item, variant and category narrowing of the count ``c`` for a row ``NEW`` (CNT-1).
_IN_SCOPE_TARGET = (
    "(c.item_id IS NULL OR c.item_id=NEW.item_id)"
    " AND (c.variant_id IS NULL OR c.variant_id <=> NEW.variant_id)"
    " AND (c.category = '' OR EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id"
    " AND BINARY i.category = BINARY c.category))"
)

# A row's location, item and variant can be counted: an active location that is not in transit;
# an inventory item that is not individually tracked property; a variant of that item, named
# whenever the item has variants (STO-3, CAT-2, CAT-3).
_COUNTABLE = (
    "EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id"
    " AND l.state='ACTIVE' AND l.kind <> 'IN_TRANSIT')"
    " AND EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND i.kind='INVENTORY'"
    " AND i.tracking_mode <> 'INDIVIDUAL')"
    " AND IF(NEW.variant_id IS NULL,"
    " NOT EXISTS (SELECT 1 FROM catalog_variant v WHERE v.item_id=NEW.item_id),"
    " EXISTS (SELECT 1 FROM catalog_variant v WHERE v.id=NEW.variant_id"
    " AND v.item_id=NEW.item_id))"
)

# The stock group ``b`` has the row's identity (LED-3): item, variant, location, lot, expiry.
_SAME_GROUP = (
    "b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id"
    " AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry"
)


def _append_only(table, name):
    return [
        (
            f"CREATE TRIGGER `{name}_bu` BEFORE UPDATE ON `{table}` "
            "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        ),
        (
            f"CREATE TRIGGER `{name}_bd` BEFORE DELETE ON `{table}` "
            "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        ),
    ]


SQL = [
    f"ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    # Tenant references: every reference stays in the agency.
    _tenant_fk("inventory_count", "location_id", "storage_location", "cya_inv_count_loc_org_fk"),
    _tenant_fk("inventory_count", "item_id", "catalog_item", "cya_inv_count_item_org_fk"),
    _tenant_fk("inventory_count", "variant_id", "catalog_variant", "cya_inv_count_variant_org_fk"),
    _tenant_fk("inventory_count", "opened_by_id", "user", "cya_inv_count_opener_org_fk"),
    _tenant_fk("inventory_count", "finished_by_id", "user", "cya_inv_count_finisher_org_fk"),
    _tenant_fk("inventory_count", "cancelled_by_id", "user", "cya_inv_count_canceller_org_fk"),
    _tenant_fk(
        "inventory_count_group", "count_id", "inventory_count", "cya_inv_count_group_count_org_fk"
    ),
    _tenant_fk(
        "inventory_count_group", "balance_id", "stock_balance", "cya_inv_count_group_bal_org_fk"
    ),
    _tenant_fk(
        "inventory_count_group", "location_id", "storage_location", "cya_inv_count_group_loc_org_fk"
    ),
    _tenant_fk(
        "inventory_count_group", "item_id", "catalog_item", "cya_inv_count_group_item_org_fk"
    ),
    _tenant_fk(
        "inventory_count_group", "variant_id", "catalog_variant", "cya_inv_count_group_var_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line", "count_id", "inventory_count", "cya_inv_count_line_count_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line", "command_id", "command_receipt", "cya_inv_count_line_cmd_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line", "location_id", "storage_location", "cya_inv_count_line_loc_org_fk"
    ),
    _tenant_fk("inventory_count_line", "item_id", "catalog_item", "cya_inv_count_line_item_org_fk"),
    _tenant_fk(
        "inventory_count_line", "variant_id", "catalog_variant", "cya_inv_count_line_var_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line",
        "group_id",
        "inventory_count_group",
        "cya_inv_count_line_group_org_fk",
    ),
    _tenant_fk(
        "inventory_count_line", "balance_id", "stock_balance", "cya_inv_count_line_bal_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line", "actor_user_id", "user", "cya_inv_count_line_counter_org_fk"
    ),
    _tenant_fk(
        "inventory_count_line",
        "replaces_id",
        "inventory_count_line",
        "cya_inv_count_line_repl_org_fk",
    ),
    _tenant_fk(
        "inventory_count_event", "count_id", "inventory_count", "cya_inv_count_evt_count_org_fk"
    ),
    _tenant_fk(
        "inventory_count_event", "command_id", "command_receipt", "cya_inv_count_evt_command_org_fk"
    ),
    _tenant_fk("inventory_count_event", "actor_user_id", "user", "cya_inv_count_evt_actor_org_fk"),
    "ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_snapshot` "
    "CHECK (json_type(`snapshot`) = 'OBJECT')",
    f"ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_roles` CHECK {ROLES}",
    "ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_custom` "
    "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    # CNT-1: a session is opened, and a spot count recorded and finished, only by its command,
    # by that command's actor at its instant, at revision 1, over an active scope location that
    # is not in transit; a narrowing item is countable stock and a variant is of that item.
    r"""CREATE TRIGGER `cya_inv_count_bi` BEFORE INSERT ON `inventory_count`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "NEW.id",
        ("INVENTORY_COUNT_OPEN", "INVENTORY_SPOT_COUNT"),
        "a count is opened only by its command",
        "\n AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at"
        "\n AND r.command_type=IF(NEW.kind='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_OPEN')",
    )
    + r"""IF NEW.revision <> 1 OR NEW.status <> IF(NEW.kind='SPOT','FINISHED','OPEN')
 OR (NEW.kind='SPOT' AND (NOT (NEW.finished_by_id <=> NEW.opened_by_id)
  OR NOT (NEW.finished_at <=> NEW.opened_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count starts open, a spot count finished';
END IF;
IF NOT EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id
 AND l.state='ACTIVE' AND l.kind <> 'IN_TRANSIT')
 OR (NEW.item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
  AND i.kind='INVENTORY' AND i.tracking_mode <> 'INDIVIDUAL'))
 OR (NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count scope is countable stock'; END IF;
END""",
    # A session is finished or cancelled once, by its command's actor at its instant, moving the
    # revision by one; its scope, title, note and opening never change. A spot count never
    # changes.
    r"""CREATE TRIGGER `cya_inv_count_bu` BEFORE UPDATE ON `inventory_count`
FOR EACH ROW BEGIN
"""
    + _in_flight(
        "NEW.organization_id",
        "NEW.id",
        ("INVENTORY_COUNT_FINISH", "INVENTORY_COUNT_CANCEL"),
        "a count changes only by its command",
        "\n AND ((NEW.status='FINISHED' AND r.command_type='INVENTORY_COUNT_FINISH'"
        "\n  AND r.actor_user_id <=> NEW.finished_by_id AND r.recorded_at <=> NEW.finished_at)"
        "\n OR (NEW.status='CANCELLED' AND r.command_type='INVENTORY_COUNT_CANCEL'"
        "\n  AND r.actor_user_id <=> NEW.cancelled_by_id AND r.recorded_at <=> NEW.cancelled_at))",
    )
    + r"""IF OLD.status <> 'OPEN' OR OLD.kind <> 'SESSION' OR NEW.status = 'OPEN'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an open session is finished or cancelled';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (BINARY NEW.category <=> BINARY OLD.category)
 OR NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (BINARY NEW.title <=> BINARY OLD.title) OR NOT (BINARY NEW.note <=> BINARY OLD.note)
 OR NOT (NEW.opened_by_id <=> OLD.opened_by_id) OR NOT (NEW.opened_at <=> OLD.opened_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count scope and opening are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count revision mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_inv_count_bd` BEFORE DELETE ON `inventory_count` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'counts are never deleted'"
    ),
    # CNT-2: the worklist is written only by the command opening its session, numbered from 1,
    # each row one stock group of the agency within the scope, with that group's identity. It is
    # a membership snapshot only (no quantity, not a reconciliation baseline) and never changes.
    r"""CREATE TRIGGER `cya_inv_count_group_bi` BEFORE INSERT ON `inventory_count_group`
FOR EACH ROW BEGIN
DECLARE cur CHAR(36);
DECLARE scope CHAR(36);
DECLARE depth INT DEFAULT 0;
"""
    + _in_flight(
        "NEW.organization_id",
        "NEW.count_id",
        ("INVENTORY_COUNT_OPEN",),
        "a count worklist is written only when its session opens",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND """
    + _IN_SCOPE_TARGET
    + r""")
 OR NEW.group_number <> (SELECT COALESCE(MAX(g.group_number),0)+1 FROM inventory_count_group g
  WHERE g.count_id=NEW.count_id)
 OR NOT EXISTS (SELECT 1 FROM stock_balance b WHERE b.id=NEW.balance_id
  AND b.organization_id=NEW.organization_id AND """
    + _SAME_GROUP
    + r""")
 OR NOT ("""
    + _COUNTABLE
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a worklist row is a stock group in scope';
END IF;
SET scope = (SELECT c.location_id FROM inventory_count c WHERE c.id=NEW.count_id);
"""
    + _within_scope("NEW.location_id", "a worklist row is a stock group in scope")
    + "END",
    *_append_only("inventory_count_group", "cya_inv_count_group"),
    # CNT-1: a line is written only by the recording command of an open session, or by the spot
    # count command as its count's one line, attributed to that command's actor and instant,
    # numbered next, within the scope, of countable stock. A worklist line has its group's
    # identity; a line without one is UNEXPECTED and names no worklist group of that identity; a
    # spot line is COUNTED exactly when it names the existing stock group. A named stock group has
    # the line's identity, and a correction replaces an earlier line of the same count once,
    # keeping its stock group (identity, worklist group and balance); its finding may change
    # between COUNTED and NOT_FOUND on a worklist group, and UNEXPECTED stays UNEXPECTED.
    r"""CREATE TRIGGER `cya_inv_count_line_bi` BEFORE INSERT ON `inventory_count_line`
FOR EACH ROW BEGIN
DECLARE cur CHAR(36);
DECLARE scope CHAR(36);
DECLARE depth INT DEFAULT 0;
DECLARE k VARCHAR(7);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_RECORD','INVENTORY_SPOT_COUNT')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line is written only by its command';
END IF;
SET k = (SELECT c.kind FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id
 AND ((c.kind='SESSION' AND c.status='OPEN') OR (c.kind='SPOT' AND NOT EXISTS (
  SELECT 1 FROM inventory_count_line y WHERE y.count_id=NEW.count_id))));
IF k IS NULL OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type=IF(k='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_RECORD'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count lines are recorded only while open';
END IF;
IF NEW.line_number <> (SELECT COALESCE(MAX(y.line_number),0)+1 FROM inventory_count_line y
 WHERE y.count_id=NEW.count_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count line number mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id AND """
    + _IN_SCOPE_TARGET
    + r""")
 OR NOT ("""
    + _COUNTABLE
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line is countable stock in scope';
END IF;
SET scope = (SELECT c.location_id FROM inventory_count c WHERE c.id=NEW.count_id);
"""
    + _within_scope("NEW.location_id", "a count line is countable stock in scope")
    + r"""IF (NEW.group_id IS NOT NULL AND (k = 'SPOT' OR NOT EXISTS (
  SELECT 1 FROM inventory_count_group b WHERE b.id=NEW.group_id AND b.count_id=NEW.count_id
  AND """
    + _SAME_GROUP
    + r""")))
 OR (NEW.group_id IS NULL AND k = 'SESSION' AND EXISTS (
  SELECT 1 FROM inventory_count_group b WHERE b.count_id=NEW.count_id AND """
    + _SAME_GROUP
    + r"""))
 OR (k = 'SESSION' AND (NEW.group_id IS NULL) <> (NEW.finding = 'UNEXPECTED'))
 OR (k = 'SPOT' AND (NEW.finding = 'COUNTED') <> (NEW.balance_id IS NOT NULL))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line finding does not match';
END IF;
IF NEW.balance_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM stock_balance b
 WHERE b.id=NEW.balance_id AND b.organization_id=NEW.organization_id AND """
    + _SAME_GROUP
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line group does not match'; END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_count_line y
 WHERE y.id=NEW.replaces_id AND y.count_id=NEW.count_id AND y.line_number < NEW.line_number)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a correction replaces a line of its count';
END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_count_line y
 WHERE y.id=NEW.replaces_id AND y.location_id=NEW.location_id AND y.item_id=NEW.item_id
 AND y.variant_id <=> NEW.variant_id AND BINARY y.lot <=> BINARY NEW.lot
 AND y.expiry <=> NEW.expiry AND y.group_id <=> NEW.group_id
 AND y.balance_id <=> NEW.balance_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a correction keeps the stock group of the line it replaces';
END IF;
END""",
    *_append_only("inventory_count_line", "cya_inv_count_line"),
    COUNT_EVENT_TRIGGER,
    *_append_only("inventory_count_event", "cya_inv_count_evt"),
    # STO-2, CNT-1: an open session's scope is fixed. A location's parent changes only when no
    # open session's scope location is an ancestor of it before the move and not after, or after
    # and not before (the symmetric difference of the two ancestor chains): a session scoped at
    # the location, beneath it or at a common ancestor keeps the same subtree. Nor is a location
    # within an open session's scope (itself or an ancestor is the scope location) retired or
    # restored, nor one created beneath it: no location joins or leaves the scope.
    r"""CREATE TRIGGER `cya_storage_location_count_bi` BEFORE INSERT ON `storage_location`
FOR EACH ROW BEGIN
DECLARE a CHAR(36);
DECLARE d1 INT DEFAULT 0;
SET a = NEW.parent_id;
WHILE a IS NOT NULL AND d1 < 1000 DO
 IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
  AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location joins an open count scope';
 END IF;
 SET a = (SELECT l.parent_id FROM storage_location l WHERE l.id=a);
 SET d1 = d1 + 1;
END WHILE;
END""",
    r"""CREATE TRIGGER `cya_storage_location_count_bu` BEFORE UPDATE ON `storage_location`
FOR EACH ROW BEGIN
DECLARE a CHAR(36);
DECLARE b CHAR(36);
DECLARE found INT DEFAULT 0;
DECLARE pass INT DEFAULT 0;
DECLARE d1 INT DEFAULT 0;
DECLARE d2 INT DEFAULT 0;
IF NOT (OLD.parent_id <=> NEW.parent_id) AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN') THEN
 WHILE pass < 2 DO
  SET a = IF(pass = 0, OLD.parent_id, NEW.parent_id);
  SET d1 = 0;
  WHILE a IS NOT NULL AND d1 < 1000 DO
   IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
    AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
    SET b = IF(pass = 0, NEW.parent_id, OLD.parent_id);
    SET found = 0;
    SET d2 = 0;
    WHILE b IS NOT NULL AND found = 0 AND d2 < 1000 DO
     IF b = a THEN SET found = 1; END IF;
     SET b = (SELECT l.parent_id FROM storage_location l WHERE l.id=b);
     SET d2 = d2 + 1;
    END WHILE;
    IF found = 0 THEN
     SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a move would change an open count scope';
    END IF;
   END IF;
   SET a = (SELECT l.parent_id FROM storage_location l WHERE l.id=a);
   SET d1 = d1 + 1;
  END WHILE;
  SET pass = pass + 1;
 END WHILE;
END IF;
IF NOT (OLD.state <=> NEW.state) THEN
 SET a = NEW.id;
 SET d1 = 0;
 WHILE a IS NOT NULL AND d1 < 1000 DO
  IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
   AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a location in an open count scope keeps its state';
  END IF;
  SET a = IF(d1 = 0, NEW.parent_id, (SELECT l.parent_id FROM storage_location l WHERE l.id=a));
  SET d1 = d1 + 1;
 END WHILE;
END IF;
END""",
    # CNT-1: no countable item (inventory, not individual property) is created while an open
    # session counts all items or its category; an item-scoped session never covers a new item.
    r"""CREATE TRIGGER `cya_catalog_item_count_bi` BEFORE INSERT ON `catalog_item`
FOR EACH ROW BEGIN
IF NEW.kind = 'INVENTORY' AND NOT (NEW.tracking_mode <=> 'INDIVIDUAL')
 AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND c.item_id IS NULL AND (c.category='' OR c.category=BINARY NEW.category))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no countable item joins an open count scope';
END IF;
END""",
    # CNT-1: no variant is created for an item an open session covers (all items, that item, or
    # its category): a variant is a new countable identity.
    r"""CREATE TRIGGER `cya_catalog_variant_count_bi` BEFORE INSERT ON `catalog_variant`
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM inventory_count c JOIN catalog_item i ON i.id=NEW.item_id
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND (c.item_id=NEW.item_id OR (c.item_id IS NULL
  AND (c.category='' OR c.category=BINARY i.category))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no variant joins an open count scope';
END IF;
END""",
    # CNT-1: an item's category does not move into or out of an open session's category scope,
    # and an item an open session covers (all items, that item, or its old or new category)
    # keeps the kind and tracking mode that decide whether it is countable.
    r"""CREATE TRIGGER `cya_catalog_item_count_bu` BEFORE UPDATE ON `catalog_item`
FOR EACH ROW BEGIN
IF NOT (BINARY OLD.category <=> BINARY NEW.category) AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND c.category <> '' AND (c.category=BINARY OLD.category OR c.category=BINARY NEW.category))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an open count scopes this category';
END IF;
IF (NOT (OLD.kind <=> NEW.kind) OR NOT (OLD.tracking_mode <=> NEW.tracking_mode))
 AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND (c.item_id=NEW.id OR (c.item_id IS NULL AND (c.category='' OR c.category=BINARY OLD.category
  OR c.category=BINARY NEW.category))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an open count covers this item';
END IF;
END""",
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


def refuse_reverse_with_count_rows(apps, schema_editor):
    """Refuse to reverse while counts, their worklists, lines or history, audit events of the
    INVENTORY_COUNT target or command receipts of the count commands exist: dropping them would
    orphan the ids that append-only history names."""
    alias = schema_editor.connection.alias
    for name in (
        "InventoryCount",
        "InventoryCountGroup",
        "InventoryCountLine",
        "InventoryCountEvent",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse counts while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="INVENTORY_COUNT").exists():
        raise RuntimeError(
            "cannot reverse counts while audit events refer to a count; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse counts while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    # Renumbering note (#598): follows 0033_counts, which follows 0032_supplier_rules (#675).
    dependencies = [("cya_inventory", "0033_counts")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_count_rows),
    ]
