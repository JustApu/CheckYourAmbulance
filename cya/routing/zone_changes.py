"""Changing an agency's time zone (SPEC 15.1.0 TIME-5 "Changing the zone"; issue #481).

An operator changes an agency's IANA zone with change_agency_zone, in the schema-owner role,
after a dry run (preview) that shows each slot's new schedule revision and each obligation that
would be retired. The change takes the new zone, an effective instant (now or later) and a reason.

**Recording.** The change is recorded first in the routing database, Pending
(AgencyZoneChange with no end), in one routing transaction with its routing audit event
(AGENCY_ZONE_CHANGE_RECORDED), whose outbox copy reaches the agency's own audit log. It is refused
for a name that is not an IANA zone or is the agency's current zone, an agency that is not active
or suspended, an agency that already has a Pending change ("Later instants": at most one, checked
under the agency row's lock and by an insert trigger), and a schedule, of a slot or of an asset's
checks, that already has a revision effective at or after the instant (a new revision must take
effect after it). Until its
fence is raised, and unless the agency's database already has it, the operator may cancel it
(cancel_change, AGENCY_ZONE_CHANGE_CANCELLED).

**Applying** (apply_change), at once for a change effective now and otherwise by the recurring job
(run) once it is due, in two transactions, one per database (TEN-4):
1. The fence. The run raises the agency's maintenance fence for the change (ZONE, naming its
   operation id; AGENCY_ZONE_FENCE_ON), waits the migration drain for requests and live-update
   sockets that passed the fence before it went up, then takes the agency's lock, which waits for
   every running job. Before raising it, the run checks in the agency's database that the
   agency's transaction would not be refused (the agency is still in the old zone and no schedule has
   since gained a revision effective at or after the instant), so a change that cannot apply
   alerts each run without taking the agency down. If the lock is not free within
   AGENCY_LOCK_TIMEOUT seconds, or the fence is already held by a migration, a restore, an
   operator or another change, it applies nothing, leaves another holder's fence as it was, and
   lowers the change's own fence (AGENCY_ZONE_FENCE_OFF), whichever run raised it, once it holds
   the agency's lock and has found no receipt of the agency's transaction; the change stays
   Pending ("Raising it"). If the lock is still taken, or the receipt can't be read, the fence
   stays raised and the next run resumes the change.
2. The agency's transaction (cya.schedules.zone_change), unless its receipt already committed
   under the change's operation id.
3. One routing transaction: the routing entry's copy of the zone is set (#484), the change is
   marked Applied, the fence held for it is lowered (the agency's migrations read just before,
   as at every lowering, and a new generation), and AGENCY_ZONE_CHANGE_APPLIED is recorded. A
   database trigger refuses the APPLIED end while the change's fence is still up, so no stop
   leaves the change Applied with the agency still fenced ("Lowering it").
A run that stops leaves the change Pending, possibly with its fence still raised ("After a stop").
Each run of the job looks for every agency whose fence is held for a zone change, as well as for
Pending changes now due, and resumes each: it raises the fence unless it is already held for the
change, skips the agency's transaction if its receipt exists, and commits the routing transaction.
An Applied change is never applied again. Once the agency's transaction has committed, a failure
never lowers the fence: the agency stays unavailable rather than seen with one database changed and
not the other, and the job alerts until it is finished.

The email notice to the agency's Administrators when a change is recorded or cancelled is
cya.routing.zone_notices: the command sends it, and each run of the job sends any not yet sent.

An operator's agency_maintenance --on or --off overrides a zone change's fence like a migration's
(cya.routing.schema): the change stays Pending, and the job does not apply it while another holder
has the fence.
"""

import getpass
import os
import time
import uuid
import zoneinfo
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone

from cya.accounts.fields import new_id, new_ordered_id
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import (
    ZONE_OPERATOR_MAX,
    ZONE_REASON_MAX,
    Agency,
    AgencyZoneChange,
    AgencyZoneChangeEnd,
)
from cya.routing.schema import (
    AgencyBusy,
    FenceHeld,
    agency_lock,
    drain_seconds,
    drop_begun,
    lock_name,
    lower_zone_fence,
    raise_zone_fence,
    zone_change_hook,
    zone_fence_operation,
)

