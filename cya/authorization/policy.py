"""SPEC 3.3 permission matrix. Context must come from server-side records.

This module does not authenticate a user, load roles, or trust request JSON.
Callers obtain current roles and target facts inside their command transaction.
An allow decision never bypasses the action's business validation.
"""

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class Role(StrEnum):
    CREW = "CREW"
    SUPERVISOR = "SUPERVISOR"
    SUPPLY_OFFICER = "SUPPLY_OFFICER"
    VEHICLE_OFFICER = "VEHICLE_OFFICER"
    ADMINISTRATOR = "ADMINISTRATOR"
    # Legacy compatibility alias; retained for historical evidence and reading existing grants.
    EMT = "EMT"


ROLE_ORDER = (
    Role.CREW,
    Role.SUPERVISOR,
    Role.SUPPLY_OFFICER,
    Role.VEHICLE_OFFICER,
    Role.ADMINISTRATOR,
)

# Column order is ROLE_ORDER; these are production policy, not test fixtures.
# The fixture comparison test detects drift from every approved matrix cell.
POLICY = MappingProxyType(
    {
        "record_check": ("allow",) * 5,
        "open_join_inspection_session": ("allow",) * 5,
        "rejoin_inspection_session": ("allow",) * 5,
        "end_inspection_session": ("allow",) * 5,
        # SPEC 6.3 SES-8 (amendment 6.0.0): the organization's inspection resume limit.
        "set_inspection_resume_limit": ("deny", "deny", "deny", "deny", "allow"),
        "correct_check": ("own_only",) * 5,
        "record_independent_check": ("allow",) * 5,
        "invalidate_others_check": ("deny", "deny", "deny", "deny", "other_only"),
        # SPEC 8.0.0 3.3, LATE-3 (issue #9): paper entry. A Crew member enters their own paper
        # records; a Supervisor or Administrator may attribute them to any user, themself included.
        "enter_own_paper_record": ("allow", "deny", "deny", "deny", "deny"),
        "enter_paper_record_for_others": ("deny", "allow", "deny", "deny", "allow"),
        # SPEC 8.0.0 INV-8, LATE-6: never a batch or record the actor entered (other_only).
        "invalidate_paper_entry_batch": ("deny", "other_only", "deny", "deny", "other_only"),
        "invalidate_mistaken_normal_paper_check": (
            "deny",
            "other_only",
            "deny",
            "deny",
            "other_only",
        ),
        "create_deficiency": ("allow",) * 5,
        # SPEC 15.4.0 PHO-5/7 and 15.6.0 §3.3: any role may add while the deficiency is open;
        # Crew, Supply Officer and Vehicle Officer may remove only their own photo.
        "add_deficiency_photo": ("allow",) * 5,
        "remove_deficiency_photo": ("own_only", "allow", "own_only", "own_only", "allow"),
        "purge_deficiency_photo": ("deny", "deny", "deny", "deny", "allow"),
        "link_unlink_deficiencies": ("allow",) * 5,
        "assign_deficiency_deadline": ("deny", "allow", "supply_only", "vehicle_only", "allow"),
        "update_external_dependency": ("allow", "allow", "supply_only", "vehicle_only", "allow"),
        "add_progress_note": ("allow", "allow", "supply_only", "vehicle_only", "allow"),
        "request_extension": ("allow", "allow", "assigned_only", "assigned_only", "allow"),
        "decide_extension": ("deny", "allow", "deny", "deny", "allow"),
        "expand_verification": ("deny", "allow", "deny", "deny", "allow"),
        "acknowledge_escalation": ("deny", "allow", "deny", "deny", "allow"),
        "complete_unable_inspect": ("deny", "allow", "deny", "deny", "allow"),
        "invalidate_unable_completion": ("deny", "deny", "deny", "deny", "allow"),
        "suspend_routine_checks": ("deny", "allow", "deny", "deny", "allow"),
        "close_deficiency_by_verification": ("automatic",) * 5,
        "explicit_deficiency_close": ("deny", "deny", "deny", "deny", "allow"),
        "close_empty_scope_deficiency": ("deny", "allow", "deny", "deny", "allow"),
        "reported_in_error_by_correction": ("author_only",) * 5,
        "request_ad_hoc_inspection": ("deny", "allow", "deny", "deny", "allow"),
        "set_vehicle_status": ("request_only", "allow", "deny", "allow", "allow"),
        "draft_edit_template": ("deny", "allow", "deny", "deny", "allow"),
        "publish_template": ("deny", "allow", "deny", "deny", "allow"),
        "approve_stock_deviation": ("deny", "allow", "deny", "deny", "allow"),
        "approve_early_deviation_termination": ("deny", "allow", "deny", "deny", "allow"),
        "manage_users_roles": ("deny", "deny", "deny", "deny", "allow"),
        # SPEC 9.0.0 3.3, TEN-6 (issue #365): accounts on the agency's verified domains, and the
        # agency's auto-enrollment setting.
        "create_import_user_accounts": ("deny", "deny", "deny", "deny", "allow"),
        "set_auto_enrollment": ("deny", "deny", "deny", "deny", "allow"),
        # SPEC 15.4.0 §3.3, §4.9 LOC-3 (issue #203): an item's alternate names.
        "manage_item_alternate_names": ("deny", "deny", "deny", "deny", "allow"),
        "manage_inventory_catalog_orders": ("deny", "view_only", "allow", "deny", "allow"),
        # SPEC 18.0.0 §3.3, §3.3a, INT-2 (issue #610): Administrator only [P], and the command
        # also needs catalog management at the agency root (IAZ-2). Both modules (INT-1).
        "map_inspection_item_catalog_items": ("deny", "deny", "deny", "deny", "allow"),
        "configure_schedules_thresholds_notifications": ("deny", "deny", "deny", "deny", "allow"),
        "export_saved_filters": ("role_controlled",) * 5,
        "verify_break_reseal_kit_seal": ("allow",) * 5,
        "request_kit_audit": ("deny", "allow", "deny", "deny", "allow"),
        # SPEC 18.0.0 §3.3, KAUD-1, KAUD-4 (issue #608): audit programs and exemptions.
        "manage_kit_audit_programs": ("deny", "allow", "deny", "deny", "allow"),
        "exempt_kit_audit": ("deny", "allow", "deny", "deny", "allow"),
        "manage_kit_assignment": ("deny", "allow", "allow", "deny", "allow"),
        "designate_sealable": ("deny", "allow", "deny", "deny", "allow"),
        "manage_kit_definitions": ("deny", "allow", "deny", "deny", "allow"),
        "import_configuration": ("deny", "deny", "deny", "deny", "allow"),
        "export_configuration": ("deny", "allow", "deny", "deny", "allow"),
        "set_configuration_keys": ("deny", "deny", "deny", "deny", "allow"),
        "manage_vehicle_positions": ("deny", "allow", "deny", "deny", "allow"),
        "manage_vehicles": ("deny", "allow", "deny", "deny", "allow"),
        "bind_unbind_template": ("deny", "allow", "deny", "deny", "allow"),
        "duplicate_configuration": ("deny", "allow", "deny", "deny", "allow"),
        "configure_deficiency_categories_severities": ("deny", "deny", "deny", "deny", "allow"),
        "regrade_deficiency_severity": ("deny", "allow", "deny", "deny", "allow"),
        "record_deficiency_correction": ("allow",) * 5,
        # SPEC 15.4 ASG-2 (issue #202): yourself; the crew on a vehicle; anyone, by supervisors.
        "assign_own_vehicle": ("own_only",) * 5,
        "correct_vehicle_crew": ("on_vehicle_only",) * 5,
        "manage_vehicle_assignments": ("deny", "allow", "deny", "deny", "allow"),
        "view_current_crew": ("allow",) * 5,
        "view_vehicle_assignment_history": ("deny", "allow", "deny", "deny", "allow"),
    }
)

