"""Tenant references, command-bound writes and append-only rows of property assignments, their
history and default return policies; the asset history learns the assignment commands; and the
PROPERTY_ASSIGNMENT and PROPERTY_RETURN_POLICY audit targets (SPEC 10.13 PROP-2, PROP-5, PROP-6,
AUD-1, issue #613 part A; MariaDB 11.8).

Renumbering note (#613): this migration and 0042_property_assignments (formerly 0040 and 0039)
follow main's 0041_document_creator_rules. The audit rewrite below starts from the latest
audit-target writer, 0040_disposition_rules (#594), with KEPT_TARGETS extended to match. The
asset-event and asset-row triggers start from their latest writer, 0025_property_rules. If these
are renumbered again, re-check both.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The asset tables' rules and the asset-event trigger's latest definition (#611).
_property = importlib.import_module("cya.inventory.migrations.0025_property_rules")
# The shared helpers: command-bound writes, append-only triggers and event checks (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The latest migration that extends the audit target (INVENTORY_TRANSFER, #591).
_audit = importlib.import_module("cya.inventory.migrations.0040_disposition_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _property.ROLES
_text = _withdrawals._text
_maybe_text = _withdrawals._maybe_text
_maybe_integer = _withdrawals._maybe_integer
_in_flight = _withdrawals._in_flight
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks

ASSIGN = "PROPERTY_ASSIGNMENT_ASSIGN"
RETURN = "PROPERTY_ASSIGNMENT_RETURN"
CONVERT = "PROPERTY_ASSIGNMENT_CONVERT"
OVERRIDE = "PROPERTY_ASSIGNMENT_OVERRIDE"
POLICY_SET = "PROPERTY_RETURN_POLICY_SET"
COMMANDS = (ASSIGN, RETURN, CONVERT, OVERRIDE, POLICY_SET)


def _rewrite(sql, replacements, what):
    """``sql`` with each (old, new) applied; each old text must occur exactly once."""
    for old, new in replacements:
        if sql.count(old) != 1:
            raise RuntimeError(f"{what} rewrite did not apply: {old[:60]!r}")
        sql = sql.replace(old, new)
    return sql


# Audit targets ----------------------------------------------------------------------------------

KEPT_TARGETS = (*_audit.KEPT_TARGETS, "INVENTORY_DISPOSITION", "INVENTORY_DISPOSITION_REASON")
NEW_TARGETS = ("PROPERTY_ASSIGNMENT", "PROPERTY_RETURN_POLICY")

AUDIT_TARGET_CHECK = _rewrite(
    _audit.AUDIT_TARGET_CHECK,
    [
        (
            "'INVENTORY_TRANSFER','INVENTORY_DISPOSITION','INVENTORY_DISPOSITION_REASON')",
            "'INVENTORY_TRANSFER','INVENTORY_DISPOSITION','INVENTORY_DISPOSITION_REASON',"
            "'PROPERTY_ASSIGNMENT','PROPERTY_RETURN_POLICY')",
        )
    ],
    "audit target check",
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _audit.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            " SELECT 1 FROM inventory_disposition_reason r WHERE r.id=NEW.target_id AND "
            "r.organization_id=NEW.organization_id)) THEN",
            " SELECT 1 FROM inventory_disposition_reason r WHERE r.id=NEW.target_id AND "
            "r.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_ASSIGNMENT' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_assignment y WHERE y.id=NEW.target_id AND "
            "y.organization_id=NEW.organization_id))\n"
            " OR (NEW.target_type = 'PROPERTY_RETURN_POLICY' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_return_policy q WHERE q.id=NEW.target_id AND "
            "q.organization_id=NEW.organization_id)) THEN",
        )
    ],
    "audit target guard",
)
if any(
    text.count(f"'{target}'") != 1
    for target in NEW_TARGETS
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
) or any(
    f"'{kept}'" not in text
    for kept in KEPT_TARGETS
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
):
    raise RuntimeError("property assignment audit target rewrite did not apply")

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


# The asset history (PROP-2, PROP-6) -------------------------------------------------------------

_OLD = [
    sql for sql in _property.SQL if sql.startswith("CREATE TRIGGER `cya_property_asset_evt_bi`")
]
if len(_OLD) != 1:
    raise RuntimeError("the asset event trigger was not found in 0025_property_rules")
OLD_ASSET_EVENT_TRIGGER = _OLD[0]

# A custody change and a status change of an asset may also come from an assignment command whose
# receipt names the asset. Each is bound to that command's assignment event of the same asset:
# - custody: assigning to a recipient makes them the custodian; a return clears the custodian only
#   while that recipient still holds the asset (PROP-2: nothing else about the asset changes);
# - status: a permanent issue (assigned or converted to PERMANENT) records the asset's status as
#   its prior status and sets PERMANENTLY_ISSUED; a return or a conversion back restores exactly
#   that prior status (PROP-6).
# The asset's own status command never sets or clears PERMANENTLY_ISSUED.
_STATUS_COMMANDS = f"'{ASSIGN}','{RETURN}','{CONVERT}'"
_CUSTODY_COMMANDS = f"'{ASSIGN}','{RETURN}'"
_ASSIGNMENT_BINDING = rf"""SELECT r.command_type INTO command_kind FROM command_receipt r
 WHERE r.id=NEW.command_id;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_ASSET_STATUS'
 AND (NEW.status='PERMANENTLY_ISSUED' OR EXISTS (SELECT 1 FROM property_asset a
  WHERE a.id=NEW.asset_id AND a.status='PERMANENTLY_ISSUED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a permanent issue changes only through its assignment';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind IN ({_STATUS_COMMANDS}) AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 JOIN property_asset a ON a.id=g.asset_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id AND IF(NEW.status='PERMANENTLY_ISSUED',
  x.event_type IN ('ASSIGNED','CONVERTED') AND x.kind='PERMANENT' AND a.status=x.prior_status,
  a.status='PERMANENTLY_ISSUED' AND NEW.status=x.prior_status
  AND (x.event_type='RETURNED' OR (x.event_type='CONVERTED' AND x.kind<>'PERMANENT'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes the status only to issue or end a permanent issue';
END IF;
IF NEW.event_type='CUSTODY_CHANGED' AND command_kind IN ({_CUSTODY_COMMANDS}) AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 JOIN property_asset a ON a.id=g.asset_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id AND g.recipient_id IS NOT NULL
 AND IF(x.event_type='ASSIGNED', NEW.custodian_id <=> g.recipient_id,
  x.event_type='RETURNED' AND NEW.custodian_id IS NULL AND a.custodian_id <=> g.recipient_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes custody only to or from its recipient';
END IF;
END"""

ASSET_EVENT_TRIGGER = _rewrite(
    OLD_ASSET_EVENT_TRIGGER,
    [
        (
            "DECLARE live_revision INT UNSIGNED DEFAULT NULL;\n",
            "DECLARE live_revision INT UNSIGNED DEFAULT NULL;\n"
            "DECLARE command_kind VARCHAR(100) DEFAULT NULL;\n",
        ),
        (
            "  (NEW.event_type='CUSTODY_CHANGED' AND r.command_type='PROPERTY_ASSET_CUSTODY')",
            "  (NEW.event_type='CUSTODY_CHANGED' AND r.command_type IN "
            f"('PROPERTY_ASSET_CUSTODY',{_CUSTODY_COMMANDS}))",
        ),
        (
            "  (NEW.event_type='STATUS_CHANGED' AND r.command_type='PROPERTY_ASSET_STATUS')",
            "  (NEW.event_type='STATUS_CHANGED' AND r.command_type IN "
            f"('PROPERTY_ASSET_STATUS',{_STATUS_COMMANDS}))",
        ),
        (
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event needs a reason'; END IF;\n"
            "END",
            "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event needs a reason'; END IF;\n"
            + _ASSIGNMENT_BINDING,
        ),
    ],
    "asset event trigger",
)
if (
    ASSET_EVENT_TRIGGER.count(f"'{ASSIGN}'") != 4
    or ASSET_EVENT_TRIGGER.count(f"'{CONVERT}'") != 2
    or "'PROPERTY_ASSET_CREATE'" not in ASSET_EVENT_TRIGGER
):
    raise RuntimeError("asset event trigger rewrite did not apply")
ASSET_EVENT_SQL = ["DROP TRIGGER `cya_property_asset_evt_bi`", ASSET_EVENT_TRIGGER]

# The links through which an asset is held by another asset (PROP-3): the asset it is attached
# to, and the asset it is assigned to by an open assignment. Used by both cycle walks below.
_HOLDERS = r"""SELECT p.id AS src, p.parent_id AS dst FROM property_asset p
  WHERE p.organization_id=NEW.organization_id AND p.parent_id IS NOT NULL
 UNION ALL
 SELECT h.asset_id, h.target_asset_id FROM property_assignment h
  WHERE h.organization_id=NEW.organization_id AND h.target_asset_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM property_assignment_event x
   WHERE x.assignment_id=h.id AND x.event_type='RETURNED')"""

# PROP-3 across both kinds of link: attaching an asset may not make it part of itself through a
# mix of attachments and open assignments to an asset either. The asset row trigger's latest
# writer is 0025_property_rules (no later migration redefines ``cya_property_asset_bu``). Its
# parent-only walk stays as it is (same refusal text, same depth limit); after it, the same
# two-link recursive walk as the assignment trigger's runs from the new parent.
_OLD_BU = [sql for sql in _property.SQL if sql.startswith("CREATE TRIGGER `cya_property_asset_bu`")]
if len(_OLD_BU) != 1:
    raise RuntimeError("the asset row trigger was not found in 0025_property_rules")
OLD_ASSET_ROW_TRIGGER = _OLD_BU[0]
ASSET_ROW_TRIGGER = _rewrite(
    OLD_ASSET_ROW_TRIGGER,
    [
        (
            "DECLARE depth INT DEFAULT 0;\n",
            "DECLARE depth INT DEFAULT 0;\nDECLARE cycle_hits INT DEFAULT 0;\n",
        ),
        (
            "  SET ancestor = (SELECT p.parent_id FROM property_asset p WHERE p.id=ancestor);\n"
            " END WHILE;\nEND IF;\n",
            "  SET ancestor = (SELECT p.parent_id FROM property_asset p WHERE p.id=ancestor);\n"
            " END WHILE;\n"
            " WITH RECURSIVE held (id) AS (\n"
            "  SELECT NEW.parent_id\n"
            "  UNION\n"
            "  SELECT l.dst FROM held JOIN (" + _HOLDERS + ") l ON l.src=held.id)\n"
            " SELECT COUNT(*) INTO cycle_hits FROM held WHERE held.id=NEW.id;\n"
            " IF cycle_hits > 0\n"
            " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment would contain itself';\n"
            " END IF;\n"
            "END IF;\n",
        ),
    ],
    "asset row trigger",
)
if (
    ASSET_ROW_TRIGGER.count("WITH RECURSIVE held") != 1
    or ASSET_ROW_TRIGGER.count("'asset attachment would contain itself'") != 2
    or "'asset attachment chain too deep'" not in ASSET_ROW_TRIGGER
):
    raise RuntimeError("asset row trigger rewrite did not apply")
ASSET_ROW_SQL = ["DROP TRIGGER `cya_property_asset_bu`", ASSET_ROW_TRIGGER]
ASSET_ROW_REVERSE_SQL = ["DROP TRIGGER `cya_property_asset_bu`", OLD_ASSET_ROW_TRIGGER]
ASSET_EVENT_REVERSE_SQL = ["DROP TRIGGER `cya_property_asset_evt_bi`", OLD_ASSET_EVENT_TRIGGER]


# Assignments (PROP-5, PROP-6) -------------------------------------------------------------------

# AUD-1: an event's snapshot is the assignment's fixed record (cya.inventory.assignment.snapshot):
# these ten keys, equal to the row.
_SNAPSHOT = [
    _maybe_text("'$.asset_id'", "g.asset_id"),
    _text("'$.home_location_id'", "g.home_location_id"),
    _text("'$.assignee_kind'", "g.assignee_kind"),
    _maybe_text("'$.recipient_id'", "g.recipient_id"),
    _maybe_text("'$.vehicle_id'", "g.vehicle_id"),
    _text("'$.vehicle_text'", "g.vehicle_text"),
    _maybe_text("'$.location_id'", "g.location_id"),
    _maybe_text("'$.target_asset_id'", "g.target_asset_id"),
    _maybe_text("'$.return_policy'", "g.return_policy"),
    _maybe_integer("'$.return_policy_days'", "g.return_policy_days"),
]

# An assignment is written once, by its assign command, for an asset at its home that is in or out
# of service (not closed, not already permanently issued); a permanent one records the asset's
# status as its prior status. An asset has at most one open assignment: one without a RETURNED
# event.
#
# PROP-3: an assignment to another asset never makes the asset part of itself. From the target
# asset, everything that holds it is reached through two kinds of link: the asset it is attached
# to (parent_id, PROP-3) and the asset it is assigned to by an open assignment. Both kinds can
# meet in one chain, so the walk is a breadth-first search, not a single pointer: a recursive
# query whose UNION keeps each asset once, so it ends after at most the agency's asset count of
# steps, even over a cycle that should not exist. Reaching the new assignment's own asset is
# refused.
ASSIGNMENT_TRIGGER = (
    r"""CREATE TRIGGER `cya_property_assignment_bi` BEFORE INSERT ON `property_assignment`
FOR EACH ROW BEGIN
DECLARE cycle_hits INT DEFAULT 0;
"""
    + _in_flight(
        "NEW.organization_id",
        "assignment_id",
        "NEW.id",
        "property_assignment_event",
        (ASSIGN,),
        "an assignment is written by its command",
    )
    + r"""IF NOT EXISTS (SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id
 AND a.organization_id=NEW.organization_id AND a.home_location_id=NEW.home_location_id
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE')
 AND (NEW.prior_status IS NULL OR a.status=NEW.prior_status))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment names an assignable asset at its home';
END IF;
IF EXISTS (SELECT 1 FROM property_assignment g WHERE g.asset_id=NEW.asset_id
 AND NOT EXISTS (SELECT 1 FROM property_assignment_event e
  WHERE e.assignment_id=g.id AND e.event_type='RETURNED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the asset already has an open assignment';
END IF;
IF NEW.target_asset_id IS NOT NULL THEN
 WITH RECURSIVE held (id) AS (
  SELECT NEW.target_asset_id
  UNION
  SELECT l.dst FROM held JOIN ("""
    + _HOLDERS
    + r""") l ON l.src=held.id)
 SELECT COUNT(*) INTO cycle_hits FROM held WHERE held.id=NEW.asset_id;
 IF cycle_hits > 0
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment would make the asset part of itself';
 END IF;
END IF;
END"""
)

# AUD-1, PROP-6: each event comes from its command, in sequence, and is never written after a
# return. Its snapshot is the assignment's record; its terms follow the previous event's: ASSIGNED
# repeats the row; RETURNED keeps the terms; CONVERTED moves between returnable and permanent with a
# reason, a conversion to PERMANENT (of an assignment to a recipient) recording the asset's live
# status and a conversion back carrying the prior status it restores; POLICY_OVERRIDDEN changes
# the terms of a returnable assignment, with a reason.
ASSIGNMENT_EVENT_TRIGGER = (
    rf"""CREATE TRIGGER `cya_property_assignment_evt_bi` BEFORE INSERT
ON `property_assignment_event`
FOR EACH ROW BEGIN
DECLARE prev_type VARCHAR(17) DEFAULT NULL;
DECLARE prev_kind VARCHAR(10) DEFAULT NULL;
DECLARE prev_expected DATE DEFAULT NULL;
DECLARE prev_overridden BOOL DEFAULT NULL;
DECLARE prev_prior VARCHAR(20) DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=NEW.assignment_id AND (
  (NEW.event_type='ASSIGNED' AND r.command_type='{ASSIGN}') OR
  (NEW.event_type='RETURNED' AND r.command_type='{RETURN}') OR
  (NEW.event_type='CONVERTED' AND r.command_type='{CONVERT}') OR
  (NEW.event_type='POLICY_OVERRIDDEN' AND r.command_type='{OVERRIDE}')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'ASSIGNED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event sequence mismatch'; END IF;
SET prev_type = (SELECT e.event_type FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_kind = (SELECT e.kind FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_expected = (SELECT e.expected_return_on FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_overridden = (SELECT e.policy_overridden FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_prior = (SELECT e.prior_status FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
IF prev_type = 'RETURNED'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a returned assignment does not change'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
 AND g.organization_id=NEW.organization_id
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND """
    + "\n AND ".join(_SNAPSHOT)
    + r""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event does not match its assignment';
END IF;
IF NOT IFNULL(CASE NEW.event_type
 WHEN 'ASSIGNED' THEN EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
  AND g.kind=NEW.kind AND g.expected_return_on <=> NEW.expected_return_on
  AND g.policy_overridden <=> NEW.policy_overridden AND g.prior_status <=> NEW.prior_status
  AND BINARY g.override_reason = BINARY NEW.reason)
 WHEN 'RETURNED' THEN NEW.kind = prev_kind AND NEW.expected_return_on <=> prev_expected
  AND NEW.policy_overridden <=> prev_overridden AND NEW.prior_status <=> prev_prior
 WHEN 'CONVERTED' THEN (prev_kind = 'PERMANENT') <> (NEW.kind = 'PERMANENT')
  AND NEW.policy_overridden <=> prev_overridden
  AND IF(NEW.kind = 'PERMANENT',
   EXISTS (SELECT 1 FROM property_assignment g JOIN property_asset a ON a.id=g.asset_id
    WHERE g.id=NEW.assignment_id AND g.assignee_kind='RECIPIENT'
    AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE') AND a.status <=> NEW.prior_status),
   NEW.prior_status <=> prev_prior)
 WHEN 'POLICY_OVERRIDDEN' THEN prev_kind <> 'PERMANENT' AND NEW.kind <> 'PERMANENT'
  AND NEW.policy_overridden AND NEW.prior_status <=> prev_prior
 ELSE FALSE END, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event does not follow its assignment';
END IF;
END"""
)


# Default return policies (PROP-6) ---------------------------------------------------------------

# Each version comes from its command, whose response names it, and is its scope's next revision;
# an item's policy is for a returnable or individually tracked inventory item.
POLICY_TRIGGER = rf"""CREATE TRIGGER `cya_property_return_policy_bi` BEFORE INSERT
ON `property_return_policy`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='{POLICY_SET}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.policy_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return policy attribution mismatch'; END IF;
IF NEW.revision <> (SELECT COALESCE(MAX(p.revision),0)+1 FROM property_return_policy p
 WHERE p.organization_id=NEW.organization_id AND p.scope=NEW.scope
 AND p.item_id <=> NEW.item_id AND BINARY p.category <=> BINARY NEW.category)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return policy revision mismatch'; END IF;
IF NEW.scope='ITEM' AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode IN ('RETURNABLE','INDIVIDUAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item return policy is for property'; END IF;
END"""


SQL = [
    # Assignments.
    f"ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    _tenant_fk(
        "property_assignment", "asset_id", "property_asset", "cya_property_assignment_asset_org_fk"
    ),
    _tenant_fk(
        "property_assignment",
        "home_location_id",
        "storage_location",
        "cya_property_assignment_home_org_fk",
    ),
    _tenant_fk(
        "property_assignment", "recipient_id", "recipient", "cya_property_assignment_rcpt_org_fk"
    ),
    _tenant_fk(
        "property_assignment", "vehicle_id", "vehicle", "cya_property_assignment_vehicle_org_fk"
    ),
    _tenant_fk(
        "property_assignment",
        "location_id",
        "storage_location",
        "cya_property_assignment_location_org_fk",
    ),
    _tenant_fk(
        "property_assignment",
        "target_asset_id",
        "property_asset",
        "cya_property_assignment_target_org_fk",
    ),
    ASSIGNMENT_TRIGGER,
    *_append_only("property_assignment", "cya_property_assignment"),
    # Their history.
    *_event_checks("property_assignment_event", "cya_property_assignment_evt"),
    _tenant_fk(
        "property_assignment_event",
        "assignment_id",
        "property_assignment",
        "cya_property_assignment_evt_doc_org_fk",
    ),
    ASSIGNMENT_EVENT_TRIGGER,
    *_append_only("property_assignment_event", "cya_property_assignment_evt"),
    # Default return policies: versions, never changed.
    f"ALTER TABLE `property_return_policy` ADD CONSTRAINT `cya_property_return_policy_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `property_return_policy` ADD CONSTRAINT `cya_property_return_policy_roles` "
    f"CHECK {ROLES}",
    (
        "ALTER TABLE `property_return_policy` ADD CONSTRAINT "
        "`cya_property_return_policy_custom` CHECK "
        "(json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk(
        "property_return_policy",
        "item_id",
        "catalog_item",
        "cya_property_return_policy_item_org_fk",
    ),
    _tenant_fk(
        "property_return_policy",
        "command_id",
        "command_receipt",
        "cya_property_return_policy_command_org_fk",
    ),
    _tenant_fk(
        "property_return_policy", "actor_user_id", "user", "cya_property_return_policy_actor_org_fk"
    ),
    POLICY_TRIGGER,
    *_append_only("property_return_policy", "cya_property_return_policy"),
]


def refuse_reverse_with_assignment_rows(apps, schema_editor):
    """Refuse to reverse while assignments, their history, return policies, their audit targets or
    their commands exist: dropping them would orphan the ids that append-only history names, and
    an assignment command may have written two events of one asset (0037 then could not restore one
    event per command)."""
    alias = schema_editor.connection.alias
    for name in ("PropertyAssignment", "PropertyAssignmentEvent", "PropertyReturnPolicy"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse property assignments while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type__in=NEW_TARGETS).exists():
        raise RuntimeError(
            "cannot reverse property assignments while audit events refer to an assignment or a "
            "return policy; restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMANDS).exists():
        raise RuntimeError(
            "cannot reverse property assignments while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    # Renumbering note (#613): formerly 0040, after 0042_property_assignments (see the docstring).
    dependencies = [("cya_inventory", "0042_property_assignments")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=ASSET_EVENT_SQL, reverse_sql=ASSET_EVENT_REVERSE_SQL),
        migrations.RunSQL(sql=ASSET_ROW_SQL, reverse_sql=ASSET_ROW_REVERSE_SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_assignment_rows),
    ]
