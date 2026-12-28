"""One vehicle's readings of one meter, as people read them (SPEC 19.0.0 ODO-7, MTR-3, #808).

Every reading appears once, at its place in the sequence, whatever became of it: a correction, an
invalidation or a replacement is told on the reading it happened to.
"""

from dataclasses import dataclass

from django.db.models import Q
from django.db.models.functions import Coalesce

from cya.odometer.maintenance import MODELS
from cya.odometer.models import ReadingEvent
from cya.odometer.readings import is_maintenance

LIVE, PAPER, MAINTENANCE = "LIVE", "PAPER", "MAINTENANCE"
EFFECTIVE, INVALIDATED, REPLACED = "EFFECTIVE", "INVALIDATED", "REPLACED"


@dataclass(frozen=True)
class ReadingValue:
    """One value a reading had: as entered, or as corrected."""

    entry_id: str
    value: object
    recorded_at: object
    actor: object
    reason: str | None
    confirmed: bool


@dataclass(frozen=True)
class ReadingRow:
    root_id: str
    unit: str
    taken_at: object
    source: str
    status: str
    # Newest last. The last one is in effect while the status is EFFECTIVE.
    values: tuple[ReadingValue, ...]
    # Why it was invalidated or replaced, by whom and when.
    ended_at: object = None
    ended_by: object = None
    ended_reason: str | None = None
    replaced_by: str | None = None
    replaces: str | None = None

    @property
    def current(self):
        return self.values[-1]

    @property
    def entered_at(self):
        return self.values[0].recorded_at


def _source(root):
    if is_maintenance(root):
        return MAINTENANCE
    return PAPER if root.paper_entry_batch_id else LIVE


def readings_history(
    organization_id, vehicle_id, *, kind, root_id=None, as_of=None, offset=0, limit=None
):
    """(rows newest first, how many there are). ``as_of`` leaves out what was recorded later.

    The number of queries does not depend on how many readings there are.
    """
    model = MODELS[kind]
    known = Q() if as_of is None else Q(recorded_at__lte=as_of)
    entries = model.objects.filter(known, organization_id=organization_id, vehicle_id=vehicle_id)
    roots = entries.filter(predecessor_entry__isnull=True).annotate(
        seq_at=Coalesce("performed_at", "recorded_at")
    )
    if root_id is not None:
        roots = roots.filter(pk=root_id)
    total = roots.count()
    ordered = roots.order_by("-seq_at", "-recorded_at", "-pk")
    page = list(ordered[offset : None if limit is None else offset + limit])
    ids = [root.pk for root in page]
    chains, events, successors = {}, {}, {}
    for entry in entries.filter(root_entry_id__in=ids).select_related("actor_user"):
        chains.setdefault(entry.root_entry_id, {})[entry.predecessor_entry_id] = entry
    for entry in entries.filter(replaces_entry_id__in=ids):
        successors[entry.replaces_entry_id] = str(entry.pk)
    column = "root_hours_id" if kind == "hours" else "root_odometer_id"
    replacement = "replacement_hours_id" if kind == "hours" else "replacement_odometer_id"
    reasons = {}
    for event in ReadingEvent.objects.filter(
        known, organization_id=organization_id, **{f"{column}__in": ids}
    ).select_related("actor_user"):
        if event.event_type == "CORRECTION":
            reasons[getattr(event, replacement)] = event.explanation
        else:
            events[getattr(event, column)] = event
    rows = []
    for root in page:
        values, entry = [], chains[root.pk][None]
        while entry is not None:
            values.append(
                ReadingValue(
                    str(entry.pk),
                    entry.value,
                    entry.recorded_at,
                    entry.actor_user,
                    reasons.get(entry.pk, entry.confirmation_explanation),
                    entry.anomaly_confirmed,
                )
            )
            entry = chains[root.pk].get(entry.pk)
        ended, status = events.get(root.pk), EFFECTIVE
        if ended is not None:
            status = INVALIDATED if ended.event_type == "INVALIDATION" else REPLACED
        rows.append(
            ReadingRow(
                root_id=str(root.pk),
                unit="engine_hours" if kind == "hours" else root.unit,
                taken_at=root.seq_at,
                source=_source(root),
                status=status,
                values=tuple(values),
                ended_at=ended and ended.recorded_at,
                ended_by=ended and ended.actor_user,
                ended_reason=ended and ended.explanation,
                replaced_by=successors.get(root.pk),
                replaces=root.replaces_entry_id and str(root.replaces_entry_id),
            )
        )
    return rows, total


def changed_vehicles_after(organization_id, vehicle_ids, instant, *, kind=None):
    """Vehicle ids with a reading entry or reading decision recorded after ``instant``.

    The existence checks are bounded by the supplied vehicle ids and use indexed database
    predicates. Callers that need a conservative resume baseline can avoid scanning each
    vehicle's complete append-only reading history.
    """
    vehicle_ids = {str(vehicle_id) for vehicle_id in vehicle_ids}
    if not vehicle_ids:
        return set()
    found = set()
    if kind is not None and kind not in MODELS:
        raise ValueError("kind must be odometer or hours")
    selected = MODELS.items() if kind is None else ((kind, MODELS[kind]),)
    for _kind, model in selected:
        found.update(
            str(vehicle_id)
            for vehicle_id in model.objects.filter(
                organization_id=organization_id,
                vehicle_id__in=vehicle_ids,
                recorded_at__gt=instant,
            )
            .values_list("vehicle_id", flat=True)
            .distinct()
        )
    events = ReadingEvent.objects.filter(organization_id=organization_id, recorded_at__gt=instant)
    roots = (
        ("odometer", "root_odometer__vehicle_id"),
        ("hours", "root_hours__vehicle_id"),
    )
    for root_kind, vehicle_field in roots:
        if kind is not None and kind != root_kind:
            continue
        found.update(
            str(vehicle_id)
            for vehicle_id in events.filter(**{f"{vehicle_field}__in": vehicle_ids})
            .values_list(vehicle_field, flat=True)
            .distinct()
        )
    return found
