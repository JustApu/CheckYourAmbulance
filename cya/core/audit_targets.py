"""The audit event target list: the one source of the ``audit_target`` CHECK and the target half of
the ``cya_audit_attribution_bi`` trigger (issue #767, part 3 of issue #720).

Django-free. ``AUDIT_TARGETS`` lists every audit target type once, in the order the stored guard
lists them, with the table it must exist in and the module that owns it (``core``, ``shared`` for
the stored-file records, or a module key). ``render_check`` and ``render_guard`` return the CHECK
clause and the trigger statement for a set of modules, so a database that installs only some modules
never names another module's table. A new audit target is a list entry plus one
``SyncAuditTargetGuard`` operation (docs/modules.md).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import NamedTuple


class AuditTarget(NamedTuple):
    """One audit target type: its table, the alias its guard uses and the owning module."""

    target_type: str
    module: str
    table: str | None  # None: the target is the organization itself (no table lookup)
    alias: str = ""
    extra: str = ""  # an added condition on the row, starting with " AND "


CORE = "core"
SHARED = "shared"
VEHICLE_CHECKS = "vehicle_checks"
INVENTORY = "inventory"

# The order is the stored CHECK's and trigger's: a change here needs a SyncAuditTargetGuard
# migration.
AUDIT_TARGETS: tuple[AuditTarget, ...] = (
    AuditTarget("USER", CORE, "`user`", "u"),
    AuditTarget("ORGANIZATION", CORE, None),
    AuditTarget("COMMAND_RECEIPT", CORE, "command_receipt", "r"),
    AuditTarget("DEFICIENCY", VEHICLE_CHECKS, "deficiency", "d"),
    AuditTarget("DEFICIENCY_PHOTO", VEHICLE_CHECKS, "deficiency_photo", "p"),
    AuditTarget("STORED_FILE", SHARED, "stored_file", "s"),
    AuditTarget("STORAGE_LOCATION", INVENTORY, "storage_location", "l"),
    AuditTarget("CATALOG_ITEM", INVENTORY, "catalog_item", "c"),
    AuditTarget("SUPPLIER", INVENTORY, "supplier", "s"),
    AuditTarget("RECIPIENT", INVENTORY, "recipient", "p"),
    AuditTarget("LEDGER_TRANSACTION", INVENTORY, "ledger_transaction", "t"),
    AuditTarget("SCAN_LABEL", INVENTORY, "scan_label", "l"),
    AuditTarget("INVENTORY_DISCREPANCY", INVENTORY, "inventory_discrepancy", "d"),
    AuditTarget("INVENTORY_RECEIPT", INVENTORY, "inventory_receipt", "r"),
    # Equipment maintenance uses this row too (EQA-2), but only Inventory's app creates its table.
    AuditTarget("PROPERTY_ASSET", INVENTORY, "property_asset", "a"),
    AuditTarget("RECEIPT_TYPE", INVENTORY, "receipt_type", "t"),
    AuditTarget("INVENTORY_WITHDRAWAL", INVENTORY, "inventory_withdrawal", "w"),
    AuditTarget("INVENTORY_DESTINATION", INVENTORY, "inventory_destination", "g"),
    AuditTarget("INVENTORY_COUNT", INVENTORY, "inventory_count", "c"),
    AuditTarget("INVENTORY_RETURN", INVENTORY, "inventory_return", "n"),
    AuditTarget("INVENTORY_TRANSFER", INVENTORY, "inventory_transfer", "t"),
    AuditTarget("INVENTORY_DISPOSITION", INVENTORY, "inventory_disposition", "d"),
    AuditTarget("INVENTORY_DISPOSITION_REASON", INVENTORY, "inventory_disposition_reason", "r"),
    AuditTarget("PROPERTY_ASSIGNMENT", INVENTORY, "property_assignment", "y"),
    AuditTarget("PROPERTY_RETURN_POLICY", INVENTORY, "property_return_policy", "q"),
    AuditTarget("INSPECTION_ITEM_CATALOG_MAP", INVENTORY, "inspection_item_catalog_map", "m"),
    AuditTarget("STOCK_HOLD", INVENTORY, "stock_hold", "h"),
    AuditTarget("PROPERTY_CONDITION", INVENTORY, "property_condition", "pc"),
    AuditTarget("PROPERTY_INCIDENT", INVENTORY, "property_incident", "pi"),
    AuditTarget(
        "LEDGER_CORRECTION",
        INVENTORY,
        "ledger_transaction",
        "t",
        " AND t.transaction_type='CORRECTION'",
    ),
    AuditTarget("PROPERTY_INCIDENT_FILE", INVENTORY, "property_incident_file", "pf"),
    AuditTarget("STOCK_THRESHOLD", INVENTORY, "stock_threshold", "t"),
    AuditTarget("PROPERTY_AUDIT", INVENTORY, "property_audit", "pa"),
    AuditTarget("PROPERTY_AUDIT_SCHEDULE", INVENTORY, "property_audit_schedule", "ps"),
    AuditTarget("INVENTORY_BACKDATING_WINDOW", INVENTORY, "inventory_backdating_window", "bw"),
    AuditTarget("INVENTORY_ARCHIVE_RULE", INVENTORY, "inventory_archive_rule", "ar"),
    AuditTarget("ARCHIVE_EVENT", INVENTORY, "archive_event", "ae"),
    AuditTarget("LEGAL_HOLD", INVENTORY, "legal_hold", "lh"),
    AuditTarget("PROPERTY_CONFIRMATION_POLICY", INVENTORY, "property_confirmation_policy", "cp"),
    AuditTarget("PROPERTY_RECOVERY", INVENTORY, "property_recovery", "pr"),
    AuditTarget("ELIGIBILITY_GROUP", INVENTORY, "eligibility_group", "eg"),
    AuditTarget("ISSUANCE_TEMPLATE", INVENTORY, "issuance_template", "it"),
    AuditTarget("ISSUANCE_EXCEPTION", INVENTORY, "issuance_exception", "ie"),
    AuditTarget("SIZE_PREFERENCE", INVENTORY, "size_preference", "sp"),
)

# Core and shared records are always installed; a module is installed when its tables are.
ALWAYS_INSTALLED = (CORE, SHARED)

_CHECK_HEAD = (
    "`target_type` is null and `target_id` is null or `target_type` is not null and "
    "`target_id` is not null and cast(`target_type` as char charset binary) "
    "regexp '^[A-Z][A-Z0-9_]*$' and !(cast(`target_type` as char charset binary) "
    "regexp '[^A-Z0-9_]') and cast(`target_type` as char charset binary) in ("
)
_CHECK_TAIL = (
    ") and cast(`target_id` as char charset binary) "
    "regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'"
)

_GUARD_HEAD = """CREATE TRIGGER cya_audit_attribution_bi BEFORE INSERT ON audit_event
FOR EACH ROW BEGIN
IF NEW.command_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id AND
 (NOT (r.actor_user_id <=> NEW.actor_user_id) OR
  NOT (BINARY r.service_identity <=> BINARY NEW.service_identity) OR
  NOT (BINARY r.job_key <=> BINARY NEW.job_key) OR
  NOT (r.correlation_id <=> NEW.correlation_id) OR
  NOT (
    BINARY r.command_type = BINARY NEW.action OR (
      BINARY NEW.action IN (
        'ROSTER_CONFLICT_DETECTED',
        'ROSTER_CONFLICT_NOTIFICATION_DELIVERED',
        'ROSTER_CONFLICT_NOTIFICATION_FAILED'
      ) AND BINARY r.command_type = 'RECORD_SESSION_ROSTER_CORRECTION'
    )
  ))) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit attribution mismatch';
