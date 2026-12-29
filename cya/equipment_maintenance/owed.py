"""What an asset's checklist and schedule owe, for the shared obligations (SPEC EQC-9, #838).

``cya.obligations.asset_obligations`` reaches this through the ASSET_PROBLEMS registry.
"""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from cya.equipment_maintenance.check_windows import late_limit, windows
from cya.equipment_maintenance.models import (
    EquipmentChecklistEnd,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.problem_subject import checklist
from cya.equipment_maintenance.schedules import revisions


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


def scheduled_assets(organization_id):
    """The ids of assets whose checklist has, or had, a schedule."""
    rows = EquipmentCheckSchedule.objects.filter(organization_id=organization_id)
    return {str(pk) for pk in rows.values_list("asset_id", flat=True).distinct()}


def owed(organization_id, asset_id, *, now, start, end, since=None):
    """Every item's checks that are due at ``start`` or later and open at ``end`` or earlier.

    ``since`` is when the agency had the module again after a break: nothing due before it is
    owed, and a window that opened in the break opens then. The version in force when a window
    opens decides its items (EQC-5). Empty for a retired asset or an ended checklist.
    """
    held = checklist(organization_id, asset_id, now)
    if held is None:
        return []
    versions = _versions(organization_id, held[0])
    starts = [effective_at for effective_at, _version, _items in versions]
    if since is not None:
        start = max(start, since)
    found = []
    for window in windows(revisions(organization_id, held[0]), start, end):
        if not window.owed:
            continue
        opens_at = window.opens_at if since is None else max(window.opens_at, since)
        position = bisect_right(starts, opens_at)
        if not position:
            continue
        _effective_at, version_id, items = versions[position - 1]
        found += [
            Owed(
                item_id,
                version_id,
                window.schedule_id,
                window.due.due_at,
                opens_at,
                window.due.grace_until,
                window.due.next_opens_at,
            )
            for item_id in items
        ]
    return found


def _versions(organization_id, checklist_id):
    """[(effective at, version id, item ids)] of the published versions, in order."""
    rows = list(
        EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            checklist_id=checklist_id,
            pk__in=EquipmentChecklistVersionPublication.objects.filter(
                organization_id=organization_id, checklist_id=checklist_id
            ).values("version_id"),
        )
        .order_by("effective_at", "revision")
        .values_list("effective_at", "pk")
    )
    items = defaultdict(list)
    for version_id, item_id in (
        EquipmentChecklistVersionItem.objects.filter(
            organization_id=organization_id, version_id__in=[pk for _at, pk in rows]
        )
        .order_by("position")
        .values_list("version_id", "item_id")
    ):
        items[str(version_id)].append(str(item_id))
    return [(effective_at, str(pk), items[str(pk)]) for effective_at, pk in rows]


def limits(organization_id, rows):
    """{obligation id: (missed at, ended at)} of an asset's obligations, None where not known.

    Missed at the opening of the next window, or ended by the end of the schedule or the
    checklist, or by the first version without the item. All of it is known history, so what a
    change that has not taken effect will do is included with its own time.
    """
    rows = list(rows)
    checklist_of = {
        str(pk): str(checklist_id)
        for pk, checklist_id in EquipmentCheckSchedule.objects.filter(
            organization_id=organization_id, pk__in={row.check_schedule_id for row in rows}
        ).values_list("pk", "checklist_id")
    }
    history = {
        checklist_id: (
            revisions(organization_id, checklist_id),
            _versions(organization_id, checklist_id),
        )
        for checklist_id in set(checklist_of.values())
    }
    ends = {
        str(pk): recorded_at
        for pk, recorded_at in EquipmentChecklistEnd.objects.filter(
            organization_id=organization_id, checklist_id__in=history
        ).values_list("checklist_id", "recorded_at")
    }
    found = {}
    for row in rows:
        checklist_id = checklist_of[str(row.check_schedule_id)]
        schedules, versions = history[checklist_id]
        limit = late_limit(schedules, row.check_schedule_id, row.due_at, row.early_at)
        removed = next(
            (
                effective_at
                for effective_at, _version, items in versions
                if effective_at > row.early_at and str(row.asset_item_id) not in items
            ),
            None,
        )
        ended = [
            ends.get(checklist_id),
            removed,
            limit.at if limit and limit.ended else None,
        ]
        found[str(row.pk)] = (
            limit.at if limit and not limit.ended else None,
            min((at for at in ended if at is not None), default=None),
        )
    return found
