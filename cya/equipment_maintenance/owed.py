"""What an asset's checklist and schedule owe, for the shared obligations (SPEC EQC-9, #838, #839).

``cya.obligations.asset_obligations`` and ``asset_due`` reach this through the ASSET_PROBLEMS
registry. With a ``Change``, both answer for the history as it would be after it.
"""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

from cya.equipment_maintenance.changes import History
from cya.equipment_maintenance.check_windows import (
    late_limit,
    local_date,
    replaced_at,
    windows,
)
from cya.equipment_maintenance.models import (
    EquipmentChecklistEnd,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.problem_subject import checklist
from cya.maintenance import asset_status


@dataclass(frozen=True)
class Owed:
    """One item's check for one due time. ``early_at`` is from when a check counts for it."""

    item_id: str
    version_id: str
    schedule_id: str
    due_at: datetime
    early_at: datetime
    grace_at: datetime
    next_opens_at: datetime | None
    date: date  # the local date of the due time
    revision: int  # of the schedule


@dataclass(frozen=True)
class Limits:
    """What the history says about one obligation; each time is None where there is none.

    ``kept``: a change of time zone left it as it was, because it has a check (TIME-5).
    """

    missed_at: datetime | None  # the next window opened
    # The schedule or the checklist ended, the item was removed, or the asset was retired.
    ended_at: datetime | None
    replaced_at: datetime | None  # another schedule took its place before it was due
    date: date  # the local date of its due time
    revision: int  # of its schedule
    kept: bool

    @property
    def closed_at(self):
        """From when a check no longer counts for it."""
        times = (self.missed_at, self.ended_at, self.replaced_at)
        return min((at for at in times if at is not None), default=None)


def _histories(organization_id, checklist_ids, change=None):
    """{checklist id: History}."""
    rows = {"organization_id": organization_id, "checklist_id__in": checklist_ids}
    ended = {
        str(checklist_id): recorded_at
        for checklist_id, recorded_at in EquipmentChecklistEnd.objects.filter(**rows).values_list(
            "checklist_id", "recorded_at"
        )
    }
    schedules = defaultdict(list)
    for row in EquipmentCheckSchedule.objects.filter(**rows).order_by("revision"):
        schedules[str(row.checklist_id)].append(row)
    versions = _versions(rows)
    found = {
        checklist_id: History(
            tuple(schedules[checklist_id]), tuple(versions[checklist_id]), ended.get(checklist_id)
        )
        for checklist_id in checklist_ids
    }
    if change is not None and change.checklist_id in found:
        found[change.checklist_id] = change.of(found[change.checklist_id])
    return found


def scheduled_assets(organization_id):
    """The ids of assets whose checklist has, or had, a schedule."""
    rows = EquipmentCheckSchedule.objects.filter(organization_id=organization_id)
    return {str(pk) for pk in rows.values_list("asset_id", flat=True).distinct()}


def owed(organization_id, asset_id, *, now, start, end, opening, change=None):
    """Every item's checks that are due at ``start`` or later and open at ``end`` or earlier.

    ``opening(opens_at, due_at)`` says when a window opened for the agency, or None when it did not
    because the agency was without the module (EQC-17). The version in force then decides the items
    (EQC-5). A due time that another schedule replaces is owed until that takes effect. Empty for a
    retired asset or an ended checklist, and without what an earlier retirement ended (EQC-13).
    """
    held = checklist(organization_id, asset_id, now)
    if held is None:
        return []
    history = _histories(organization_id, {held[0]}, change)[held[0]]
    if history.ended_at is not None and history.ended_at <= now:
        return []
    starts = [effective_at for effective_at, _version, _items in history.versions]
    schedules = {str(row.pk): row for row in history.schedules}
    due_windows = list(windows(history.schedules, start, end))
    if not due_windows:
        return []
    statuses = asset_status.history(
        organization_id, asset_id, min(window.due.due_at for window in due_windows)
    )
    found = []
    for window in due_windows:
        if window.until is not None and window.until <= now:
            continue
        if asset_status.closed_at(statuses, window.due.due_at) is not None:
            continue
        opens_at = opening(window.opens_at, window.due.due_at)
        if opens_at is None:
            continue
        position = bisect_right(starts, opens_at)
        if not position:
            continue
        _effective_at, version_id, items = history.versions[position - 1]
        schedule = schedules[window.schedule_id]
        found += [
            Owed(
                item_id,
                version_id,
                window.schedule_id,
                window.due.due_at,
                opens_at,
                window.due.grace_until,
                window.due.next_opens_at,
                local_date(schedule, window.due.due_at),
                schedule.revision,
            )
            for item_id in items
        ]
    return found


def _versions(checklists):
    """{checklist id: [(effective at, version id, item ids)]} of the published ones, in order."""
    rows = list(
        EquipmentChecklistVersion.objects.filter(
            pk__in=EquipmentChecklistVersionPublication.objects.filter(**checklists).values(
                "version_id"
            ),
            **checklists,
        )
        .order_by("effective_at", "revision")
        .values_list("checklist_id", "effective_at", "pk")
    )
    items = defaultdict(list)
    for version_id, item_id in (
        EquipmentChecklistVersionItem.objects.filter(
            organization_id=checklists["organization_id"],
            version_id__in=[pk for _checklist_id, _at, pk in rows],
        )
        .order_by("position")
        .values_list("version_id", "item_id")
    ):
        items[str(version_id)].append(str(item_id))
    found = defaultdict(list)
    for checklist_id, effective_at, pk in rows:
        found[str(checklist_id)].append((effective_at, str(pk), items[str(pk)]))
    return found


def limits(organization_id, rows, *, checked=(), change=None, at=None):
    """{obligation id: Limits} of assets' obligations; ``checked`` has the ids with a check.

    All of it is known history, so what a change that has not taken effect will do is included with
    its own time. Only a retirement depends on the moment ``at``: until the asset is restored, nobody
    knows which due times still come after that (EQC-13).
    """
    rows = list(rows)
    if not rows:
        return {}
    since = min(row.due_at for row in rows)
    statuses = asset_status.histories(
        organization_id, {row.asset_id for row in rows}, min(since, at or since)
    )
    checklist_of = {
        str(pk): str(checklist_id)
        for pk, checklist_id in EquipmentCheckSchedule.objects.filter(
            organization_id=organization_id, pk__in={row.check_schedule_id for row in rows}
        ).values_list("pk", "checklist_id")
    }
    if change is not None and change.schedule is not None:
        checklist_of[str(change.schedule.pk)] = change.checklist_id
    history = _histories(organization_id, set(checklist_of.values()), change)
    return {
        str(row.pk): _limits(
            row,
            history[checklist_of[str(row.check_schedule_id)]],
            str(row.pk) in checked,
            asset_status.closed_at(statuses.get(str(row.asset_id), ()), row.due_at, at),
        )
        for row in rows
    }


def _limits(row, history, checked, retired_at):
    own = str(row.check_schedule_id), row.due_at
    limit = late_limit(history.schedules, *own, row.early_at)
    removed = (
        effective_at
        for effective_at, _version, items in history.versions
        if effective_at >= row.early_at and str(row.asset_item_id) not in items
    )
    ended = [
        history.ended_at,
        next(removed, None),
        limit.at if limit and limit.ended else None,
        retired_at,
    ]
    unchecked = replaced_at(history.schedules, *own)
    replaced = replaced_at(history.schedules, *own, checked=checked)
    schedule = next(each for each in history.schedules if str(each.pk) == own[0])
    return Limits(
        missed_at=limit.at if limit and not limit.ended else None,
        ended_at=min((at for at in ended if at is not None), default=None),
        replaced_at=replaced,
        date=local_date(schedule, row.due_at),
        revision=schedule.revision,
        kept=unchecked is not None and replaced is None,
    )
