"""What a problem about an asset needs from the module that owns assets (SPEC EQC-11, issue #836).

A problem is about one vehicle or one asset for good. The commands of this package stay the one
implementation for both. A route of Equipment maintenance says ``about_asset``; which asset is read
from the problem and never from a form. For every other caller an asset's problem does not exist.
What differs for an asset comes from Equipment maintenance through the ASSET_PROBLEMS registry: who may
act, the lock on the asset and its checklist, and the items its checklist holds now. An install
without that module has no hook, so nobody may do anything with an asset's problem there.
"""

from cya.deficiencies.models import Deficiency
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.routing.registries import registered_hooks


class _NoAccess:
    @staticmethod
    def may(action, *, author_id=None):
        return False


def asset_of(organization_id, deficiency_id):
    """The asset the problem is about; None for a vehicle's problem or one that does not exist.

    The subject never changes, so it may be read before the problem is locked.
    """
    asset_id = (
        Deficiency.all_subjects.filter(organization_id=organization_id, pk=deficiency_id)
        .values_list("asset_id", flat=True)
        .first()
    )
    return None if asset_id is None else str(asset_id)


def owned(prepare, asset_id):
    """The command's prepare step, marked with the module its subject belongs to.

    run_command refuses a command of a module the agency does not have. It takes a command of this
    package as one of Vehicle checks; an asset's problem belongs to Equipment maintenance.
    """
    if asset_id is not None:
        prepare.cya_module = EQUIPMENT_MAINTENANCE
    return prepare


def asset_access(user):
    """What the person may do now with an asset's problem: ``may(action, author_id=None)``."""
    hook = registered_hooks("ASSET_PROBLEMS").get("access")
    return _NoAccess() if hook is None else hook(user)


def lock_asset(organization_id, asset_id):
    """Lock the asset, then its checklist, before any problem: is it in use? None if unknown."""
    return registered_hooks("ASSET_PROBLEMS")["lock"](organization_id, asset_id)


def notice_people(organization_id):
    """Who a notice about an asset's problem may go to: ``{kind: ids}``.

    SUPERVISORS are the active users with *manage checks* and ADMINISTRATORS those who see the
    problem (NOT-9, MAZ-6). SEES is everyone who may see it; no one else is told.
    """
    return registered_hooks("ASSET_PROBLEMS")["people"](organization_id)


def assets_on_vehicle(user, vehicle_id, now):
    """The equipment on a vehicle for its page: ``template`` and what it shows; None without any
    for this person, or without the module (EQC-10)."""
    hook = registered_hooks("ASSET_PROBLEMS").get("on_vehicle")
    return None if hook is None else hook(user, vehicle_id, now)


def problem_link(deficiency_id):
    """The path of the page of an asset's problem."""
    return registered_hooks("ASSET_PROBLEMS")["link"](deficiency_id)


def checklist_in_force(organization_id, asset_id, now):
    """(checklist id, version id) a session or a check is about now; None without one (EQC-5)."""
    return registered_hooks("ASSET_PROBLEMS")["checklist"](organization_id, asset_id, now)


def pinned_item(organization_id, version_id, item_id):
    """The item as that version has it: kind, number, limits and unit. None if it is not in it."""
    return registered_hooks("ASSET_PROBLEMS")["pinned_item"](organization_id, version_id, item_id)


def recorded_place(organization_id, asset_id):
    """The place columns of a check, from the asset's record as it is now (EQC-10)."""
    return registered_hooks("ASSET_PROBLEMS")["place"](organization_id, asset_id)


def items_in_force(organization_id, asset_id, now):
    """{item id: version id} of the checklist version in force; empty without one (EQC-11)."""
    return registered_hooks("ASSET_PROBLEMS")["items"](organization_id, asset_id, now)