RECORDED = "AGENCY_ZONE_CHANGE_RECORDED"
CANCELLED = "AGENCY_ZONE_CHANGE_CANCELLED"
APPLIED = "AGENCY_ZONE_CHANGE_APPLIED"
LATER_SHOWN = 20
FENCE_ON = "AGENCY_ZONE_FENCE_ON"
FENCE_OFF = "AGENCY_ZONE_FENCE_OFF"
TARGET = "agency_zone_change"
RECORDABLE = (Agency.ACTIVE, Agency.SUSPENDED)
# A Pending change is applied while the agency is still served or read (TEN-14's offboarding
# agency included); never once its drop has begun or it is closed.
APPLICABLE = (Agency.ACTIVE, Agency.SUSPENDED, Agency.OFFBOARDING)
JOB_LABEL = "zone change job (apply_zone_changes)"
# As long as a migration waits for running jobs (for_agencies MIGRATE_LOCK_TIMEOUT).
AGENCY_LOCK_TIMEOUT = 900
# How long a cancellation waits for a run (or a notice being sent) to release the job's lock.
CANCEL_LOCK_WAIT_SECONDS = 60


class ZoneChangeRefused(ValueError):
    """The request is not permitted; code is a safe reason code, the message says why."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ZoneChangeBlocked(RuntimeError):
    """The change was not applied this run and stays Pending; code says why."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ZoneJobBusy(RuntimeError):
    """Another run of the zone job (or an immediate apply) holds the job's lock."""


def who():
    """Who runs the command: $SUDO_USER, else the login."""
    try:
        return os.environ.get("SUDO_USER") or getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


def require_owner():
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise ZoneChangeRefused("schema_owner", "a zone change requires the schema-owner role")


def checked_zone(name):
    if not isinstance(name, str) or name not in zoneinfo.available_timezones():
        raise ZoneChangeRefused("invalid_zone", "the zone is not an IANA time zone")
    return name


def checked_reason(text):
    text = " ".join(str(text or "").split())
    if not 1 <= len(text) <= ZONE_REASON_MAX:
        raise ZoneChangeRefused(
            "invalid_reason", f"a reason of 1 to {ZONE_REASON_MAX} characters is required"
        )
    return text


