"""What an asset's schedule owes, created ahead of time (SPEC §11.12 EQC-9, EQC-17, #838, #839).

The unit of work is one asset. As for a vehicle (cya.obligations.generation), the plan is made
without a lock, then made again under the lock on the asset and its checklist, and only the same
plan is written, in one audited worker command. A run with nothing to do writes nothing.

An obligation whose window has not opened follows the schedule and the checklist: it is replaced or
retired when they change. One whose window has opened is left alone here: whether it is still owed is
worked out from the history, each time (``asset_due``). It is replaced only when the new schedule has
the same due time. The other exception is a break in the agency's subscription to the module:
nothing that opened in the break and was due before its end is owed (EQC-17).
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.checks.models import CheckObligationLink
from cya.conditions.evaluator import latest_obligation_determination
from cya.conditions.models import ObligationDetermination
from cya.core.audit_commands import Actor, CommandDenied, run_command
from cya.core.audit_commands import Plan as CommandPlan
from cya.deficiencies import subjects
from cya.maintenance.check_gate import equipment_checks_open
from cya.obligations.asset_due import SAME_DATE, already_checked, is_done, item_states
from cya.obligations.generation import (
    MAX_ATTEMPTS,
    MAX_HORIZON_HOURS,
    MAX_LOOKBACK_HOURS,
    SERVICE_IDENTITY,
    TARGET_TYPE,
    PlanChanged,
    ReconcileConflict,
    RunSummary,
    UnitFailure,
    UnitResult,
    _check_hours,
    _describe,
    _evidence,
    _instant,
    horizon_hours,
    lookback_hours,
)
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.module_breaks import break_at, look_back, module_breaks, opening
from cya.routing.modules import EQUIPMENT_MAINTENANCE, module_is_subscribed
from cya.routing.registries import registered_hooks
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)

COMMAND_TYPE = "ASSET_OBLIGATIONS_RECONCILE"
REASONS = {
    "CHANGED": "Superseded before anyone checked it: the schedule or the checklist changed.",
    "NO_LONGER_OWED": "Retired before its window opened: the schedule no longer owes it.",
    "ALREADY_CHECKED": "Retired: under the schedule before, the item was checked for this date.",
    "MODULE_BREAK": "Retired: due while the agency did not have Equipment maintenance (EQC-17).",
}


@dataclass(frozen=True)
class Action:
    """One selection event: what becomes of one item's due time."""

    kind: str  # SELECT, REPLACE or RETIRE
    item_id: str
    due_at: datetime
    owed: object | None  # what applies from now on
    tail_id: str | None = None
    tail_sequence: int = 0
    old_obligation_id: str | None = None  # what stops applying
    reason: str | None = None

    def signature(self):
        owed = self.owed
        return [
            self.kind,
            self.item_id,
            _instant(self.due_at),
            [owed.version_id, owed.schedule_id, _instant(owed.early_at)] if owed else None,
            self.tail_id,
            self.reason,
        ]


@dataclass(frozen=True)
class AssetPlan:
    organization_id: str
    asset_id: str
    actions: tuple[Action, ...]

    @property
    def digest(self):
        return digest([self.asset_id, [action.signature() for action in self.actions]])

    def counts(self):
        def of(kind):
            return sum(action.kind == kind for action in self.actions)

        return {"selected": of("SELECT"), "replaced": of("REPLACE"), "retired": of("RETIRE")}


def _tails(organization_id, asset_id, start, breaks):
    """{(item, due time): its latest selection}, for due times from ``start`` on or in a break."""
    due = Q(due_at__gte=start)
    for ended, resumed in breaks:
        # Only the break itself, so that an old one does not make every later run read more.
        due |= Q(due_at__gte=ended, due_at__lt=resumed)
    rows = ObligationSelection.all_subjects.filter(
        due, organization_id=organization_id, asset_id=asset_id
    ).select_related("selected_obligation")
    return {(str(row.asset_item_id), row.due_at): row for row in rows.order_by("sequence")}


