"""The one history of a vehicle's meter readings (SPEC 6.4 ODO-3, ODO-5, ODO-6; 19.0.0 MNT-9).

Shared by Ambulance checks and Vehicle maintenance (MTR-1, issue #805): the order of readings,
the neighbours a new one is compared with, and the plausibility limit. Nothing here knows about
checks, obligations or paper entry, so it works for an agency without Ambulance checks.
"""

from decimal import Decimal

from django.db.models import F, Q, Window
from django.db.models.functions import Coalesce, RowNumber

from cya.odometer.models import (
    DEFAULT_MAX_INCREASE,
    OdometerEntry,
    OdometerThreshold,
    ReadingEvent,
)


def sequence_key(root):
    """A root reading's place in its vehicle's sequence (SPEC 8.0.0 ODO-6, LATE-5).

    (qualifying instant, recorded instant, id): a paper reading sits at its performance instant,
    a live one at its recorded instant, as before.
    """
    return (root.performed_at or root.recorded_at, root.recorded_at, str(root.pk))


def effective_tips(model, organization_id, **only):
    """The newest entry of every chain that counts: not invalidated, and not replaced."""
    root_field = "root_odometer_id" if model is OdometerEntry else "root_hours_id"
    invalidated = ReadingEvent.objects.filter(
        organization_id=organization_id,
        event_type="INVALIDATION",
        **{f"{root_field}__isnull": False},
    ).values(root_field)
    superseded = model.objects.filter(
        organization_id=organization_id, predecessor_entry__isnull=False
    ).values("predecessor_entry_id")
    # The new root alone ends the chain it replaces, so no half replacement is ever effective.
    replaced = model.objects.filter(
        organization_id=organization_id, replaces_entry__isnull=False
    ).values("replaces_entry_id")
    return (
        model.objects.filter(organization_id=organization_id, **only)
        .exclude(root_entry_id__in=invalidated)
        .exclude(pk__in=superseded)
        .exclude(root_entry_id__in=replaced)
        .annotate(seq_at=Coalesce("root_entry__performed_at", "root_entry__recorded_at"))
    )


def is_maintenance(root):
    """Entered in Vehicle maintenance: it has a taken-at time and no paper batch (MTR-3)."""
    return root.performed_at is not None and root.paper_entry_batch_id is None


def _relative(key, before):
    at, recorded, pk = key
    if before:
        return (
            Q(seq_at__lt=at)
            | Q(seq_at=at, root_entry__recorded_at__lt=recorded)
            | Q(seq_at=at, root_entry__recorded_at=recorded, root_entry_id__lt=pk)
        )
    return (
        Q(seq_at__gt=at)
        | Q(seq_at=at, root_entry__recorded_at__gt=recorded)
        | Q(seq_at=at, root_entry__recorded_at=recorded, root_entry_id__gt=pk)
    )


def _without(rows, root):
    return rows if root is None else rows.exclude(root_entry_id=root.pk)


def previous_reading(
    model, organization_id, vehicle_id, *, before_root=None, before=None, without=None
):
    """The newest effective reading in sequence order, optionally before one root or key.

    Corrections are recorded later than the reading they replace, but do not move that reading's
    place in the odometer sequence: order by the root's sequence_key, not the current chain
    tip's timestamp. ``without`` leaves out one root's chain, which a new reading replaces.
    """
    rows = _without(effective_tips(model, organization_id, vehicle_id=vehicle_id), without)
    key = sequence_key(before_root) if before_root is not None else before
    if key is not None:
        rows = rows.filter(_relative(key, before=True))
    return rows.order_by("-seq_at", "-root_entry__recorded_at", "-root_entry_id").first()


def latest_readings(model, organization_id, vehicle_ids):
    """{vehicle id: its newest effective reading}, in one query for any number of vehicles.

    The same reading as previous_reading() gives for each. ``seq_at`` on it is when it was taken.
    """
    newest_first = Window(
        RowNumber(),
        partition_by=F("vehicle_id"),
        order_by=[
            F("seq_at").desc(),
            F("root_entry__recorded_at").desc(),
            F("root_entry_id").desc(),
        ],
    )
    rows = effective_tips(model, organization_id, vehicle_id__in=list(vehicle_ids))
    return {str(row.vehicle_id): row for row in rows.annotate(place=newest_first).filter(place=1)}


def next_reading(model, organization_id, vehicle_id, *, after_root=None, after=None, without=None):
    """The oldest effective reading in sequence order strictly after one root or key."""
    key = sequence_key(after_root) if after_root is not None else after
    rows = _without(effective_tips(model, organization_id, vehicle_id=vehicle_id), without)
    rows = rows.filter(_relative(key, before=False))
    return rows.order_by("seq_at", "root_entry__recorded_at", "root_entry_id").first()


def threshold_for(organization_id, unit):
    """The latest administrator-set revision for the unit, else the default (ODO-3, OQ-55)."""
    latest = (
        OdometerThreshold.objects.filter(organization_id=organization_id, unit=unit)
        .order_by("-revision")
        .first()
    )
    return latest.max_increase if latest else Decimal(DEFAULT_MAX_INCREASE[unit])


def anomaly(value, prior, limit):
    """LOWER, JUMP or None for a reading against the previous one (limit None: no jump rule)."""
    if prior is None:
        return None
    if value < prior.value:
        return "LOWER"
    if limit is not None and value - prior.value > limit:
        return "JUMP"
    return None


def neighbours(model, organization_id, vehicle_id, at, now, new_root_id, *, replacing=None):
    """(previous, next) effective readings around a new reading's place in the sequence.

    A live reading's place is now, after every reading, so it has no next one and its previous
    one is the vehicle's latest, as before. A paper reading's place is its performance instant,
    a maintenance reading's its taken-at time. ``replacing`` is a root this one takes the place of.
    """
    if at is None:
        return previous_reading(model, organization_id, vehicle_id), None
    key = (at, now, new_root_id)
    return (
        previous_reading(model, organization_id, vehicle_id, before=key, without=replacing),
        next_reading(model, organization_id, vehicle_id, after=key, without=replacing),
    )


def against_next(value, following, limit):
    """ODO-6: a paper reading is anomalous above the next reading, or far below it (odometer)."""
    if following is None:
        return None
    if value > following.value:
        return "HIGHER_THAN_NEXT"
    if limit is not None and following.value - value > limit:
        return "FAR_BELOW_NEXT"
    return None
