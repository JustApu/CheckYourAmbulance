"""Property acknowledgment and possession verification (SPEC 10.13 PROP-7, PROP-8, IAZ-2, INVM-5,
OQ-99; issue #614).

**Policies.** ``set_policy`` (*inventory settings* at the agency root) makes a category or an item
need acknowledgment, possession verification or both. An item's policy wins over its category's;
``NONE`` removes a scope's own.

**Requests.** Only an assignment to a recipient is confirmed. Each need has its own append-only
history (``property_acknowledgment``, ``possession_verification``): ``REQUESTED`` with the terms
in force then, ``REMINDED``, ``MISSED`` once the deadline passes, ``CONFIRMED``, and ``CLOSED``.
A late confirmation follows the missed one, and both stay.

- *Acknowledgment* is asked for when property is assigned under a policy, a permanent issue
  included, and at any time by ``set_acknowledgment`` for one assignment, which can also exempt
  it, with a reason. Setting a policy does not reach back to earlier assignments.
- *Possession verification* is asked for by the job each period while the property is outstanding
  (a permanent issue is not, PROP-6). The first period runs from the assignment or from when the
  policy was set, whichever is later, so setting one never creates a backlog.

**Confirming.** ``confirm``: a linked user confirms their own property without a grant. For a
recipient with no account, staff with ``property`` at the assignment's home location record it,
with its date and evidence. Nobody confirms for a linked user, active or not.

**Endings.** The return or permanent issue of the property closes its open requests in the same
command (``assignment_changed``); removing the policy ends an open possession request.

Nothing here changes an assignment, custody, a status or the ledger.

**The job** (``request_property_confirmations``) writes each step as its own audited worker
command. After an agency subscribes to Inventory again, a deadline that passed while it was off is
recorded without a notice, reminders count from that day, and a possession period that ended while
it was off is skipped (INVM-5).
"""

import datetime
import json
import logging
from dataclasses import dataclass
from uuid import uuid4

from django.db import DatabaseError
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import (
    Actor,
    CommandDenied,
    CommandRefused,
    OutcomeUnknown,
    Plan,
    RetryLater,
    run_command,
)
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory import stock
from cya.inventory.incidents import home_of, is_own
from cya.inventory.models import (
    MAX_CONFIRMATION_DAYS,
    MAX_CONFIRMATION_INTERVAL,
    MAX_CONFIRMATION_TEXT,
    PROPERTY_CONFIRMATION_NEEDS,
    PROPERTY_CONFIRMATION_UNITS,
    CatalogItem,
    PossessionVerification,
    PropertyAcknowledgment,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyConfirmationPolicy,
)
from cya.inventory.property_audits import _add
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
POLICY_SET = "PROPERTY_CONFIRMATION_POLICY_SET"
ACKNOWLEDGMENT_SET = "PROPERTY_ACKNOWLEDGMENT_SET"
RECORD = "PROPERTY_CONFIRMATION_RECORD"
JOB = "PROPERTY_CONFIRMATION_JOB"
SERVICE = "worker.property_confirmations"
ACKNOWLEDGMENT, POSSESSION = PROPERTY_CONFIRMATION_NEEDS
MODELS = {ACKNOWLEDGMENT: PropertyAcknowledgment, POSSESSION: PossessionVerification}
DEFAULT_RESPOND_DAYS = 7  # OQ-99
DEFAULT_REMINDER_DAYS = 3
MAX_LIMIT = 500
# The shortest a unit can be, to keep a possession deadline inside its period.
UNIT_DAYS = {"DAYS": 1, "WEEKS": 7, "MONTHS": 28}
NOTICES = {
    "REQUESTED": "inventory.property_confirmation_requested",
    "REMINDED": "inventory.property_confirmation_reminder",
    "MISSED": "inventory.property_confirmation_missed",
}


# Validation -----------------------------------------------------------------------------------


def _need(value):
    if value not in PROPERTY_CONFIRMATION_NEEDS:
        raise CommandRefused("INVALID_NEED")
    return value


def _whole(value, maximum, code):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise CommandRefused(code)
    return value


def _text(value, code):
    if not isinstance(value, str) or len(value) > MAX_CONFIRMATION_TEXT or not value.strip():
        raise CommandRefused(code)
    return value.strip()


def _day(value):
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.date.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise CommandRefused("INVALID_CONFIRMED_ON") from None


