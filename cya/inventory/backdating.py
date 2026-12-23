"""The agency backdating window and the rule every ledger posting follows (SPEC 10.9 LCR-3, LCR-4,
OQ-99; issue #597).

**The window.** An agency sets how far before its recorded instant a posting may be effective,
in whole hours from 0 to 720 (30 days; the unit and ceiling are this implementation's choice, the
SPEC sets only the default and that the agency can change it). Each change is a new revision of
``inventory_backdating_window``, written by the audited ``INVENTORY_BACKDATING_WINDOW_SET``
command with *inventory settings* at the agency root (§10.5), with a revision against lost updates
and operation-id replay. A revision is in force from its own recorded instant: a posting uses the
newest revision recorded at or before the posting's recorded instant, judged when it is
applied, so a clock that went back never applies a revision before it was set. An agency with
none in force has a window of 0, so no posting is backdated without the override (OQ-99).

**The rule.** A posting's effective instant is its recorded instant unless one is given. A given
instant later than the recorded one is refused (``EFFECTIVE_AT_IN_FUTURE``). One no earlier than
the recorded instant less the window is **within** the window: the posting needs only its own
permissions and no reason. One earlier than that is **beyond** the window: it needs *backdate
beyond window* at every location it affects (IAZ-2) and a reason (LCR-3). With a window of 0,
every instant before the recorded one is beyond it.

The recorded instant exists only once the command's receipt is written, after the posting is
built. So the window, the reason and the override are judged once, in ``apply``, against the
receipt's recorded instant, under the agency lock; the posting's other permissions are checked
when it is built. A clock reading taken at build time is never used for this: a clock that went
back between build and receipt could make it either stricter or looser than the rule at the
recorded instant. The posting's audit snapshot (``backdating``) records that judgement: the window
in force at the recorded instant and whether the posting was beyond it.

What backdating cannot do (LCR-4) is enforced where postings are made: balances are checked at
the effective instant and every later one (cya.inventory.ledger), costs are replayed in effective
order (cya.inventory.costs), and no posting touches an inspection, an obligation or a
notification; alerts are computed from the current state when read.
"""

import datetime

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.models import CustomRole
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import stock
from cya.inventory.models import MAX_BACKDATING_WINDOW_HOURS, InventoryBackdatingWindow

COMMAND = "INVENTORY_BACKDATING_WINDOW_SET"
TARGET = "INVENTORY_BACKDATING_WINDOW"
MAX_HISTORY = 200


def current_window(organization_id):
    """The newest revision, or None when the agency has never set one (a window of 0).

    Revision numbering and the stale check use it; postings use ``window_at``.
    """
    return (
        InventoryBackdatingWindow.objects.filter(organization_id=organization_id)
        .order_by("-revision")
        .first()
    )


def window_at(organization_id, instant):
    """The revision in force at ``instant``, or None (a window of 0).

    A revision applies from its own ``recorded_at``: the newest revision recorded at or before
    ``instant``. Recorded instants are wall-clock times that can go back, so a revision recorded
    after ``instant`` is not in force at it, whatever its number.
    """
    return (
        InventoryBackdatingWindow.objects.filter(
            organization_id=organization_id, recorded_at__lte=instant
        )
        .order_by("-revision")
        .first()
    )


def window_hours(organization_id, at=None):
    """The window in force at ``at`` (default now), in whole hours; 0 when none was (OQ-99)."""
    row = window_at(organization_id, timezone.now() if at is None else at)
    return 0 if row is None else row.window_hours


def beyond(effective_at, recorded_at, hours):
    """Whether ``effective_at`` is earlier than a window of ``hours`` before ``recorded_at``.

    ``effective_at`` None means now, which is never beyond. The edge itself is within.
    """
    if effective_at is None:
        return False
    return effective_at < recorded_at - datetime.timedelta(hours=hours)


def request_fields(effective_at, reason):
    """The effective instant and reason as a posting command's request records them (part B).

    Empty when the posting is effective now with no reason, so a request that does not backdate
    digests exactly as it did before backdating could be entered.
    """
    if effective_at is None and not reason:
        return {}
    if isinstance(effective_at, datetime.datetime):
        effective_at = effective_at.isoformat()
    return {"effective_at": effective_at, "reason": reason}


def effective_field(effective_at):
    """The effective instant alone, for a command whose request already records its own reason
    (a disposition, a transfer close): empty when it is effective now."""
    if effective_at is None:
        return {}
    return {"effective_at": request_fields(effective_at, "")["effective_at"]}


