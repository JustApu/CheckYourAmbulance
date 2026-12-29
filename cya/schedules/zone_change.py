"""The agency's transaction of a time-zone change (SPEC 15.1.0 TIME-5 "Applying it"; issue #481).

One audited command, SCHEDULE_ZONE_CHANGE, in the agency's database and in one transaction:

1. the organization's zone is set (first, because the schedule_rule insert trigger requires each
   revision's zone to equal it);
2. each slot's current schedule rule gets a new revision, effective at the change's instant, in
   the new zone and at the same local wall time, recurrence, interval, anchor and windows;
3. the schedules that other modules keep for themselves, such as an asset's check schedule, get
   their new revision the same way (the ZONE_SCHEDULES registry; issue #839);
4. the obligations due after that instant that no one has acted on are retired, as generation
   retires one (a SUPERSEDED determination naming the zone change, then a RETIRE selection), and
   the next generation run creates them again under the new revisions (TIME-1);
5. its audit event names the operation, the old and new zones, the instant, the reason and the
   revisions.

Only the schema-owner path of cya.routing.zone_changes runs it, as the worker
operator.zone_change with the change's operation id as its job key, so its receipt's operation
id is derived from the change: a run that stops after this commits finds the receipt and does not
apply it again. The database guards accept this command type only for these rows (cya_schedules
0004, cya_obligations 0021).

**Acted on.** An obligation someone has acted on keeps its due instant: one with any check linked
to it (check_obligation_link), any seal inspection or seal substitution linked to it, or any
determination recorded for it (a waiver, a reinstatement, a supervisor's completion or its
invalidation). Everything recorded against it then stays as it was recorded (TIME-5 "Records stay
as they were"). An obligation whose due instant is also an occurrence of its slot's new revision
is not retired either, so nothing changes where the old and new zones agree.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.checks.models import CheckObligationLink
from cya.conditions.models import ObligationDetermination
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.core.models import CommandReceipt
from cya.obligations.models import ObligationSelection
from cya.routing.modules import CORE
from cya.routing.registries import registered_hooks
from cya.schedules.commands import _append
from cya.schedules.engine import Rule, due_instants
from cya.schedules.models import ScheduleRule
from cya.seals.models import SealInspectionObligation, SealSubstitutionObligation
from tools.command_identity import worker_operation_id

SERVICE_IDENTITY = "operator.zone_change"
COMMAND_TYPE = "SCHEDULE_ZONE_CHANGE"
RETIRE_REASON = "ZONE_CHANGED"
TRIGGER = "ZONE_CHANGE"
_CHUNK = 500


@dataclass(frozen=True)
class ZoneChange:
    """What the agency's transaction needs from the routing record of the change."""

    operation_id: str
    old_zone: str
    new_zone: str
    effective_at: datetime
    reason: str


@dataclass(frozen=True)
class Retirement:
    """One obligation the change would retire: the latest selection of its anchor."""

    selection: ObligationSelection

    @property
    def obligation_id(self):
        return str(self.selection.selected_obligation_id)

    def describe(self):
        return {
            "obligation_id": self.obligation_id,
            "vehicle_id": str(self.selection.vehicle_id),
            "item_id": str(self.selection.item_id),
            "due_at": _instant(self.selection.due_at),
        }


@dataclass(frozen=True)
class ZonePlan:
    """The revisions and retirements the change makes, read now (also the dry run)."""

    current: tuple  # each slot's current ScheduleRule row, by slot
    rules: dict  # slot -> the new revision's Rule
    retirements: tuple
    parts: dict  # name -> what another module's own schedules get (see _parts)

    def revisions(self):
        return [
            {
                "slot": row.slot,
                "revision": row.revision + 1,
                "zone": self.rules[row.slot].zone,
                "wall_time": row.wall_time.isoformat(),
                "recurrence": row.recurrence,
                "interval_days": row.interval_days,
                "anchor_date": row.anchor_date.isoformat() if row.anchor_date else None,
                "early_seconds": row.early_seconds,
                "grace_seconds": row.grace_seconds,
                "effective_at": _instant(self.rules[row.slot].effective_at),
            }
            for row in self.current
        ]


def _instant(value):
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def job_key(operation_id):
    """The receipt's job key: the change's operation id (issue #481), as a JSON array."""
    return json.dumps([str(operation_id)], ensure_ascii=True, separators=(",", ":"))


def receipt_operation_id(organization_id, operation_id):
    return str(
        worker_operation_id(
            str(organization_id), SERVICE_IDENTITY, COMMAND_TYPE, job_key(operation_id)
        )
    )