def build_asset_plan(organization_id, asset_id, now, *, horizon, lookback, breaks=()):
    """What to write so that the stored selections say what the asset owes; reads only."""
    start = look_back(now - timedelta(hours=lookback), breaks)
    end = now + timedelta(hours=horizon)
    wanted = {}
    for row in registered_hooks("ASSET_PROBLEMS")["owed"](
        organization_id,
        asset_id,
        now=now,
        start=start,
        end=end,
        opening=lambda opens_at, due_at: opening(opens_at, due_at, breaks),
    ):
        # A schedule that applies later takes over a due time which both have when it applies.
        wanted.setdefault((row.item_id, row.due_at), row)
    tails = _tails(organization_id, asset_id, start - SAME_DATE, breaks)
    applying = [tail.selected_obligation for tail in tails.values() if tail.selected_obligation]
    schedules = {str(row.check_schedule_id) for row in applying}
    done = {}
    if len(schedules | {row.schedule_id for row in wanted.values()}) > 1:
        done = already_checked(item_states(organization_id, asset_id, applying, now, breaks))
    already = {key for key, row in wanted.items() if is_done(done, key[0], row)}
    wanted = {key: row for key, row in wanted.items() if key not in already}
    checked = set(
        CheckObligationLink.objects.filter(
            organization_id=organization_id,
            obligation_id__in=[row.pk for row in applying],
        ).values_list("obligation_id", flat=True)
    )

    actions = []
    for key, row in wanted.items():
        tail = tails.get(key)
        if tail is None:
            actions.append(Action("SELECT", *key, row))
            continue
        old = tail.selected_obligation
        if old is None:
            actions.append(Action("REPLACE", *key, row, str(tail.pk), tail.sequence))
        elif old.early_at <= now and str(old.check_schedule_id) != row.schedule_id:
            # Open and not checked, and the new schedule has the same due time.
            actions.append(
                Action("REPLACE", *key, row, str(tail.pk), tail.sequence, str(old.pk), "CHANGED")
            )
        # One that opened in the break is owed from the return on, under what is in force then.
        elif (
            old.early_at > now or (break_at(old.early_at, breaks) and old.pk not in checked)
        ) and (
            str(old.asset_item_version_id),
            str(old.check_schedule_id),
        ) != (row.version_id, row.schedule_id):
            actions.append(
                Action("REPLACE", *key, row, str(tail.pk), tail.sequence, str(old.pk), "CHANGED")
            )
    ended = []
    for key, tail in tails.items():
        old = tail.selected_obligation
        if key in wanted or old is None:
            continue
        in_break = break_at(old.early_at, breaks)
        if now < old.early_at <= end:
            ended.append((key, tail, "ALREADY_CHECKED" if key in already else "NO_LONGER_OWED"))
        elif in_break and old.due_at < in_break[1]:
            ended.append((key, tail, "MODULE_BREAK"))
    actions += [
        Action(
            "RETIRE",
            *key,
            None,
            str(tail.pk),
            tail.sequence,
            str(tail.selected_obligation_id),
            reason,
        )
        for key, tail, reason in ended
        if tail.selected_obligation_id not in checked
    ]
    actions.sort(key=lambda action: (action.due_at, action.item_id))
    return AssetPlan(organization_id, asset_id, tuple(actions))


def _supersede(plan, action, evidence):
    determination_id = new_id()
    ObligationDetermination.objects.create(
        id=determination_id,
        organization_id=plan.organization_id,
        obligation_id=action.old_obligation_id,
        due_at=action.due_at,
        determination_type="SUPERSEDED",
        prior_determination=latest_obligation_determination(
            plan.organization_id, action.old_obligation_id, for_update=True
        ),
        explanation=REASONS[action.reason],
        evaluated_inputs={"reason": action.reason},
        **evidence,
    )
    return determination_id


def _stored(plan):
    """{what a row is unique by: its id} of the asset's rows for the wanted due times."""
    rows = Obligation.all_subjects.filter(
        organization_id=plan.organization_id,
        asset_id=plan.asset_id,
        due_at__in={action.due_at for action in plan.actions if action.owed},
    ).values_list("asset_item_id", "due_at", "asset_item_version_id", "check_schedule_id", "pk")
    return {
        (str(item), due_at, str(version), str(schedule)): str(pk)
        for item, due_at, version, schedule, pk in rows
    }