END IF;
IF """
_GUARD_TAIL = """ THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit target scope mismatch';
END IF; END"""


def targets_for(
    modules: tuple[str, ...] | list[str] | frozenset[str], without: Collection[str] = ()
) -> tuple[AuditTarget, ...]:
    """The targets owned by core, shared or any of ``modules``, in list order.

    ``without`` names target types to leave out.
    """
    wanted = {CORE, SHARED, *modules}
    return tuple(
        target
        for target in AUDIT_TARGETS
        if target.module in wanted and target.target_type not in without
    )


def render_check(
    modules: tuple[str, ...] | list[str] | frozenset[str], without: Collection[str] = ()
) -> str:
    """The ``audit_target`` CHECK clause for core, shared and ``modules``, less ``without``."""
    names = ",".join(f"'{target.target_type}'" for target in targets_for(modules, without))
    return f"{_CHECK_HEAD}{names}{_CHECK_TAIL}"


def _guard_clause(target: AuditTarget) -> str:
    if target.table is None:
        return (
            f"(NEW.target_type = '{target.target_type}' AND NEW.target_id <> NEW.organization_id)"
        )
    return (
        f"(NEW.target_type = '{target.target_type}' AND NOT EXISTS (\n"
        f" SELECT 1 FROM {target.table} {target.alias} WHERE {target.alias}.id=NEW.target_id "
        f"AND {target.alias}.organization_id=NEW.organization_id{target.extra}))"
    )


def render_guard(
    modules: tuple[str, ...] | list[str] | frozenset[str], without: Collection[str] = ()
) -> str:
    """The ``cya_audit_attribution_bi`` statement for core, shared and ``modules``, less ``without``."""
    clauses = "\n OR ".join(_guard_clause(target) for target in targets_for(modules, without))
    return f"{_GUARD_HEAD}{clauses}{_GUARD_TAIL}"


def tables_of(module: str) -> tuple[str, ...]:
    """The table names the guard of ``module`` looks up, without quoting."""
    return tuple(
        dict.fromkeys(
            target.table.strip("`")
            for target in AUDIT_TARGETS
            if target.module == module and target.table is not None
        )
    )