def _instant(value):
    return value.astimezone(zoneinfo.ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _agency(agency_id):
    try:
        uuid.UUID(str(agency_id))
    except ValueError:
        raise ZoneChangeRefused("no_agency", "no such agency") from None
    agency = Agency.objects.using(ROUTING_ALIAS).filter(pk=str(agency_id)).first()
    if agency is None:
        raise ZoneChangeRefused("no_agency", "no such agency")
    return agency


def pending_change(agency_id):
    """The agency's Pending change (no end), or None."""
    return (
        AgencyZoneChange.objects.using(ROUTING_ALIAS)
        .filter(agency_id=str(agency_id), end__isnull=True)
        .first()
    )


def _spec(change):
    ZoneChange = zone_change_hook("ZoneChange")

    return ZoneChange(
        operation_id=str(change.operation_id),
        old_zone=change.old_zone,
        new_zone=change.new_zone,
        effective_at=change.effective_at,
        reason=change.reason,
    )


@dataclass(frozen=True)
class Preview:
    """The dry run: what the change would write, read now."""

    agency_id: str
    old_zone: str
    new_zone: str
    effective_at: datetime
    revisions: list
    retirements: list
    # What the schedules that other modules keep get, one line each (issue #839).
    other_revisions: list


def _later_text(later):
    """Which schedules have a later revision; an agency may have one for each of many assets."""
    more = f" and {len(later) - LATER_SHOWN} more" if len(later) > LATER_SHOWN else ""
    return (
        "these schedules have a revision effective at or after the instant: "
        + ", ".join(later[:LATER_SHOWN])
        + more
    )


def _read_agency(agency, new_zone, effective_at, reason):
    """Read the agency's zone and plan the change in its database; refuse what cannot apply."""
    from cya.accounts.models import Organization

    ZoneChange = zone_change_hook("ZoneChange")
    later_revisions = zone_change_hook("later_revisions")
    plan_zone_change = zone_change_hook("plan_zone_change")

    with use_agency(str(agency.pk), agency.database_name):
        old_zone = Organization.objects.values_list("station_zone", flat=True).get(
            pk=str(agency.pk)
        )
        if new_zone == old_zone:
            raise ZoneChangeRefused("same_zone", f"the agency's zone is already {old_zone}")
        if agency.station_zone and agency.station_zone != old_zone:
            raise ZoneChangeRefused(
                "zone_mismatch",
                "the routing entry's zone differs from the agency's; inspect before changing it",
            )
        plan = plan_zone_change(
            str(agency.pk), ZoneChange("", old_zone, new_zone, effective_at, reason)
        )
        later = later_revisions(str(agency.pk), new_zone, effective_at)
        if later:
            raise ZoneChangeRefused("schedule_revision_later", _later_text(later))
        return old_zone, plan


def _check_request(agency, new_zone, effective_at, now):
    if agency.state not in RECORDABLE:
        raise ZoneChangeRefused("agency_state", f"the agency is {agency.state}")
    checked_zone(new_zone)
    if effective_at.utcoffset() is None:
        raise ZoneChangeRefused("invalid_instant", "the effective instant needs a UTC offset")
    if effective_at < now:
        raise ZoneChangeRefused("instant_past", "the effective instant is in the past")
    if pending_change(agency.pk) is not None:
        raise ZoneChangeRefused("pending_change", "the agency already has a pending zone change")


def preview(agency_id, *, new_zone, effective_at=None, reason="", now=None):
    """The dry run: the same checks as record_change, and what it would write. Writes nothing."""
    require_owner()
    now = now or timezone.now()
    effective_at = effective_at or now
    agency = _agency(agency_id)
    _check_request(agency, new_zone, effective_at, now)
    old_zone, plan = _read_agency(agency, new_zone, effective_at, reason)
    return Preview(
        str(agency.pk),
        old_zone,
        new_zone,
        effective_at,
        plan.revisions(),
        [retirement.describe() for retirement in plan.retirements],
        [line for part in plan.parts.values() for line in part.lines],
    )


def record_zone_change(
    agency_id, *, new_zone, effective_at=None, reason, operator=None, now=None, operation_id=None
):
    """Record the change, Pending (module docstring). effective_at None means now."""
    require_owner()
    now = now or timezone.now()
    effective_at = effective_at or now
    reason = checked_reason(reason)
    operator = (operator or who())[:ZONE_OPERATOR_MAX]
    agency = _agency(agency_id)
    _check_request(agency, new_zone, effective_at, now)
    old_zone, _plan = _read_agency(agency, new_zone, effective_at, reason)
    operation_id = operation_id or new_id()
    change_id = new_ordered_id()
    with transaction.atomic(using=ROUTING_ALIAS):
        locked = (
            Agency.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=str(agency.pk))
            .first()
        )
        if locked.state not in RECORDABLE:
            raise ZoneChangeRefused("agency_state", f"the agency is {locked.state}")
        if pending_change(agency.pk) is not None:
            raise ZoneChangeRefused(
                "pending_change", "the agency already has a pending zone change"
            )
        values = {
            "old_zone": old_zone,
            "new_zone": new_zone,
            "effective_at": _instant(effective_at),
            "reason": reason,
        }
        created = []

        def apply():
            created.append(
                AgencyZoneChange.objects.using(ROUTING_ALIAS).create(
                    id=change_id,
                    agency_id=str(agency.pk),
                    operation_id=operation_id,
                    old_zone=old_zone,
                    new_zone=new_zone,
                    effective_at=effective_at,
                    reason=reason,
                    operator=operator,
                    recorded_at=now,
                )
            )

        record_change(
            operation_id=operation_id,
            actor=RoutingActor.operator(f"change_agency_zone by {operator}"[:200]),
            action=RECORDED,
            target=(TARGET, change_id),
            agency=str(agency.pk),
            prior={"zone": old_zone},
            new=values,
            apply=apply,
        )
    return created[0]