# Policies -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class InForce:
    """A policy that applies, and the instant its scope has required it since."""

    policy: PropertyConfirmationPolicy
    since: datetime.datetime


class Policies:
    """An agency's policies for one need, read once."""

    def __init__(self, org_id, need):
        self.latest = {}  # scope key -> its newest version
        self._since = {}
        rows = PropertyConfirmationPolicy.objects.filter(organization_id=org_id, need=need)
        for row in rows.order_by("revision"):
            key = str(row.item_id) if row.scope == "ITEM" else ("CATEGORY", row.category)
            if row.policy == "NONE":
                self._since.pop(key, None)
            else:
                self._since.setdefault(key, row.recorded_at)
            self.latest[key] = row

    def item(self, item_id):
        return self.latest.get(str(item_id))

    def category(self, name):
        return self.latest.get(("CATEGORY", name))

    def categories(self):
        return {key[1] for key in self.latest if isinstance(key, tuple)}

    def for_item(self, item):
        """What applies to ``item``: its own policy, else its category's, or None."""
        for key in (str(item.pk), ("CATEGORY", item.category)):
            if key in self._since:
                return InForce(self.latest[key], self._since[key])
        return None


def _require_settings(actor):
    if not stock.allowed_at_root(actor.user, "inventory_settings"):
        raise CommandDenied(actor)


def _policy_terms(need, policy, respond_days, reminder_days, interval_unit, interval_count):
    """The checked terms of a policy, as its columns."""
    given = (respond_days, reminder_days, interval_unit, interval_count)
    if policy == "NONE":
        if any(value is not None for value in given):
            raise CommandRefused("INVALID_POLICY")
        return dict.fromkeys(
            ("respond_days", "reminder_days", "interval_unit", "interval_count"), None
        )
    if policy != "REQUIRED":
        raise CommandRefused("INVALID_POLICY")
    _whole(respond_days, MAX_CONFIRMATION_DAYS, "INVALID_RESPOND_DAYS")
    _whole(reminder_days, MAX_CONFIRMATION_DAYS, "INVALID_REMINDER_DAYS")
    if need == ACKNOWLEDGMENT:
        if interval_unit is not None or interval_count is not None:
            raise CommandRefused("INVALID_INTERVAL")
    else:
        if interval_unit not in PROPERTY_CONFIRMATION_UNITS:
            raise CommandRefused("INVALID_INTERVAL")
        _whole(interval_count, MAX_CONFIRMATION_INTERVAL, "INVALID_INTERVAL")
        if respond_days >= interval_count * UNIT_DAYS[interval_unit]:
            # One period's request must end before the next one's begins.
            raise CommandRefused("DEADLINE_AFTER_NEXT")
    return {
        "respond_days": respond_days,
        "reminder_days": reminder_days,
        "interval_unit": interval_unit,
        "interval_count": interval_count,
    }


def set_policy(
    *,
    need,
    scope,
    revision,
    policy,
    category=None,
    item_id=None,
    respond_days=None,
    reminder_days=None,
    interval_unit=None,
    interval_count=None,
    **context,
):
    """Set, change or remove (``NONE``) one need's policy for a category or an item. ``revision``
    is the scope's current one (0 when it has none)."""
    org_id = context["organization_id"]
    policy_id = new_id()
    terms = {
        "respond_days": respond_days,
        "reminder_days": reminder_days,
        "interval_unit": interval_unit,
        "interval_count": interval_count,
    }
    request = {
        "need": need,
        "scope": scope,
        "revision": revision,
        "policy": policy,
        "category": category,
        "item_id": None if item_id is None else str(item_id),
        **terms,
    }

    def build(actor):
        _require_settings(actor)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise CommandRefused("INVALID_REVISION")
        _need(need)
        checked = _policy_terms(need, policy, **terms)
        chosen_item = chosen_category = None
        if scope == "CATEGORY" and item_id is None:
            chosen_category = assignments._category(category)
        elif scope == "ITEM" and category is None:
            chosen_item = assignments._id(item_id, "ITEM_NOT_FOUND")
            if chosen_item is None:
                raise CommandRefused("ITEM_NOT_FOUND")
        else:
            raise CommandRefused("INVALID_SCOPE")

        def apply(receipt, current):
            assets._lock(org_id)
            _require_settings(current)
            if chosen_item is not None:
                item = CatalogItem.objects.filter(organization_id=org_id, pk=chosen_item).first()
                if item is None:
                    raise CommandRefused("ITEM_NOT_FOUND")
                if item.kind != "INVENTORY" or item.tracking_mode not in (
                    "RETURNABLE",
                    "INDIVIDUAL",
                ):
                    raise CommandRefused("ITEM_NOT_ASSIGNABLE")
            policies = Policies(org_id, need)
            latest = (
                policies.item(chosen_item)
                if chosen_item is not None
                else policies.category(chosen_category)
            )
            if (latest.revision if latest else 0) != revision:
                raise CommandRefused("STALE_REVISION")
            if latest is None:
                unchanged = policy == "NONE"
            else:
                unchanged = latest.policy == policy and all(
                    getattr(latest, name) == value for name, value in checked.items()
                )
            if unchanged:
                raise CommandRefused("NO_CHANGE")
            PropertyConfirmationPolicy.objects.create(
                id=policy_id,
                organization_id=org_id,
                need=need,
                scope=scope,
                category=chosen_category,
                item_id=chosen_item,
                revision=revision + 1,
                policy=policy,
                **checked,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"policy_id": policy_id},
            apply=apply,
            target_type="PROPERTY_CONFIRMATION_POLICY",
            target_id=policy_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"need": need, "scope": scope, "policy": policy, **checked},
            },
        )

    return assignments._run(context, POLICY_SET, request, build)