def receipt_exists(organization_id, operation_id):
    """Whether the agency's transaction of this change already committed."""
    return CommandReceipt.objects.filter(
        organization_id=str(organization_id),
        operation_id=receipt_operation_id(organization_id, operation_id),
    ).exists()


def current_revisions(organization_id):
    """Each slot's latest schedule revision, ordered by slot."""
    latest = {}
    rows = ScheduleRule.objects.filter(organization_id=str(organization_id)).order_by(
        "slot", "-revision"
    )
    for row in rows:
        latest.setdefault(row.slot, row)
    return tuple(latest[slot] for slot in sorted(latest))


def _parts(organization_id, new_zone, effective_at):
    """What the change does to the schedules that other modules keep, by registered name.

    Each part has ``later``, the schedules whose last revision takes effect at or after the
    instant, ``lines`` for the dry run, ``revisions`` for the audit event, and ``write(receipt)``.
    They change whether or not the agency has the module now, so its schedules are right when it
    has it again.
    """
    return {
        name: read(str(organization_id), new_zone, effective_at)
        for name, read in sorted(registered_hooks("ZONE_SCHEDULES").items())
    }


def _later(current, parts, effective_at):
    """A revision takes effect after every earlier one (cya_schedule_rule_bi), so the change cannot
    apply while one of these has a revision at or after the instant."""
    slots = [f"slot {row.slot}" for row in current if row.effective_at >= effective_at]
    return [*slots, *(name for part in parts.values() for name in part.later)]


def later_revisions(organization_id, new_zone, effective_at):
    """The schedules that keep the change from applying, named for the operator."""
    return _later(
        current_revisions(organization_id),
        _parts(organization_id, new_zone, effective_at),
        effective_at,
    )


def _new_rule(row, zone, effective_at):
    return Rule(
        zone=zone,
        wall_time=row.wall_time,
        effective_at=effective_at,
        recurrence=row.recurrence,
        early_seconds=row.early_seconds,
        grace_seconds=row.grace_seconds,
        interval_days=row.interval_days,
        anchor_date=row.anchor_date,
    )


def _acted_on(organization_id, obligation_ids):
    """The obligations among these that anyone has acted on (module docstring)."""
    acted = set()
    ids = sorted(obligation_ids)
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        for model in (
            ObligationDetermination,
            CheckObligationLink,
            SealInspectionObligation,
            SealSubstitutionObligation,
        ):
            acted.update(
                str(pk)
                for pk in model.objects.filter(
                    organization_id=str(organization_id), obligation_id__in=chunk
                ).values_list("obligation_id", flat=True)
            )
    return acted


def _retirements(organization_id, effective_at, rules):
    """Selected routine obligations due after the instant, not acted on, whose due instant is not
    an occurrence of their slot's new revision."""
    tails = {}
    rows = (
        ObligationSelection.objects.filter(
            organization_id=str(organization_id), due_at__gt=effective_at
        )
        .select_related("selected_obligation__requirement_version__schedule_rule")
        .order_by("vehicle_id", "item_id", "kit_key", "due_at", "-sequence")
    )
    for row in rows:
        tails.setdefault((row.vehicle_id, row.item_id, row.kit_key, row.due_at), row)
    candidates = []
    for tail in tails.values():
        obligation = tail.selected_obligation
        if obligation is None or not obligation.routine:
            continue
        schedule = obligation.requirement_version.schedule_rule
        rule = rules.get(schedule.slot) if schedule is not None else None
        if rule is not None and list(due_instants(rule, tail.due_at, tail.due_at)):
            continue  # the old and new zones agree at this instant
        candidates.append(tail)
    acted = _acted_on(organization_id, {str(t.selected_obligation_id) for t in candidates})
    return tuple(
        Retirement(tail)
        for tail in sorted(
            candidates, key=lambda t: (t.due_at, str(t.vehicle_id), str(t.item_id), t.kit_key)
        )
        if str(tail.selected_obligation_id) not in acted
    )


def plan_zone_change(organization_id, change):
    """Read what the change would do now: the new revision of each slot and the obligations it
    would retire. Writes nothing; the dry run prints it."""
    current = current_revisions(organization_id)
    rules = {row.slot: _new_rule(row, change.new_zone, change.effective_at) for row in current}
    return ZonePlan(
        current,
        rules,
        _retirements(organization_id, change.effective_at, rules),
        _parts(organization_id, change.new_zone, change.effective_at),
    )


def _explanation(change):
    return (
        f"Retired because the agency's time zone changed from {change.old_zone} to "
        f"{change.new_zone}, effective {_instant(change.effective_at)} (SPEC TIME-5). "
        "Generation creates the inspection again under the schedule's new revision."
    )