def cancel_zone_change(agency_id, *, reason, operator=None, now=None):
    """Cancel the agency's Pending change; refused once its fence is held for it.

    The cancellation commits under the zone job's lock, which every sender of a notice holds
    (cya.routing.zone_notices), so it never commits while the change's notice is being sent: a
    sender that found the change not cancelled sends before it can be (Codex, PR #497). It waits
    up to CANCEL_LOCK_WAIT_SECONDS for a run to end; if one still holds the lock, it is refused
    (zone_job_busy) and nothing changes.
    """
    require_owner()
    now = now or timezone.now()
    reason = checked_reason(reason)
    operator = (operator or who())[:ZONE_OPERATOR_MAX]
    agency = _agency(agency_id)
    try:
        with job_lock(wait=CANCEL_LOCK_WAIT_SECONDS):
            return _cancel(agency, reason=reason, operator=operator, now=now)
    except ZoneJobBusy:
        raise ZoneChangeRefused(
            "zone_job_busy",
            "a zone-change run is in progress; nothing was cancelled (run --cancel again)",
        ) from None


def _cancel(agency, *, reason, operator, now):
    with transaction.atomic(using=ROUTING_ALIAS):
        Agency.objects.using(ROUTING_ALIAS).select_for_update().filter(pk=str(agency.pk)).first()
        change = pending_change(agency.pk)
        if change is None:
            raise ZoneChangeRefused("no_pending_change", "the agency has no pending zone change")
        if zone_fence_operation(agency.pk) == str(change.operation_id):
            raise ZoneChangeRefused(
                "fence_held",
                "the change is being applied (its fence is raised); it can no longer be cancelled",
            )
        # An operator's override may have lowered the fence after the agency's transaction
        # committed; cancelling then would leave the two databases in different zones. No run
        # can commit it meanwhile: that needs the fence, which waits for this row's lock.
        if _receipt_exists(agency, change.operation_id):
            raise ZoneChangeRefused(
                "agency_applied",
                "the agency's database already has the change; run apply_zone_changes to finish it",
            )
        operation_id = new_id()

        def apply():
            AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).create(
                change=change,
                outcome=AgencyZoneChangeEnd.CANCELLED,
                ended_at=now,
                operator=operator,
                operation_id=operation_id,
            )

        record_change(
            operation_id=operation_id,
            actor=RoutingActor.operator(f"change_agency_zone --cancel by {operator}"[:200]),
            action=CANCELLED,
            target=(TARGET, str(change.pk)),
            agency=str(agency.pk),
            prior={"operation_id": str(change.operation_id), "state": "PENDING"},
            new={
                "operation_id": str(change.operation_id),
                "state": "CANCELLED",
                "old_zone": change.old_zone,
                "new_zone": change.new_zone,
                "effective_at": _instant(change.effective_at),
                "reason": reason,
            },
            apply=apply,
        )
    return change


def _ended(change):
    return AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).filter(change_id=change.pk).exists()


def _fence_audit(change, action, label):
    """The audit hook for raising or lowering the change's fence: a routing event of its own,
    copied to the agency's audit log. Raising refuses a change that has ended meanwhile."""

    def audit(prior, new, apply):
        if action == FENCE_ON and _ended(change):
            raise ZoneChangeBlocked("change_ended", "the change ended before its fence was raised")
        record_change(
            operation_id=new_id(),
            actor=RoutingActor.operator(label[:200]),
            action=action,
            target=(TARGET, str(change.pk)),
            agency=str(change.agency_id),
            prior=prior,
            new={**new, "change_operation_id": str(change.operation_id)},
            apply=apply,
        )

    return audit


def _applied_audit(change, label, now):
    """The routing transaction that ends the change as Applied (module docstring, step 3)."""

    def audit(prior, new, apply):
        if _ended(change):
            raise ZoneChangeBlocked("change_ended", "the change has already ended")
        operation_id = new_id()

        def finish():
            apply()
            AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).create(
                change=change,
                outcome=AgencyZoneChangeEnd.APPLIED,
                ended_at=now or timezone.now(),
                operator=label[:ZONE_OPERATOR_MAX],
                operation_id=operation_id,
            )

        record_change(
            operation_id=operation_id,
            actor=RoutingActor.operator(label[:200]),
            action=APPLIED,
            target=(TARGET, str(change.pk)),
            agency=str(change.agency_id),
            prior={"zone": change.old_zone, "fence": prior},
            new={
                "zone": change.new_zone,
                "operation_id": str(change.operation_id),
                "effective_at": _instant(change.effective_at),
                "reason": change.reason,
                "fence": new,
            },
            apply=finish,
        )

    return audit


