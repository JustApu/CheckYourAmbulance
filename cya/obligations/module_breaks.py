"""The times that the agency did not have Equipment maintenance (SPEC §11.12 EQC-17, issue #838).

An obligation is stored ahead of time, with the opening of its schedule. What the module being off
does to it is worked out here, each time, so that it holds before a run of the job has settled it.
"""

from cya.routing.modules import EQUIPMENT_MAINTENANCE, current_breaks


def module_breaks():
    """((ended, resumed), ...) of the selected agency, the oldest first; not one still going on."""
    return current_breaks(EQUIPMENT_MAINTENANCE)


def break_at(instant, breaks):
    """The break that the instant is in, or None."""
    return next((each for each in breaks if each[0] <= instant < each[1]), None)


def opening(opens_at, due_at, breaks):
    """When a window opened for the agency: with the return, if it opened in a break.

    None when it was also due before the return. Then it was never owed.
    """
    found = break_at(opens_at, breaks)
    if found is None:
        return opens_at
    return found[1] if due_at >= found[1] else None


def look_back(start, breaks):
    """``start``, earlier by the time that the module was off since then: no job ran in it."""
    for ended, resumed in reversed(breaks):
        if start >= resumed:
            break
        start -= resumed - ended
    return start
