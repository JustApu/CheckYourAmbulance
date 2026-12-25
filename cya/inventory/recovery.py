"""Personnel separation and property recovery (SPEC 10.13 PROP-9, IAZ-2, IAZ-5; issue #615).

A **recovery** is one recipient's separation: the checklist of the returnable property they still
have. It starts when the recipient is made inactive (``recipient_deactivated``, inside that
command) or when staff start it for someone who is leaving (``start_recovery``), and ends when
staff finish or cancel it. A recipient has at most one open.

Each **line** is one assignment with something outstanding. Its rows record what was listed,
recovered or removed, and the quantity outstanding after each (an asset counts as one).
``assignment_changed`` keeps them in step: it runs inside every assignment command, so a return
is recorded by the return itself, in whole or in part. Permanently issued property is not
outstanding (PROP-6), so it is never listed, and issuing it permanently removes it.

What does not come back is an **exception** (``record_exception``): a disposition and a reason. It
records a decision and changes nothing else. Nothing here returns, releases or writes off
property; those stay their own commands.

A line needs ``property`` at the asset's home or the quantity's source location. Finishing and
cancelling need it for every line.
"""

import datetime

from cya.accounts.fields import new_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory import stock
from cya.inventory.incidents import home_of
from cya.inventory.models import (
    MAX_RECOVERY_REASON,
    PROPERTY_RECOVERY_DISPOSITIONS,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyRecovery,
    PropertyRecoveryItem,
    Recipient,
)

START = "PROPERTY_RECOVERY_START"
EXCEPTION = "PROPERTY_RECOVERY_EXCEPTION"
FINISH = "PROPERTY_RECOVERY_FINISH"
CANCEL = "PROPERTY_RECOVERY_CANCEL"


def _reason(value):
    if not isinstance(value, str) or len(value) > MAX_RECOVERY_REASON or not value.strip():
        raise CommandRefused("REASON_REQUIRED")
    return value.strip()