def _receipt_exists(agency, operation_id):
    """Whether the agency's transaction of the change has committed (read in its database)."""
    receipt_exists = zone_change_hook("receipt_exists")

    with use_agency(str(agency.pk), agency.database_name):
        return receipt_exists(str(agency.pk), str(operation_id))


def _check_applicable(agency, change):
    """Before the fence goes up: refuse a change the agency's transaction would refuse."""
    from cya.accounts.models import Organization

    later_revisions = zone_change_hook("later_revisions")
    receipt_exists = zone_change_hook("receipt_exists")

    agency_id = str(agency.pk)
    with use_agency(agency_id, agency.database_name):
        if receipt_exists(agency_id, str(change.operation_id)):
            return  # committed already; the run only finishes the routing side
        zone = Organization.objects.values_list("station_zone", flat=True).get(pk=agency_id)
        if zone != change.old_zone:
            raise ZoneChangeBlocked(
                "zone_not_current",
                "the agency is no longer in the change's old zone; cancel the change",
            )
        later = later_revisions(agency_id, change.new_zone, change.effective_at)
        if later:
            raise ZoneChangeBlocked(
                "schedule_revision_later", _later_text(later) + "; cancel the change"
            )


def _lower_own(change, label):
    """Lower the change's fence, if it is still held for the change (applies nothing)."""
    lower_zone_fence(
        str(change.agency_id),
        str(change.operation_id),
        audit=_fence_audit(change, FENCE_OFF, label),
    )


def _lower_unapplied(agency, change, label):
    """Under the agency's lock: lower the change's fence unless the agency's transaction has
    committed. If the receipt can't be read, the error propagates and the fence stays raised."""
    if not _receipt_exists(agency, change.operation_id):
        _lower_own(change, label)


def apply_change(change, *, label=JOB_LABEL, now=None):
    """Apply one Pending change, or resume one a stopped run left (module docstring).

    Returns "APPLIED", or "ENDED" for a change that has already ended. Raises ZoneChangeBlocked
    when it applied nothing and the change stays Pending; any other error after the agency's
    transaction committed leaves the fence raised.
    """
    require_owner()
    change = AgencyZoneChange.objects.using(ROUTING_ALIAS).get(pk=change.pk)
    if _ended(change):
        return "ENDED"
    agency = _agency(change.agency_id)
    agency_id, operation_id = str(agency.pk), str(change.operation_id)
    if agency.state not in APPLICABLE or drop_begun(agency_id):
        raise ZoneChangeBlocked("agency_state", f"the agency is {agency.state}; cancel the change")
    if zone_fence_operation(agency_id) != operation_id:
        _check_applicable(agency, change)
        try:
            raised = raise_zone_fence(
                agency_id, operation_id, audit=_fence_audit(change, FENCE_ON, label)
            )
        except FenceHeld as held:
            raise ZoneChangeBlocked(
                "fence_held", f"the agency's fence is held by {held.holder or 'another holder'}"
            ) from None
        if raised:
            # As before a migration: requests and live-update sockets that passed the fence
            # before it went up finish or recheck first (cya.routing.schema.drain_seconds).
            time.sleep(drain_seconds())
    agency_done = False
    try:
        with agency_lock(agency_id, AGENCY_LOCK_TIMEOUT):
            try:
                # Re-read under the lock: another holder may have taken the fence meanwhile.
                if zone_fence_operation(agency_id) != operation_id:
                    raise ZoneChangeBlocked(
                        "fence_changed", "the fence is no longer held for the change"
                    )
                if drop_begun(agency_id):
                    raise ZoneChangeBlocked("agency_state", "the agency's drop has begun")
                apply_zone_change = zone_change_hook("apply_zone_change")
                receipt_exists = zone_change_hook("receipt_exists")

                with use_agency(agency_id, agency.database_name):
                    if not receipt_exists(agency_id, operation_id):
                        apply_zone_change(agency_id, _spec(change))
                agency_done = True
                lower_zone_fence(
                    agency_id,
                    operation_id,
                    audit=_applied_audit(change, label, now),
                    also={"station_zone": change.new_zone},
                )
            except Exception:
                if not agency_done:
                    # Whichever run raised it, the change's fence is lowered unless the agency's
                    # transaction committed: an error may come after a commit whose reply was
                    # lost (OutcomeUnknown), so the receipt decides. If lowering or the read
                    # fails too, the fence stays raised and the run reports the first error;
                    # the next run resumes the change.
                    with suppress(Exception):
                        _lower_unapplied(agency, change, label)
                raise
    except AgencyBusy:
        # Lowered only under the agency's lock, as agency_maintenance --off lowers, so it never
        # drops under a migration that has started under it; if the lock is still taken, the
        # fence stays and the next run resumes the change.
        try:
            with agency_lock(agency_id, 0):
                _lower_unapplied(agency, change, label)
        except AgencyBusy:
            raise ZoneChangeBlocked(
                "agency_busy",
                "a job or migration still holds the agency's lock; the fence stays raised "
                "and the next run resumes the change",
            ) from None
        raise ZoneChangeBlocked(
            "agency_busy", "a job or migration still holds the agency's lock"
        ) from None
    return "APPLIED"