# SPEC 16.0.0 §3.3a (issue #541): a part of a §3.3 row that belongs to another module than the
# rest of the row. It has the row's cells; only its module differs.
ROW_PARTS = MappingProxyType(
    {
        "configure_notifications": "configure_schedules_thresholds_notifications",
        # SPEC 18.0.0 EXW-4, §3.3 (issue #601): Inventory's own expiration warning intervals,
        # an Administrator setting like the Ambulance checks override, but of Inventory.
        "configure_inventory_expiry_warnings": "configure_schedules_thresholds_notifications",
        # SPEC 19.0.0 MAL-1 (issue #813): the same for the contracts of each maintenance module.
        "configure_vehicle_maintenance_expiry_warnings": (
            "configure_schedules_thresholds_notifications"
        ),
        "configure_equipment_maintenance_expiry_warnings": (
            "configure_schedules_thresholds_notifications"
        ),
        # SPEC 22.0.0 EQC-17 (issue #831): these limits are part of the schedules, thresholds and
        # notifications row, but belong to the shared check-settings mark.
        "configure_problem_limits": "configure_schedules_thresholds_notifications",
    }
)

# SPEC 16.0.0 §3.3a: set once by the routing application when Django starts (a callable taking
# an action and returning whether the current agency has its module). This module stays free of
# Django so that the policy can be checked on its own.
_module_gate = None


