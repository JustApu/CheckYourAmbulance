"""Who may do what with an asset's checks and problems (SPEC 22.0.0 MAZ-6, issue #832).

The groups of Equipment maintenance decide here in place of the role columns of §3.3. An action
that §3.3 lists has its §3.3 name; ``cya.authorization.policy`` stays the policy for vehicles. An
action that has no counterpart for an asset (EQC-1), such as paper entry, is not listed.

The answer is about the person only. The caller finds the asset, check or problem in the person's
agency, and checks what the action itself needs. Nothing here reads a problem's category: its
marks give no one a right on an asset's problem (EQC-17).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from cya.maintenance.access import role_ids, user_groups
from cya.maintenance.check_gate import equipment_checks_open
from cya.routing.modules import EQUIPMENT_MAINTENANCE

# See: view or check equipment. Check, Manage: that group. Author: check equipment, for one's own
# only. Author or manage: one's own with check equipment, anyone's with manage checks.
# Administrator: that role with a group that shows the record. Administrator for others: the same,
# and never for one's own.
SEE, CHECK, MANAGE, AUTHOR, AUTHOR_OR_MANAGE, ADMINISTRATOR, ADMINISTRATOR_FOR_OTHERS = range(7)

ACTIONS = MappingProxyType(
    {
        "see_equipment_checks": SEE,
        # What §3.3 allows every role, or Crew.
        "open_join_inspection_session": CHECK,
        "rejoin_inspection_session": CHECK,
        "end_inspection_session": CHECK,
        "record_check": CHECK,
        "record_independent_check": CHECK,
        "correct_check": AUTHOR,
        "reported_in_error_by_correction": AUTHOR,
        "create_deficiency": CHECK,
        "record_deficiency_correction": CHECK,
        "add_progress_note": CHECK,
        "update_external_dependency": CHECK,
        "request_extension": CHECK,
        "link_unlink_deficiencies": CHECK,
        "add_deficiency_photo": CHECK,
        "remove_deficiency_photo": AUTHOR_OR_MANAGE,
        "be_assigned_deficiency": CHECK,
        # What it allows a Supervisor.
        "assign_deficiency_deadline": MANAGE,
        "decide_extension": MANAGE,
        "acknowledge_escalation": MANAGE,
        "regrade_deficiency_severity": MANAGE,
        "expand_verification": MANAGE,
        "suspend_routine_checks": MANAGE,
        "complete_unable_inspect": MANAGE,
        "close_empty_scope_deficiency": MANAGE,
        # What MAZ-6 names itself, whatever §3.3 says for a vehicle.
        "set_up_equipment_checks": MANAGE,
        "set_equipment_service_status": MANAGE,
        # What it allows only an Administrator.
        "invalidate_others_check": ADMINISTRATOR_FOR_OTHERS,
        "invalidate_unable_completion": ADMINISTRATOR,
        "explicit_deficiency_close": ADMINISTRATOR,
        "purge_deficiency_photo": ADMINISTRATOR,
    }
)


@dataclass(frozen=True)
class CheckAccess:
    """What one person has now; read once for a page, and again under lock for a command."""

    user_id: str
    groups: frozenset[str]
    administrator: bool

    def may(self, action, *, author_id=None):
        """Whether the person may take the action. ``author_id`` is who made the check or photo.

        Without it, an action that depends on the author is refused.
        """
        try:
            rule = ACTIONS[action]
        except KeyError:
            raise ValueError(f"not an action on equipment checks: {action}") from None
        check, manage = "check_equipment" in self.groups, "manage_checks" in self.groups
        shown = check or "view" in self.groups
        own = author_id is not None and str(author_id) == self.user_id
        return {
            SEE: shown,
            CHECK: check,
            MANAGE: manage,
            AUTHOR: check and own,
            AUTHOR_OR_MANAGE: manage or (check and own),
            ADMINISTRATOR: self.administrator and shown,
            ADMINISTRATOR_FOR_OTHERS: (
                self.administrator and shown and author_id is not None and not own
            ),
        }[rule]


def check_access(user):
    """The person's access now: nothing while equipment checks are closed, while the agency does
    not have Equipment maintenance, or for someone who is not active."""
    if not equipment_checks_open():
        return CheckAccess(str(user.pk), frozenset(), False)
    groups = user_groups(user, EQUIPMENT_MAINTENANCE)
    return CheckAccess(str(user.pk), groups, bool(groups) and "ADMINISTRATOR" in role_ids(user))
