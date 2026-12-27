"""Readings entered in Vehicle maintenance (SPEC 19.0.0 MTR-1 to MTR-3, issue #808).

These join the vehicle's one history. Core's maintenance commands reach them only through the
VEHICLE_RECORDS hooks, and call them from their own ``prepare`` with the vehicle's row held, so a
reading and the work it belongs to are written in one transaction or not at all. Each function
decides everything first and returns what to write; nothing is written before ``apply``.

No obligation link is ever written here: a maintenance reading is not an inspection (MTR-2).
"""

from dataclasses import dataclass, field
from typing import NamedTuple

from cya.accounts.fields import new_id
from cya.maintenance.vehicles import ReadingRefused
from cya.odometer.models import EngineHoursEntry, OdometerEntry, ReadingEvent
from cya.odometer.readings import (
    against_next,
    anomaly,
    effective_tips,
    is_maintenance,
    neighbours,
    next_reading,
    previous_reading,
    threshold_for,
)

MODELS = {"odometer": OdometerEntry, "hours": EngineHoursEntry}


@dataclass
class ReadingPlan:
    """What a maintenance command will write: {kind: new entry id}, and the writer."""

    entries: dict = field(default_factory=dict)
    confirmed: tuple = ()
    writes: list = field(default_factory=list)

    def apply(self, receipt, actor):
        evidence = {
            "organization_id": receipt.organization_id,
            "command": receipt,
            "recorded_at": receipt.recorded_at,
            "actor_user": actor.user,
            "actor_roles_at_time": list(actor.roles),
        }
        for write in self.writes:
            write(evidence, receipt)


def _publish(organization_id, vehicle_id, event_id, kind):
    from cya.live_updates.publish import publish_vehicle_update

    publish_vehicle_update(
        organization_id=organization_id, vehicle_id=vehicle_id, event_id=event_id, kind=kind
    )


def _tip(model, root):
    tips = list(
        model.objects.filter(root_entry_id=root.pk, replacement_entry__isnull=True).order_by("pk")
    )
    if len(tips) != 1:
        raise ReadingRefused("READING_CHANGED")
    return tips[0]


def _effective_root(organization_id, vehicle_id, kind, root_id):
    """A maintenance reading still in effect, or a refusal (MTR-3)."""
    model = MODELS[kind]
    root = model.objects.filter(
        organization_id=organization_id, pk=root_id, vehicle_id=vehicle_id, root_entry_id=root_id
    ).first()
    if root is None:
        raise ReadingRefused("READING_NOT_FOUND", kind)
    if not is_maintenance(root):
        raise ReadingRefused("READING_NOT_FROM_MAINTENANCE", kind)
    event = {"root_odometer" if kind == "odometer" else "root_hours": root}
    if (
        ReadingEvent.objects.filter(**event, event_type="INVALIDATION").exists()
        or model.objects.filter(replaces_entry=root).exists()
    ):
        raise ReadingRefused("READING_NOT_EFFECTIVE", kind)
    return root


def _own_root(organization_id, actor_user_id, vehicle_id, kind, root_id):
    root = _effective_root(organization_id, vehicle_id, kind, root_id)
    if str(root.actor_user_id) != str(actor_user_id):
        raise ReadingRefused("READING_NOT_YOURS", kind)
    return root


def _judge(organization_id, kind, value, unit, prior, following, confirm, *, correcting=False):
    """Whether the value is anomalous against either neighbor; refused unless confirmed (ODO-3)."""
    for neighbour in (prior, following):
        if neighbour is not None and neighbour.unit != unit:
            raise ReadingRefused("UNIT_MISMATCH", kind, detail=neighbour.unit)
    limit = threshold_for(organization_id, unit) if kind == "odometer" else None
    # A correction is compared with the next reading for "higher" only, as in ODO-3.
    found = (
        anomaly(value, prior, limit),
        against_next(value, following, None if correcting else limit),
    )
    found = tuple(reason for reason in found if reason)
    if found and kind not in confirm:
        raise ReadingRefused("ANOMALY_CONFIRMATION_REQUIRED", kind, detail=found)
    return bool(found)


def _event_row(kind, evidence, event_type, root, selected, replacement, reason):
    ReadingEvent.objects.create(
        id=new_id(),
        **evidence,
        event_type=event_type,
        explanation=reason,
        **{
            f"root_{kind}_id": root.pk,
            f"selected_{kind}_id": selected.pk,
            f"replacement_{kind}_id": replacement,
        },
    )