def set_module_gate(gate):
    global _module_gate
    _module_gate = gate


def listed(action):
    """Whether the action is a §3.3 row or a §3.3a part of one."""
    return isinstance(action, str) and (action in POLICY or action in ROW_PARTS)


@dataclass(frozen=True)
class ResourceContext:
    """Facts loaded by the handler, never constructed from untrusted JSON."""

    author_id: str | None = None
    assignee_id: str | None = None
    supply_related: bool = False
    # SPEC 15.6.0 (issue #535): the deficiency's pinned category is vehicle-related.
    vehicle_related: bool = False
    intent: str = "mutate"
    # True when the acting user is currently assigned to the target vehicle (ASG-2(b)).
    on_vehicle: bool = False


def _allows(mode, actor_id, context):
    if mode == "allow":
        return True
    if mode in ("own_only", "author_only"):
        # COR-4 is checked in the correction command as a business precondition.
        return context.author_id is not None and context.author_id == actor_id
    if mode == "other_only":
        return context.author_id is not None and context.author_id != actor_id
    if mode == "assigned_only":
        return context.assignee_id is not None and context.assignee_id == actor_id
    if mode == "supply_only":
        return context.supply_related is True
    if mode == "vehicle_only":
        return context.vehicle_related is True
    if mode == "on_vehicle_only":
        return context.on_vehicle is True
    if mode == "request_only":
        return context.intent == "request"
    if mode == "view_only":
        return context.intent == "view"
    # automatic is system-owned, and export scope is not yet defined (OQ-16).
    return False


def permitted(action, actor_id, roles, *, active=True, context=None):
    """Union of current roles, deny by default including unknown/malformed input."""
    if active is not True or not isinstance(actor_id, str) or not actor_id:
        return False
    if not listed(action):
        return False
    # SPEC 16.0.0 §3.3a (issue #541): an action of a module the agency does not have is denied
    # before roles are considered.
    if _module_gate is not None and not _module_gate(action):
        return False
    if context is None:
        context = ResourceContext()
    if not isinstance(context, ResourceContext) or context.intent not in (
        "mutate",
        "request",
        "view",
    ):
        return False
    if not isinstance(roles, (tuple, list, set, frozenset)):
        return False
    try:
        current = {Role.CREW if Role(role) == Role.EMT else Role(role) for role in roles}
    except (TypeError, ValueError):
        return False
    return any(
        _allows(POLICY[ROW_PARTS.get(action, action)][ROLE_ORDER.index(role)], actor_id, context)
        for role in current
    )


def unable_self_completion_allowed(actor_id, check_author_id):
    """OQ-41 provisional rule: supervisors may complete their own Unable check."""
    return bool(actor_id and check_author_id and str(actor_id) == str(check_author_id))
