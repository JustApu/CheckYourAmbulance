"""The times that the agency did not have Equipment maintenance (SPEC §11.12 EQC-17, issue #838).

An obligation is stored ahead of time, with the opening of its schedule. What the module being off
does to it is worked out here, each time, so that it holds before a run of the job has settled it.
"""

from cya.routing.modules import EQUIPMENT_MAINTENANCE, current_breaks


def module_breaks():
    """((ended, resumed), ...) of the selected agency, the oldest first; not one still going on."""
    return current_breaks(EQUIPMENT_MAINTENANCE)


def break_of(obligation, breaks):
    """The break in which the obligation's window opened, or None."""
    return next((each for each in breaks if each[0] <= obligation.early_at < each[1]), None)


def opens_at(obligation, breaks):
    """When the window opened for the agency: with the return, if that was in a break.

    None when it was also due before the return. Then it was never owed.
    """
    found = break_of(obligation, breaks)
    if found is None:
        return obligation.early_at
    return found[1] if obligation.due_at >= found[1] else None