# State ----------------------------------------------------------------------------------------


class State:
    """Where one need of one assignment stands, from its history in order."""

    def __init__(self, need, rows=()):
        self.need = need
        self.rows = list(rows)
        self.sequence = self.rows[-1].sequence if self.rows else 0
        self.request = self.confirmed = self.missed = self.ended = self.last_notice = None
        for row in self.rows:
            if row.event_type == "REQUESTED":
                self.request = row
                self.confirmed = self.missed = self.ended = None
            elif row.event_type == "CONFIRMED":
                self.confirmed = row
            elif row.event_type == "MISSED":
                self.missed = row
            elif row.event_type in ("CLOSED", "EXEMPTED"):
                self.ended = row
            if row.event_type in NOTICES:
                self.last_notice = row.occurred_on

    @property
    def open(self):
        """Whether a request waits for its confirmation, its deadline passed or not."""
        return self.request is not None and self.confirmed is None and self.ended is None

    @property
    def exempt(self):
        return self.ended is not None and self.ended.event_type == "EXEMPTED"


def states_of(org_id, need, assignment_rows):
    """``{assignment id: State}`` of the given assignments (a list or a query), read together."""
    found = {}
    rows = MODELS[need].objects.filter(organization_id=org_id, assignment__in=assignment_rows)
    for row in rows.select_related("actor_user").order_by("assignment_id", "sequence"):
        found.setdefault(str(row.assignment_id), []).append(row)
    return {key: State(need, steps) for key, steps in found.items()}


def state_of(assignment, need):
    states = states_of(assignment.organization_id, need, [assignment.pk])
    return states.get(str(assignment.pk)) or State(need)


def is_outstanding(event):
    """Whether, after its latest ``event``, any of an assignment is still to come back: not
    returned, and not all permanently issued (PROP-6)."""
    if event.outstanding_quantity is not None:
        return event.outstanding_quantity > 0
    return event.event_type != "RETURNED" and event.kind != "PERMANENT"


# Writing --------------------------------------------------------------------------------------


def _step(receipt, actor, assignment, state, event_type, *, occurred_on, notify=True, **values):
    user = actor.user
    row = MODELS[state.need].objects.create(
        organization_id=assignment.organization_id,
        assignment=assignment,
        sequence=state.sequence + 1,
        event_type=event_type,
        request=None if event_type in ("REQUESTED", "EXEMPTED") else state.request,
        occurred_on=occurred_on,
        command=receipt,
        actor_user=user,
        actor_roles_at_time=[] if user is None else list(actor.roles),
        actor_custom_roles_at_time=[] if user is None else sorted(current_custom_role_ids(user)),
        recorded_at=receipt.recorded_at,
        **values,
    )
    if notify and event_type in NOTICES:
        from cya.inventory import notices

        request = row if event_type == "REQUESTED" else state.request
        notices.confirmation(
            receipt,
            row,
            need=state.need,
            due_on=request.due_on,
            event=NOTICES[event_type],
        )
    return row