def plan_readings(
    organization_id,
    actor_user_id,
    vehicle_id,
    readings,
    *,
    taken_at,
    now,
    confirm=(),
    replacing=None,
    reason=None,
):
    """Add readings taken at ``taken_at``: {"odometer": (value, unit), "hours": (value, "h")}.

    ``now`` is the command's entry time, read under the vehicle's lock. ``confirm`` names the kinds
    whose anomaly the author confirmed. ``replacing`` is {kind: root id} for a replacement, with its
    reason: that chain is left out of the comparison and ends when the new reading is written.
    """
    if taken_at > now:
        raise ReadingRefused("TAKEN_IN_FUTURE", "taken_at")
    replacing = replacing or {}
    if replacing and not reason:
        raise ReadingRefused("REASON_REQUIRED", "reason")
    if not set(replacing) <= set(readings):
        raise ReadingRefused("INVALID_READING")
    plan, confirmed = ReadingPlan(), []
    for kind, (value, unit) in readings.items():
        model, entry_id = MODELS[kind], new_id()
        old = selected = None
        if kind in replacing:
            old = _own_root(organization_id, actor_user_id, vehicle_id, kind, replacing[kind])
            if old.unit != unit:
                raise ReadingRefused("UNIT_MISMATCH", kind, detail=old.unit)
            selected = _tip(model, old)
        prior, following = neighbours(
            model, organization_id, vehicle_id, taken_at, now, entry_id, replacing=old
        )
        anomalous = _judge(organization_id, kind, value, unit, prior, following, confirm)
        if anomalous:
            confirmed.append(kind)
        plan.entries[kind] = entry_id

        def write(
            evidence,
            receipt,
            *,
            kind=kind,
            model=model,
            entry_id=entry_id,
            value=value,
            unit=unit,
            prior=prior,
            anomalous=anomalous,
            old=old,
            selected=selected,
        ):
            model.objects.create(
                id=entry_id,
                root_entry_id=entry_id,
                operation_id=receipt.operation_id,
                vehicle_id=vehicle_id,
                value=value,
                unit=unit,
                prior_entry=prior,
                performed_at=taken_at,
                replaces_entry=old,
                anomaly_confirmed=anomalous,
                **evidence,
            )
            if old is not None:
                _event_row(kind, evidence, "REPLACEMENT", old, selected, entry_id, reason)
            _publish(organization_id, vehicle_id, entry_id, "odometer.recorded")

        plan.writes.append(write)
    plan.confirmed = tuple(confirmed)
    return plan


def plan_correction(
    organization_id,
    actor_user_id,
    vehicle_id,
    kind,
    root_id,
    *,
    expected_tip_id,
    value,
    confirm=(),
    reason=None,
):
    """Correct the value of one's own maintenance reading; it keeps its time and place (MTR-3)."""
    model = MODELS[kind]
    root = _own_root(organization_id, actor_user_id, vehicle_id, kind, root_id)
    tip = _tip(model, root)
    if str(tip.pk) != str(expected_tip_id):
        raise ReadingRefused("READING_CHANGED", kind)
    prior = previous_reading(model, organization_id, vehicle_id, before_root=root)
    following = next_reading(model, organization_id, vehicle_id, after_root=root)
    anomalous = _judge(
        organization_id, kind, value, root.unit, prior, following, confirm, correcting=True
    )
    entry_id = new_id()

    def write(evidence, receipt):
        model.objects.create(
            id=entry_id,
            root_entry=root,
            predecessor_entry=tip,
            operation_id=receipt.operation_id,
            vehicle_id=vehicle_id,
            value=value,
            unit=root.unit,
            prior_entry=prior,
            performed_at=root.performed_at,
            anomaly_confirmed=anomalous,
            **evidence,
        )
        _event_row(kind, evidence, "CORRECTION", root, tip, entry_id, reason)
        _publish(organization_id, vehicle_id, entry_id, "odometer.corrected")

    return ReadingPlan({kind: entry_id}, (kind,) if anomalous else (), [write])


def plan_invalidation(organization_id, actor_user_id, vehicle_id, kind, root_id, *, reason):
    """End another user's maintenance reading; no earlier value comes back (ODO-5)."""
    root = _effective_root(organization_id, vehicle_id, kind, root_id)
    if str(root.actor_user_id) == str(actor_user_id):
        raise ReadingRefused("READING_IS_YOURS", kind)
    tip = _tip(MODELS[kind], root)

    def write(evidence, receipt):
        _event_row(kind, evidence, "INVALIDATION", root, tip, None, reason)
        _publish(organization_id, vehicle_id, str(root.pk), "odometer.invalidated")

    return ReadingPlan({kind: str(root.pk)}, (), [write])


class CurrentReading(NamedTuple):
    """What a reading says now, after corrections and replacements."""

    root_id: str
    tip_id: str
    value: object
    unit: str
    taken_at: object
    recorded_at: object
    author_id: str


def current_readings(organization_id, root_ids):
    """{kind: {root id: CurrentReading}} for {kind: root ids}; an invalidated one is absent.

    A replaced reading answers with the one that took its place. The number of queries depends on
    how often one reading was replaced, not on how many are asked for.
    """
    found = {}
    for kind, ids in root_ids.items():
        model = MODELS[kind]
        now = {str(pk): str(pk) for pk in ids}
        while now:
            newer = {
                str(old): str(new)
                for old, new in model.objects.filter(
                    organization_id=organization_id, replaces_entry_id__in=set(now.values())
                ).values_list("replaces_entry_id", "pk")
            }
            if not newer:
                break
            now = {asked: newer.get(root, root) for asked, root in now.items()}
        tips = {
            str(tip.root_entry_id): tip
            for tip in effective_tips(
                model, organization_id, root_entry_id__in=set(now.values())
            ).select_related("root_entry")
        }
        found[kind] = {
            asked: CurrentReading(
                root,
                str(tips[root].pk),
                tips[root].value,
                "engine_hours" if kind == "hours" else tips[root].unit,
                tips[root].seq_at,
                tips[root].root_entry.recorded_at,
                str(tips[root].actor_user_id),
            )
            for asked, root in now.items()
            if root in tips
        }
    return found