def _apply(receipt, actor, plan):
    evidence = _evidence(receipt, actor)
    # A due time may return to a schedule and version it had before: that row applies again.
    rows, new = _stored(plan), []
    chosen = {}
    for action in plan.actions:
        owed = action.owed
        if owed is None:
            continue
        key = (owed.item_id, owed.due_at, owed.version_id, owed.schedule_id)
        if key not in rows:
            rows[key] = new_id()
            new.append(
                Obligation(
                    id=rows[key],
                    organization_id=plan.organization_id,
                    asset_id=plan.asset_id,
                    asset_item_id=owed.item_id,
                    asset_item_version_id=owed.version_id,
                    check_schedule_id=owed.schedule_id,
                    due_at=owed.due_at,
                    early_at=owed.early_at,
                    grace_at=owed.grace_at,
                    next_opens_at=owed.next_opens_at,
                    routine=True,
                    basis_at=receipt.recorded_at,
                    **evidence,
                )
            )
        chosen[action] = rows[key]
    Obligation.all_subjects.bulk_create(new)
    ObligationSelection.all_subjects.bulk_create(
        [
            ObligationSelection(
                id=new_id(),
                organization_id=plan.organization_id,
                asset_id=plan.asset_id,
                asset_item_id=action.item_id,
                due_at=action.due_at,
                sequence=action.tail_sequence + 1,
                selection_type=action.kind,
                selected_obligation_id=chosen.get(action),
                previous_selection_id=action.tail_id,
                supersession_determination_id=(
                    _supersede(plan, action, evidence) if action.old_obligation_id else None
                ),
                **evidence,
            )
            for action in plan.actions
        ]
    )


def _run(plan, options):
    job_key = json.dumps(["asset-obligations", plan.asset_id, plan.digest], separators=(",", ":"))
    organization_id, asset_id = plan.organization_id, plan.asset_id

    def authorize(organization):
        if not organization.active:
            raise CommandDenied()
        if subjects.lock_asset(organization_id, asset_id) is None:
            raise CommandDenied()
        return Actor(service_identity=SERVICE_IDENTITY, job_key=job_key)

    def prepare(_actor):
        fresh = build_asset_plan(organization_id, asset_id, timezone.now(), **options)
        if fresh.digest != plan.digest:
            raise PlanChanged("the asset changed between preview and lock")
        values = {"asset_id": asset_id, **fresh.counts()}
        return CommandPlan(
            response_body={"code": "RECONCILED", "plan_digest": plan.digest, **values},
            apply=lambda receipt, current: _apply(receipt, current, fresh),
            target_type=TARGET_TYPE,
            target_id=organization_id,
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=organization_id,
        operation_id=str(
            worker_operation_id(organization_id, SERVICE_IDENTITY, COMMAND_TYPE, job_key)
        ),
        command_type=COMMAND_TYPE,
        request_digest=plan.digest,
        correlation_id=new_id(),
        request_attempt_id=new_id(),
        authorize=authorize,
        prepare=subjects.owned(prepare, asset_id),
    )


def reconcile_asset(organization_id, asset_id, *, horizon=None, lookback=None, dry_run=False):
    """Bring what one asset owes up to date; when it is, nothing is written."""
    organization_id, asset_id = str(organization_id), str(asset_id)
    options = {
        "horizon": horizon_hours() if horizon is None else horizon,
        "lookback": lookback_hours() if lookback is None else lookback,
        "breaks": module_breaks(),
    }
    _check_hours(options["horizon"], MAX_HORIZON_HOURS, "horizon")
    _check_hours(options["lookback"], MAX_LOOKBACK_HOURS, "lookback")
    for _attempt in range(MAX_ATTEMPTS):
        now = timezone.now()
        plan = build_asset_plan(organization_id, asset_id, now, **options)
        if not plan.actions:
            return UnitResult(asset_id, now, "UNCHANGED", {})
        if dry_run:
            return UnitResult(asset_id, now, "WOULD_APPLY", plan.counts())
        try:
            result = _run(plan, options)
        except PlanChanged:
            continue
        return UnitResult(
            asset_id, now, "REPLAYED" if result.replayed else "APPLIED", plan.counts()
        )
    raise ReconcileConflict(f"asset {asset_id} kept changing")


def keep_up_to_date(organization_id, asset_id, *, horizon=None):
    """reconcile_asset for a command that is about this asset; a failure never stops that command.

    What a failure leaves out, the next run of the job creates.
    """
    if not (equipment_checks_open() and module_is_subscribed(EQUIPMENT_MAINTENANCE)):
        return
    try:
        reconcile_asset(organization_id, asset_id, horizon=horizon)
    except Exception:
        logger.exception("the obligations of an asset were not brought up to date")


def run_asset_generation(organization_id, *, horizon=None, lookback=None, dry_run=False):
    """Bring every asset with a schedule up to date; one that fails does not stop the others."""
    summary = RunSummary()
    for asset_id in sorted(registered_hooks("ASSET_PROBLEMS")["scheduled"](organization_id)):
        try:
            summary.results.append(
                reconcile_asset(
                    organization_id, asset_id, horizon=horizon, lookback=lookback, dry_run=dry_run
                )
            )
        except Exception as error:
            summary.failures.append(UnitFailure(asset_id, timezone.now(), _describe(error)))
    return summary