def _request_terms(today, respond_days, reminder_days):
    return {
        "occurred_on": today,
        "due_on": today + datetime.timedelta(days=respond_days),
        "reminder_days": reminder_days,
    }


def _today(assignment, receipt):
    return stock.agency_today(assignment.organization, receipt.recorded_at)


def assignment_changed(receipt, actor, assignment, event):
    """Called with every assignment event, inside its command: ask for the acknowledgment a
    policy requires of a new assignment, or close what no longer needs confirming."""
    if assignment.assignee_kind != "RECIPIENT":
        return
    if event.event_type == "ASSIGNED":
        item = assignment.item if assignment.asset_id is None else assignment.asset.item
        found = Policies(assignment.organization_id, ACKNOWLEDGMENT).for_item(item)
        if found is not None:
            terms = _request_terms(
                _today(assignment, receipt), found.policy.respond_days, found.policy.reminder_days
            )
            state = State(ACKNOWLEDGMENT)
            _step(receipt, actor, assignment, state, "REQUESTED", policy=found.policy, **terms)
        return
    ended = []
    if assignments.is_closed(event):
        ended.append(ACKNOWLEDGMENT)
    if not is_outstanding(event):
        ended.append(POSSESSION)
    for need in ended:
        state = state_of(assignment, need)
        if state.open:
            today = _today(assignment, receipt)
            _step(receipt, actor, assignment, state, "CLOSED", occurred_on=today)


def _open_assignment(org_id, assignment_id, *, lock=False):
    row = assignments._assignment(org_id, assignment_id, lock=lock)
    if row.assignee_kind != "RECIPIENT":
        raise CommandRefused("NOT_A_RECIPIENT")
    if assignments.is_closed(assignments.latest_event(row)):
        raise CommandRefused("ASSIGNMENT_RETURNED")
    return row


