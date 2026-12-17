"""The Effective fields of the inventory entry pages (LCR-3, issue #597 part B).

Receiving, withdrawals, returns, dispositions and transfers offer an optional effective date and
time, in station time, with a reason for a posting earlier than the agency's backdating window.
The fields are shown when the window is above 0, or when the user holds *backdate beyond window*
somewhere (``backdating.may_enter``); the posting command still decides at each location.

``entered`` is called inside a page's command, so its refusals reach the page's own messages.
"""

from cya.core.audit_commands import CommandRefused
from cya.inventory import backdating, ledger
from cya.kits import admin_pages

REFUSALS = {
    "INVALID_EFFECTIVE_AT": (
        "Enter the date and time it took effect, in station time, or choose Now."
    ),
    "EFFECTIVE_AT_IN_FUTURE": "The effective date and time cannot be later than now.",
    "BACKDATING_REASON_REQUIRED": (
        "That is earlier than the agency's backdating window. Give a reason; it also needs "
        "permission to backdate beyond the window at each location."
    ),
    "INVALID_REASON": f"Enter a reason of up to {ledger.MAX_REASON:,} characters.",
    "EFFECTIVE_BEFORE_DISPATCH": (
        "A receipt or close cannot be effective before the transfer was dispatched."
    ),
    "EFFECTIVE_BEFORE_RECEIPT": (
        "A close cannot be effective before a receipt already recorded for this transfer."
    ),
    "EFFECTIVE_BEFORE_SOURCE": (
        "A return cannot be effective before the withdrawal or shortfall it returns."
    ),
}


DENIED = (
    "You can't post this with that effective date and time. Earlier than the agency's window "
    "needs permission to backdate beyond it at every location involved."
)


def backdated(post):
    """Whether the form asked for an earlier effective date and time."""
    return post.get("when") == "at"


class _EntryError(Exception):
    pass


def entered(post, *, reason=True):
    """The effective instant and backdating reason a page's form sent, as command arguments.

    No ``when``, or ``when=now``, is effective now. ``when=at`` takes ``at``, a station-local
    date and time as a ``datetime-local`` control sends it; a time skipped by a clock change is
    refused. ``reason=False`` is for a command whose own reason serves (a disposition, a transfer
    close): it returns no reason argument.
    """
    when = post.get("when", "now")
    if when == "now":
        effective_at, why = None, ""
    elif when == "at":
        try:
            effective_at = admin_pages.local_effective_at(post, _EntryError)
        except _EntryError:
            raise CommandRefused("INVALID_EFFECTIVE_AT") from None
        why = post.get("backdating_reason", "")
    else:
        raise CommandRefused("INVALID_EFFECTIVE_AT")
    if not reason:
        return {"effective_at": effective_at}
    return {"effective_at": effective_at, "reason": why}


def context(user, post=None):
    """What the Effective fields need: whether to show them, the window in hours, and what a
    refused or extended form sent, so it is shown again."""
    post = post or {}
    return {
        "backdating_entry": backdating.may_enter(user),
        "backdating_window": backdating.window_hours(user.organization_id),
        "backdating_form": {
            "when": "at" if backdated(post) else "now",
            "at": post.get("at", ""),
            "reason": post.get("backdating_reason", ""),
        },
    }