def _retire(plan, change, receipt, actor):
    evidence = {
        "command": receipt,
        "recorded_at": receipt.recorded_at,
        "actor_user": None,
        "actor_roles_at_time": [],
        "service_identity": actor.service_identity,
        "job_key": actor.job_key,
    }
    determinations = {}
    rows = []
    for retirement in plan.retirements:
        tail = retirement.selection
        determinations[tail.pk] = new_id()
        rows.append(
            ObligationDetermination(
                id=determinations[tail.pk],
                organization_id=str(tail.organization_id),
                obligation_id=retirement.obligation_id,
                vehicle_id=str(tail.vehicle_id),
                due_at=tail.due_at,
                determination_type="SUPERSEDED",
                prior_determination=None,
                explanation=_explanation(change),
                evaluated_inputs={
                    "reason": RETIRE_REASON,
                    "trigger": TRIGGER,
                    "operation_id": change.operation_id,
                    "old_zone": change.old_zone,
                    "new_zone": change.new_zone,
                    "effective_at": _instant(change.effective_at),
                    "superseded_requirement_version_id": str(
                        tail.selected_obligation.requirement_version_id
                    ),
                    "replacement_requirement_version_id": None,
                },
                **evidence,
            )
        )
    ObligationDetermination.objects.bulk_create(rows)
    ObligationSelection.objects.bulk_create(
        ObligationSelection(
            id=new_id(),
            organization_id=str(retirement.selection.organization_id),
            vehicle_id=retirement.selection.vehicle_id,
            item_id=retirement.selection.item_id,
            kit_instance_id=retirement.selection.kit_instance_id,
            kit_key=retirement.selection.kit_key,
            due_at=retirement.selection.due_at,
            sequence=retirement.selection.sequence + 1,
            selection_type="RETIRE",
            selected_obligation=None,
            previous_selection_id=retirement.selection.pk,
            supersession_determination_id=determinations[retirement.selection.pk],
            **evidence,
        )
        for retirement in plan.retirements
    )


def apply_zone_change(organization_id, change):
    """Run the agency's transaction (module docstring) in the selected agency's database.

    The caller has selected the agency (use_agency) and holds its fence and lock. Returns the
    command's Result; a receipt already committed under the change's operation id is replayed,
    never applied again. Raises CommandRefused if the organization is not in the old zone or a
    schedule has a revision effective at or after the instant.
    """
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise PermissionError("a zone change requires schema_owner mode")
    organization_id = str(organization_id)
    key = job_key(change.operation_id)
    attempt = new_id()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE_IDENTITY, job_key=key)

    def prepare(actor):
        org = Organization.objects.get(pk=organization_id)
        if org.station_zone != change.old_zone:
            raise CommandRefused("ZONE_NOT_CURRENT", "the agency is not in the change's old zone")
        plan = plan_zone_change(organization_id, change)
        if _later(plan.current, plan.parts, change.effective_at):
            raise CommandRefused(
                "SCHEDULE_REVISION_LATER",
                "a schedule has a revision effective at or after the change's instant",
            )
        revisions = plan.revisions()

        def apply(receipt, current):
            Organization.objects.filter(pk=organization_id).update(station_zone=change.new_zone)
            for row in plan.current:
                _append(
                    organization_id,
                    row.slot,
                    row.revision + 1,
                    plan.rules[row.slot],
                    receipt,
                    current,
                )
            for part in plan.parts.values():
                part.write(receipt)
            _retire(plan, change, receipt, current)

        return Plan(
            response_body={
                "code": "ZONE_CHANGED",
                "revisions": len(revisions),
                "retired": len(plan.retirements),
                **{name: len(part.lines) for name, part in plan.parts.items()},
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot={
                "schema_version": 1,
                "values": {
                    "zone": change.old_zone,
                    "revisions": [{"slot": r.slot, "revision": r.revision} for r in plan.current],
                },
            },
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "operation_id": change.operation_id,
                    "old_zone": change.old_zone,
                    "new_zone": change.new_zone,
                    "effective_at": _instant(change.effective_at),
                    "reason": change.reason,
                    "revisions": revisions,
                    "retired": len(plan.retirements),
                    **{name: part.revisions for name, part in plan.parts.items()},
                },
            },
        )

    # The zone is the agency's own (TIME-5), so an agency without Vehicle checks changes it too.
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=receipt_operation_id(organization_id, change.operation_id),
        command_type=COMMAND_TYPE,
        request_digest=digest(
            {
                "operation_id": change.operation_id,
                "old_zone": change.old_zone,
                "new_zone": change.new_zone,
                "effective_at": _instant(change.effective_at),
                "reason": change.reason,
            }
        ),
        correlation_id=attempt,
        request_attempt_id=attempt,
        authorize=authorize,
        prepare=prepare,
    )