@contextmanager
def job_lock(wait=0):
    """One run at a time, whether the job's, an immediate apply's, a notice's or a
    cancellation's (a MariaDB named lock). wait is how many seconds to wait for it."""
    name = lock_name("zone-changes")
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, wait])
        (got,) = cursor.fetchone()
    if got != 1:
        raise ZoneJobBusy("another zone-change run is in progress")
    try:
        yield
    finally:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


@dataclass
class RunResult:
    applied: int = 0
    pending: int = 0  # Pending changes not yet due
    # Safe lines naming agencies and operations by id; any entry makes the run fail (an alert).
    alerts: list = field(default_factory=list)
    # Notices to Administrators not sent (cya.routing.zone_notices): an alert too, kept apart
    # because a notice never blocks a change.
    notice_alerts: list = field(default_factory=list)


def _work(now, result):
    """The changes this run must resume or apply, oldest first, and alerts for a ZONE fence that
    names no Pending change (which no run can lower; the operator must inspect it)."""
    changes = {}
    fenced = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(maintenance=True, maintenance_reason="ZONE")
        .order_by("pk")
        .values_list("pk", "maintenance_operation")
    )
    for agency_id, operation_id in fenced:
        change = (
            AgencyZoneChange.objects.using(ROUTING_ALIAS)
            .filter(agency_id=agency_id, operation_id=operation_id, end__isnull=True)
            .first()
        )
        if change is None:
            result.alerts.append(
                f"agency {agency_id}: its fence is held for zone change {operation_id}, which is "
                "not pending; inspect it, then lower the fence with agency_maintenance --off"
            )
        else:
            changes[change.pk] = change
    due = AgencyZoneChange.objects.using(ROUTING_ALIAS).filter(
        end__isnull=True, effective_at__lte=now
    )
    for change in due:
        changes.setdefault(change.pk, change)
    result.pending = (
        AgencyZoneChange.objects.using(ROUTING_ALIAS)
        .filter(end__isnull=True, effective_at__gt=now)
        .exclude(pk__in=list(changes))
        .count()
    )
    return sorted(changes.values(), key=lambda c: (c.effective_at, str(c.pk)))


def apply_one(change, result, label):
    """Apply one change for a run; record an alert instead of raising."""
    try:
        if apply_change(change, label=label) == "APPLIED":
            result.applied += 1
    except ZoneChangeBlocked as blocked:
        result.alerts.append(
            f"agency {change.agency_id}: zone change {change.operation_id} not applied "
            f"({blocked.code}: {blocked}); it stays pending"
        )
    except Exception as error:  # reported as an alert; the other changes still run
        held = False
        with suppress(Exception):  # the routing database may be failing too
            held = zone_fence_operation(str(change.agency_id)) == str(change.operation_id)
        result.alerts.append(
            f"agency {change.agency_id}: zone change {change.operation_id} failed "
            f"({type(error).__name__}); it stays pending"
            + ("; its fence stays raised until a run completes it" if held else "")
        )


def run(now=None, label=JOB_LABEL):
    """One run of the recurring job; raises ZoneJobBusy if another run holds the lock."""
    require_owner()
    now = now or timezone.now()
    result = RunResult()
    with job_lock():
        for change in _work(now, result):
            apply_one(change, result, label)
        # After applying, so a fence this run lowered no longer keeps the agency unreadable.
        from cya.routing.zone_notices import send_due

        result.notice_alerts.extend(send_due(now))
    return result
