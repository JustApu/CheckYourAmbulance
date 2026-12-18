"""The Effective fields of the inventory entry pages (LCR-3, issue #597 part B).

Receiving, withdrawals, returns, dispositions and transfers offer an optional effective date and
time, in the agency's time zone, with a reason for a posting earlier than the agency's backdating window.
The fields are shown when the window is above 0, or when the user holds *backdate beyond window*
somewhere (``backdating.may_enter``); the posting command still decides at each location.

``entered`` is called inside a page's command, so its refusals reach the page's own messages.

A withdrawal or transfer draft's editor takes the same fields to choose its groups as of an
earlier instant (``as_of``): groups are suggested and checked as they were then, so a posting to
be backdated there can take a group that has expired since. The fields go with a save to the
draft's page, which shows them again in the editor and in the posting form.

The document lists show *Backdated* with the effective instant beside the posted time of a row
whose posting took effect earlier than it was recorded (``mark_backdated``), as the document
pages do.
"""

from urllib.parse import urlencode

from django.db.models import F

from cya.core.audit_commands import CommandRefused
from cya.inventory import backdating, ledger
from cya.inventory.models import LedgerTransaction
from cya.kits import admin_pages

REFUSALS = {
    "INVALID_EFFECTIVE_AT": ("Enter the date and time it took effect, or choose Now."),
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


def as_of(post):
    """The instant a draft editor's fields choose groups for: None for now (part B).

    Refused as ``entered`` refuses, so a malformed date and time is named on the page."""
    return entered(post, reason=False)["effective_at"]


def shown_as_of(query):
    """The instant a page shows a draft's groups for, from the fields it was sent; a malformed
    or missing one is now. Choosing groups only shows them: saving checks the fields again."""
    try:
        return as_of(query)
    except CommandRefused:
        return None


def as_of_query(post):
    """The editor's fields as a query to add after a save, so the draft's page keeps them."""
    if not backdated(post):
        return ""
    return "&" + urlencode({"when": "at", "at": post.get("at", "")})


def refusal_message(refusal, default):
    """The page's message for a refusal of the editor's fields, else ``default``."""
    return REFUSALS.get(refusal.reason_code, default)


def context(user, post=None):
    """What the Effective fields need: whether to show them, the window in hours, the agency's
    time zone the date and time is read in, and what a refused or extended form sent, so it is
    shown again."""
    post = post or {}
    return {
        "backdating_entry": backdating.may_enter(user),
        "backdating_window": backdating.window_hours(user.organization_id),
        "backdating_zone": user.organization.station_zone,
        "backdating_form": {
            "when": "at" if backdated(post) else "now",
            "at": post.get("at", ""),
            "reason": post.get("backdating_reason", ""),
        },
    }


def posted_transaction(row):
    """A list row's posting: its posted transaction (``posted_transaction_id``)."""
    return row.posted_transaction_id


def mark_backdated(rows, transaction_of=posted_transaction):
    """Set ``row.backdated_at`` on each list row: the effective instant of the transaction that
    ``transaction_of(row)`` names when it took effect earlier than it was recorded, otherwise
    None (LCR-3). One query for the whole list; returns ``rows``."""
    named = {str(found) for found in map(transaction_of, rows) if found}
    earlier = (
        {
            str(pk): effective_at
            for pk, effective_at in LedgerTransaction.objects.filter(pk__in=named)
            .exclude(effective_at=F("recorded_at"))
            .values_list("pk", "effective_at")
        }
        if named
        else {}
    )
    for row in rows:
        found = transaction_of(row)
        row.backdated_at = earlier.get(str(found)) if found else None
    return rows