def _plan(assignment_id, apply, values):
    return Plan(
        response_body={"assignment_id": assignment_id},
        apply=apply,
        target_type="PROPERTY_ASSIGNMENT",
        target_id=assignment_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def confirm(*, assignment_id, need, request_id, confirmed_on=None, evidence="", **context):
    """Confirm an open request (PROP-7, PROP-8): the linked user for their own property, or staff
    for a recipient with no account, with ``confirmed_on`` and written ``evidence``."""
    assignment_id = assignments.canonical_id(assignment_id)
    org_id = context["organization_id"]
    request = {
        "assignment_id": assignment_id,
        "need": need,
        "request_id": str(request_id),
        "confirmed_on": None if confirmed_on is None else str(confirmed_on),
        "evidence": evidence,
    }

    def own(actor, row):
        if is_own(actor.user, row):
            return True
        assets._require(actor, "property", home_of(assignment=row))
        if row.recipient.user_id is not None:
            raise CommandRefused("THEIR_ACCOUNT_CONFIRMS")
        return False

    def build(actor):
        _need(need)
        if own(actor, assignments._assignment(org_id, assignment_id)):
            if confirmed_on is not None or evidence:
                raise CommandRefused("EVIDENCE_NOT_ALLOWED")
            day, text = None, ""
        else:
            day, text = _day(confirmed_on), _text(evidence, "EVIDENCE_REQUIRED")

        def apply(receipt, current):
            assets._lock(org_id)
            row = _open_assignment(org_id, assignment_id, lock=True)
            # The lock is taken after authorization; authorize again on the locked row.
            if own(current, row) != (day is None):
                raise CommandRefused("STALE_REVISION")
            state = state_of(row, need)
            if state.request is None or str(state.request.pk) != str(request_id):
                raise CommandRefused("REQUEST_NOT_FOUND")
            if state.confirmed is not None:
                raise CommandRefused("ALREADY_CONFIRMED")
            if not state.open:
                raise CommandRefused("REQUEST_CLOSED")
            today = _today(row, receipt)
            if day is not None:
                first = state.request.occurred_on
                if need == ACKNOWLEDGMENT:
                    # A receipt signed when the property was handed over counts.
                    assigned = PropertyAssignmentEvent.objects.get(assignment=row, sequence=1)
                    first = min(first, stock.agency_today(row.organization, assigned.recorded_at))
                if not first <= day <= today:
                    raise CommandRefused("INVALID_CONFIRMED_ON")
            _step(
                receipt, current, row, state, "CONFIRMED", occurred_on=day or today, evidence=text
            )

        return _plan(assignment_id, apply, {"need": need, "confirmed": True})

    return assignments._run(context, RECORD, request, build)


def set_acknowledgment(
    *,
    assignment_id,
    revision,
    required,
    reason,
    respond_days=None,
    reminder_days=None,
    **context,
):
    """Require acknowledgment of one assignment, or exempt it, with a reason (PROP-7). It wins
    over any policy. ``revision`` is the acknowledgment history's last sequence (0: none)."""
    assignment_id = assignments.canonical_id(assignment_id)
    org_id = context["organization_id"]
    request = {
        "assignment_id": assignment_id,
        "revision": revision,
        "required": required,
        "reason": reason,
        "respond_days": respond_days,
        "reminder_days": reminder_days,
    }

    def build(actor):
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise CommandRefused("INVALID_REVISION")
        if not isinstance(required, bool):
            raise CommandRefused("INVALID_POLICY")
        text = _text(reason, "REASON_REQUIRED")
        if required:
            _whole(respond_days, MAX_CONFIRMATION_DAYS, "INVALID_RESPOND_DAYS")
            _whole(reminder_days, MAX_CONFIRMATION_DAYS, "INVALID_REMINDER_DAYS")
        elif respond_days is not None or reminder_days is not None:
            raise CommandRefused("INVALID_POLICY")
        row = assignments._assignment(org_id, assignment_id)
        assets._require(actor, "property", home_of(assignment=row))

        def apply(receipt, current):
            assets._lock(org_id)
            row = _open_assignment(org_id, assignment_id, lock=True)
            assets._require(current, "property", home_of(assignment=row))
            state = state_of(row, ACKNOWLEDGMENT)
            if state.sequence != revision:
                raise CommandRefused("STALE_REVISION")
            if state.confirmed is not None:
                raise CommandRefused("ALREADY_CONFIRMED")
            if state.open if required else state.exempt:
                raise CommandRefused("NO_CHANGE")
            today = _today(row, receipt)
            if required:
                terms = _request_terms(today, respond_days, reminder_days)
                _step(receipt, current, row, state, "REQUESTED", reason=text, **terms)
            else:
                _step(receipt, current, row, state, "EXEMPTED", occurred_on=today, reason=text)

        return _plan(assignment_id, apply, {"need": ACKNOWLEDGMENT, "required": required})

    return assignments._run(context, ACKNOWLEDGMENT_SET, request, build)


# The job --------------------------------------------------------------------------------------


@dataclass
class ConfirmationReport:
    requested: int = 0
    reminded: int = 0
    missed: int = 0
    closed: int = 0
    skipped: int = 0  # changed by someone else since the pass read it
    waiting: int = 0
    errors: int = 0


COUNTERS = {
    "REQUESTED": "requested",
    "REMINDED": "reminded",
    "MISSED": "missed",
    "CLOSED": "closed",
}


@dataclass(frozen=True)
class Facts:
    """What the job knows of one open assignment to a recipient."""

    row: PropertyAssignment
    outstanding: bool
    since: datetime.date  # when it was assigned, or last became returnable again


def _open_facts(org):
    rows = assignments.still_open(
        PropertyAssignment.objects.filter(organization_id=org.pk, assignee_kind="RECIPIENT")
    )
    latest, since = {}, {}
    events = PropertyAssignmentEvent.objects.filter(
        organization_id=org.pk, assignment__in=rows.values("pk")
    )
    for event in events.order_by("assignment_id", "sequence"):
        key = event.assignment_id
        if key not in latest or (is_outstanding(event) and not is_outstanding(latest[key])):
            since[key] = stock.agency_today(org, event.recorded_at)
        latest[key] = event
    found = rows.select_related("asset__item", "item", "recipient__user").order_by("id")
    return [
        Facts(row, is_outstanding(latest[row.pk]), since[row.pk])
        for row in found
        if row.pk in latest
    ]


def next_period(policy, start, resumed_on=None):
    """The day the next possession request is due: one period after ``start``, or, when that fell
    while the agency was without Inventory, the first period day after it came back."""
    count = 1
    while True:
        day = _add(start, policy.interval_unit, policy.interval_count * count)
        if resumed_on is None or day >= resumed_on:
            return day
        count += 1


def next_step(org, facts, state, policies, today, resumed_on):
    """What the job writes now for one assignment and need: ``(event type, values)`` or None."""
    request = state.request
    found = None
    if state.need == POSSESSION:
        item = facts.row.item if facts.row.asset_id is None else facts.row.asset.item
        found = policies.for_item(item)
        if found is None:
            # Checked before the deadline: what nobody requires any more was not missed.
            return ("CLOSED", {}) if state.open else None
    if state.open and state.missed is None and today > request.due_on:
        silent = resumed_on is not None and request.due_on < resumed_on
        return "MISSED", {"notify": not silent}
    if found is not None and facts.outstanding and (not state.open or state.missed is not None):
        start = max(facts.since, stock.agency_today(org, found.since))
        if request is not None:
            start = max(start, request.occurred_on)
        if today >= next_period(found.policy, start, resumed_on):
            policy = found.policy
            terms = _request_terms(today, policy.respond_days, policy.reminder_days)
            return "REQUESTED", {"policy": policy, **terms}
    if state.open:
        last = state.last_notice if resumed_on is None else max(state.last_notice, resumed_on)
        if today >= last + datetime.timedelta(days=request.reminder_days):
            return "REMINDED", {}
    return None


def _write(org_id, facts, state, event_type, values, today):
    """One audited worker command that writes one step, if nothing changed since it was read."""
    assignment_id = str(facts.row.pk)
    key = json.dumps(
        [state.need, assignment_id, str(state.sequence + 1), event_type, today.isoformat()],
        separators=(",", ":"),
    )
    body = {
        "assignment_id": assignment_id,
        "need": state.need,
        "event_type": event_type,
        "sequence": state.sequence + 1,
    }
    correlation = str(uuid4())

    def authorize(org):
        # Every assignment and confirmation command takes this lock first.
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def build(_actor):
        row = _open_assignment(org_id, assignment_id)
        current = state_of(row, state.need)
        if current.sequence != state.sequence:
            raise CommandRefused("STALE_REVISION")
        latest = assignments.latest_event(row)
        if event_type == "REQUESTED" and not is_outstanding(latest):
            raise CommandRefused("STALE_REVISION")
        if state.need == POSSESSION:
            # The policy may have changed since the pass read it.
            item = row.item if row.asset_id is None else row.asset.item
            found = Policies(org_id, POSSESSION).for_item(item)
            if (found is None) != (event_type == "CLOSED"):
                raise CommandRefused("STALE_REVISION")
            if event_type == "REQUESTED" and found.policy.pk != values["policy"].pk:
                raise CommandRefused("STALE_REVISION")

        def apply(receipt, actor):
            _step(receipt, actor, row, current, event_type, **{"occurred_on": today, **values})

        return Plan(
            response_body=body,
            apply=apply,
            target_type="PROPERTY_ASSIGNMENT",
            target_id=assignment_id,
            new_snapshot={"schema_version": 1, "values": body},
        )

    return run_command(
        organization_id=org_id,
        operation_id=str(worker_operation_id(org_id, SERVICE, JOB, key)),
        command_type=JOB,
        request_digest=digest(body),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=build,
    )


def run_confirmations(organization_id, *, now=None, limit=50, resumed_at=None):
    """One pass: at most one step per assignment and need, and ``limit`` steps in all; the rest
    wait for the next pass."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
    org = Organization.objects.get(pk=organization_id)
    org_id = str(org.pk)
    today = stock.agency_today(org, now or timezone.now())
    resumed_on = None if resumed_at is None else stock.agency_today(org, resumed_at)
    report = ConfirmationReport()
    facts = _open_facts(org)
    written = 0
    for need in PROPERTY_CONFIRMATION_NEEDS:
        policies = Policies(org_id, need)
        states = states_of(org_id, need, [found.row.pk for found in facts])
        for found in facts:
            state = states.get(str(found.row.pk)) or State(need)
            step = next_step(org, found, state, policies, today, resumed_on)
            if step is None:
                continue
            if written >= limit:
                report.waiting += 1
                continue
            event_type, values = step
            try:
                _write(org_id, found, state, event_type, values, today)
            except CommandRefused:
                report.skipped += 1
                continue
            except (DatabaseError, RetryLater, OutcomeUnknown, AuditPersistenceFailure):
                # One assignment's failure never blocks the others; it is still due next time.
                logger.error("property confirmation step unavailable (%s)", event_type)
                report.errors += 1
                continue
            written += 1
            name = COUNTERS[event_type]
            setattr(report, name, getattr(report, name) + 1)
    return report
