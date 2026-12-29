"""The problems on assets that shared maintenance code may show (SPEC EQC-11, issue #836)."""

from cya.maintenance.check_policy import check_access
from cya.routing.registries import registered_hooks


def shown(user, *, asset_id=None, problem_ids=None):
    """An asset's open problems, or those with these ids, newest first; none for someone who may
    not see them.

    Each is a dict with id, asset_id, summary, severity, status, reported_at and url.
    """
    if not check_access(user).may("see_equipment_checks"):
        return []
    return registered_hooks("ASSET_PROBLEMS")["shown"](
        str(user.organization_id), asset_id=asset_id, problem_ids=problem_ids
    )