def not_before(effective_at, earlier, code):
    """Refuse ``code`` when a backdated posting would be effective before ``earlier``.

    For a posting that follows another: a receipt or close of a two-stage transfer after its
    dispatch, a linked return after what it returns. ``effective_at`` None (now) never is.
    """
    effective_at = ledger_effective_at(effective_at)
    if effective_at is not None and earlier is not None and effective_at < earlier:
        raise CommandRefused(code)


def ledger_effective_at(value):
    """An aware instant or None, as the ledger accepts it (``INVALID_EFFECTIVE_AT`` otherwise)."""
    if value is None:
        return None
    if not isinstance(value, datetime.datetime) or value.utcoffset() is None:
        raise CommandRefused("INVALID_EFFECTIVE_AT")
    return value


def as_of_instant(value):
    """The instant a draft's groups are chosen for (part B): None for now, otherwise an aware
    instant no later than now. It only chooses and checks groups as they were then; the posting's
    own effective instant, window and permissions are decided when it posts."""
    instant = ledger_effective_at(value)
    if instant is not None and instant > timezone.now():
        raise CommandRefused("EFFECTIVE_AT_IN_FUTURE")
    return instant


def as_of_field(as_of):
    """The ``as_of`` a draft command's request records: empty when groups are chosen for now."""
    if as_of is None:
        return {}
    return {"as_of": as_of.isoformat() if isinstance(as_of, datetime.datetime) else as_of}


def may_enter(user):
    """Whether entry pages offer ``user`` an effective date and time (LCR-3, part B).

    When the agency's window is above 0, or when the user holds *backdate beyond window*
    somewhere. The posting command still decides at each location.
    """
    from cya.inventory.receiving import Access

    if window_hours(user.organization_id) > 0:
        return True
    return Access(user).anywhere("backdate_beyond_window")


def history(organization_id, *, limit=MAX_HISTORY):
    """The agency's revisions, newest first."""
    return list(
        InventoryBackdatingWindow.objects.filter(organization_id=organization_id)
        .select_related("actor_user", "command")
        .order_by("-revision")[:limit]
    )


def may_manage(user):
    """Whether ``user`` may change the window: inventory settings at the agency root."""
    return stock.allowed_at_root(user, "inventory_settings")


def _hours(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_BACKDATING_WINDOW_HOURS
    ):
        raise CommandRefused("INVALID_WINDOW")
    return value


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CommandRefused("INVALID_REVISION")
    return value


def set_window(*, window_hours, revision, **context):
    """Set the agency's backdating window to ``window_hours`` (0 to 720).

    ``revision`` is the revision the user saw, 0 when none was set; a stale one is refused
    (``STALE_REVISION``), as is a value equal to the window in force (``NO_CHANGE``).
    """
    from cya.inventory.receiving import _run

    org_id = context["organization_id"]
    window_id = new_id()
    request = {"window_hours": window_hours, "revision": revision}

    def build(actor):
        if not may_manage(actor.user):
            raise CommandDenied(actor)
        value = _hours(window_hours)
        expected = _revision(revision)
        latest = current_window(org_id)
        seen = 0 if latest is None else latest.revision
        if seen != expected:
            raise CommandRefused("STALE_REVISION")
        before = 0 if latest is None else latest.window_hours
        if value == before:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, current):
            custom_ids = sorted(current_custom_role_ids(current.user))
            # Locked, so a rename running now is either in these names or after this revision.
            names = dict(
                CustomRole.objects.select_for_update()
                .filter(organization_id=org_id, pk__in=custom_ids)
                .order_by("pk")
                .values_list("pk", "name")
            )
            names = {str(role_id): name for role_id, name in names.items()}
            InventoryBackdatingWindow.objects.create(
                id=window_id,
                organization_id=org_id,
                revision=seen + 1,
                window_hours=value,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=custom_ids,
                actor_custom_role_names_at_time=[
                    names.get(role_id, "Custom Inventory role") for role_id in custom_ids
                ],
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"window_id": window_id, "revision": seen + 1},
            apply=apply,
            target_type=TARGET,
            target_id=window_id,
            prior_snapshot={
                "schema_version": 1,
                "values": {"window_hours": before, "revision": seen},
            },
            new_snapshot={
                "schema_version": 1,
                "values": {"window_hours": value, "revision": seen + 1},
            },
        )

    return _run(context, COMMAND, request, build)