def _leaves_on(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.date.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise CommandRefused("INVALID_LEAVES_ON") from None


# State ----------------------------------------------------------------------------------------


def outstanding_after(event):
    """How much of an assignment is still to come back after its latest ``event``: base units of
    a quantity; 1 or 0 for an asset. What is permanently issued is not (PROP-6)."""
    if event.outstanding_quantity is not None:
        return event.outstanding_quantity
    return 0 if event.event_type == "RETURNED" or event.kind == "PERMANENT" else 1


class Line:
    """One assignment on a checklist, from its rows in order."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.assignment = self.rows[-1].assignment
        self.sequence = self.rows[-1].sequence
        self.outstanding = self.rows[-1].outstanding
        self.exception = None
        self.recovered = self.removed = 0
        before = 0
        for row in self.rows:
            if row.event_type == "LISTED":
                # Property that is outstanding again needs a new decision.
                self.exception = None
            elif row.event_type == "EXCEPTION":
                self.exception = row
            elif row.event_type == "RECOVERED":
                self.recovered += before - row.outstanding
            else:
                self.removed += before - row.outstanding
            before = row.outstanding

    @property
    def settled(self):
        """Whether nothing of it is left to decide."""
        return self.outstanding == 0 or self.exception is not None


def lines_of(recovery):
    """The recovery's lines, in the order they were listed."""
    grouped = {}
    rows = PropertyRecoveryItem.objects.filter(
        organization_id=recovery.organization_id, recovery=recovery
    )
    for row in rows.select_related(
        "assignment__asset__item", "assignment__item", "assignment__variant", "actor_user"
    ).order_by("recorded_at", "assignment_id", "sequence"):
        grouped.setdefault(row.assignment_id, []).append(row)
    return [Line(sorted(rows, key=lambda row: row.sequence)) for rows in grouped.values()]


def latest(org_id, recipient_id):
    """The newest row of a recipient's recoveries, or None."""
    return (
        PropertyRecovery.objects.filter(organization_id=org_id, recipient_id=recipient_id)
        .order_by("-sequence")
        .first()
    )


def open_recovery(org_id, recipient_id):
    """The recipient's open recovery (its STARTED row), or None."""
    row = latest(org_id, recipient_id)
    return row if row is not None and row.event_type == "STARTED" else None


def ending_of(recovery):
    """The row that finished or cancelled ``recovery``, or None while it is open."""
    return PropertyRecovery.objects.filter(
        organization_id=recovery.organization_id, start=recovery
    ).first()


def outstanding_assignments(org_id, recipient_id):
    """``[(assignment, quantity outstanding)]`` of everything a recipient must still return."""
    rows = list(
        assignments.still_open(
            PropertyAssignment.objects.filter(organization_id=org_id, recipient_id=recipient_id)
        )
        .select_related("asset")
        .order_by("id")
    )
    newest = {}
    for event in PropertyAssignmentEvent.objects.filter(
        organization_id=org_id, assignment__in=[row.pk for row in rows]
    ).order_by("assignment_id", "sequence"):
        newest[event.assignment_id] = event
    found = ((row, outstanding_after(newest[row.pk])) for row in rows if row.pk in newest)
    return [(row, amount) for row, amount in found if amount]


# Writing --------------------------------------------------------------------------------------


def _signed(receipt, actor):
    return {
        "command": receipt,
        "actor_user": actor.user,
        "actor_roles_at_time": list(actor.roles),
        "actor_custom_roles_at_time": sorted(current_custom_role_ids(actor.user)),
        "recorded_at": receipt.recorded_at,
    }


def _header(receipt, actor, recipient, event_type, **values):
    previous = latest(recipient.organization_id, recipient.pk)
    return PropertyRecovery.objects.create(
        organization_id=recipient.organization_id,
        recipient=recipient,
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        **values,
        **_signed(receipt, actor),
    )


def _item(receipt, actor, recovery, assignment, event_type, *, sequence, outstanding, **values):
    return PropertyRecoveryItem.objects.create(
        organization_id=recovery.organization_id,
        recovery=recovery,
        assignment=assignment,
        sequence=sequence,
        event_type=event_type,
        outstanding=outstanding,
        **values,
        **_signed(receipt, actor),
    )


def _start(receipt, actor, recipient, found, *, recovery_id, leaves_on=None):
    recovery = _header(
        receipt,
        actor,
        recipient,
        "STARTED",
        id=recovery_id,
        cause="LEAVING" if recipient.active else "INACTIVE",
        leaves_on=leaves_on,
    )
    for assignment, amount in found:
        _item(receipt, actor, recovery, assignment, "LISTED", sequence=1, outstanding=amount)
    return recovery


def recipient_deactivated(receipt, actor, recipient):
    """Called inside the command that makes ``recipient`` inactive: start their recovery if
    anything is outstanding. One already open for their leaving goes on."""
    org_id = recipient.organization_id
    if open_recovery(org_id, recipient.pk) is not None:
        return None
    found = outstanding_assignments(org_id, recipient.pk)
    if not found:
        return None
    return _start(receipt, actor, recipient, found, recovery_id=new_id())


def assignment_changed(receipt, actor, assignment, event):
    """Called with every assignment event, inside its command: keep the open checklist's line in
    step with what is outstanding now."""
    if assignment.recipient_id is None:
        return
    recovery = open_recovery(assignment.organization_id, assignment.recipient_id)
    if recovery is None:
        return
    last = (
        PropertyRecoveryItem.objects.filter(recovery=recovery, assignment=assignment)
        .order_by("-sequence")
        .first()
    )
    before, now = (last.outstanding if last else 0), outstanding_after(event)
    if now == before:
        return
    if now > before:
        event_type = "LISTED"
    else:
        event_type = "RECOVERED" if event.event_type == "RETURNED" else "REMOVED"
    sequence = (last.sequence if last else 0) + 1
    _item(receipt, actor, recovery, assignment, event_type, sequence=sequence, outstanding=now)


# Commands -------------------------------------------------------------------------------------


def _plan(recovery_id, apply, values, **response):
    return Plan(
        response_body={"recovery_id": recovery_id, **response},
        apply=apply,
        target_type="PROPERTY_RECOVERY",
        target_id=recovery_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def _recipient(org_id, recipient_id, *, lock=False):
    rows = Recipient.objects.filter(organization_id=org_id, pk=recipient_id)
    row = (rows.select_for_update() if lock else rows).first()
    if row is None:
        raise CommandRefused("RECIPIENT_NOT_FOUND")
    return row


def _recovery(org_id, recovery_id):
    row = (
        PropertyRecovery.objects.filter(
            organization_id=org_id, pk=recovery_id, event_type="STARTED"
        )
        .select_related("recipient")
        .first()
    )
    if row is None:
        raise CommandRefused("RECOVERY_NOT_FOUND")
    return row


def _require_open(recovery):
    if ending_of(recovery) is not None:
        raise CommandRefused("RECOVERY_CLOSED")


def _require_every_line(actor, lines):
    """``property`` for every line. Someone who may see none of them is told nothing (IAZ-5)."""
    access = assets.Access(actor.user)
    allowed = [access.allows("property", home_of(assignment=line.assignment)) for line in lines]
    if not any(allowed):
        raise CommandRefused("RECOVERY_NOT_FOUND")
    if not all(allowed):
        raise CommandDenied(actor)


def start_recovery(*, recipient_id, leaves_on=None, **context):
    """Start the recovery of someone who is leaving, or of an inactive recipient who has none
    open. It needs ``property`` for at least one thing they have outstanding."""
    recipient_id = assignments.canonical_id(recipient_id)
    org_id = context["organization_id"]
    recovery_id = new_id()
    request = {
        "recipient_id": recipient_id,
        "leaves_on": None if leaves_on is None else str(leaves_on),
    }

    def visible(actor):
        found = outstanding_assignments(org_id, recipient_id)
        access = assets.Access(actor.user)
        if not any(access.allows("property", home_of(assignment=row)) for row, _amount in found):
            # Whether the recipient exists, or has property elsewhere, is not theirs to know.
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        return found

    def build(actor):
        day = _leaves_on(leaves_on)
        visible(actor)

        def apply(receipt, current):
            assets._lock(org_id)
            recipient = _recipient(org_id, recipient_id, lock=True)
            found = visible(current)
            if open_recovery(org_id, recipient_id) is not None:
                raise CommandRefused("RECOVERY_OPEN")
            if day is not None:
                if not recipient.active:
                    raise CommandRefused("INVALID_LEAVES_ON")
                if day < stock.agency_today(recipient.organization, receipt.recorded_at):
                    raise CommandRefused("INVALID_LEAVES_ON")
            _start(receipt, current, recipient, found, recovery_id=recovery_id, leaves_on=day)

        return _plan(recovery_id, apply, {"started": True}, recipient_id=recipient_id)

    return assignments._run(context, START, request, build)


def record_exception(*, recovery_id, assignment_id, revision, disposition, reason, **context):
    """Record that a line is not being recovered: what was decided and why. ``revision`` is the
    line's last sequence. It may be recorded again when the decision changes."""
    recovery_id = assignments.canonical_id(recovery_id)
    assignment_id = assignments.canonical_id(assignment_id)
    org_id = context["organization_id"]
    request = {
        "recovery_id": recovery_id,
        "assignment_id": assignment_id,
        "revision": revision,
        "disposition": disposition,
        "reason": reason,
    }

    def line_of(actor, recovery):
        for line in lines_of(recovery):
            if str(line.assignment.pk) == assignment_id:
                if not assets.Access(actor.user).allows(
                    "property", home_of(assignment=line.assignment)
                ):
                    break
                return line
        raise CommandRefused("LINE_NOT_FOUND")

    def build(actor):
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise CommandRefused("INVALID_REVISION")
        if disposition not in PROPERTY_RECOVERY_DISPOSITIONS:
            raise CommandRefused("INVALID_DISPOSITION")
        text = _reason(reason)
        line_of(actor, _recovery(org_id, recovery_id))

        def apply(receipt, current):
            assets._lock(org_id)
            recovery = _recovery(org_id, recovery_id)
            line = line_of(current, recovery)
            _require_open(recovery)
            if line.sequence != revision:
                raise CommandRefused("STALE_REVISION")
            if line.outstanding == 0:
                raise CommandRefused("NOTHING_OUTSTANDING")
            _item(
                receipt,
                current,
                recovery,
                line.assignment,
                "EXCEPTION",
                sequence=line.sequence + 1,
                outstanding=line.outstanding,
                disposition=disposition,
                reason=text,
            )

        return _plan(
            recovery_id,
            apply,
            {"assignment_id": assignment_id, "disposition": disposition},
            assignment_id=assignment_id,
        )

    return assignments._run(context, EXCEPTION, request, build)


def _end(context, command_type, recovery_id, request, event_type, reason, check):
    recovery_id = assignments.canonical_id(recovery_id)
    org_id = context["organization_id"]

    def build(actor):
        text = "" if reason is None else _reason(reason)
        _require_every_line(actor, lines_of(_recovery(org_id, recovery_id)))

        def apply(receipt, current):
            assets._lock(org_id)
            recovery = _recovery(org_id, recovery_id)
            lines = lines_of(recovery)
            _require_every_line(current, lines)
            _require_open(recovery)
            check(recovery, lines)
            _header(receipt, current, recovery.recipient, event_type, start=recovery, reason=text)

        return _plan(recovery_id, apply, {"ended": event_type})

    return assignments._run(context, command_type, {"recovery_id": recovery_id, **request}, build)


def finish_recovery(*, recovery_id, **context):
    """End a recovery once every line was recovered, removed or given a disposition."""

    def check(_recovery_row, lines):
        if not all(line.settled for line in lines):
            raise CommandRefused("LINES_OUTSTANDING")

    return _end(context, FINISH, recovery_id, {}, "FINISHED", None, check)


def cancel_recovery(*, recovery_id, reason, **context):
    """End the recovery of someone who is staying after all. An inactive recipient's goes on:
    it is finished, or they are made active first."""

    def check(recovery, _lines):
        if not recovery.recipient.active:
            raise CommandRefused("RECIPIENT_INACTIVE")

    return _end(context, CANCEL, recovery_id, {"reason": reason}, "CANCELLED", reason, check)


# Reading --------------------------------------------------------------------------------------


def visible_lines(access, recovery):
    """The lines whose property the viewer may manage (IAZ-5)."""
    return [
        line
        for line in lines_of(recovery)
        if access.allows("property", home_of(assignment=line.assignment))
    ]
