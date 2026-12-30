"""The state of each of many assets (SPEC EQC-15, EQC-16, §19.9, issue #842).

The one answer for the equipment list, the attention list, a vehicle's page and the daily email, so
that they cannot disagree. Nothing is stored. What is due comes from the calculation of one asset's
page (``cya.obligations.asset_due``), and the number of queries does not grow with the assets.

The caller has checked who asks (``check_policy``).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from cya.accounts.models import Organization
from cya.core import expiry_warnings
from cya.equipment_maintenance.models import (
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.schedules import in_force, next_due_times
from cya.maintenance.assets import TooManyStatusChanges
from cya.vehicle_checks import facade as checks

OVERDUE, DUE, ATTENTION = "overdue", "due", "attention"
EXPIRED, EXPIRING, OUT_OF_SERVICE = "expired", "expiring", "out_of_service"
LABELS = {
    OVERDUE: "Overdue",
    DUE: "Due",
    ATTENTION: "Needs attention",
    EXPIRED: "Expired",
    EXPIRING: "Expiring",
    OUT_OF_SERVICE: "Out of service",
}
RED = frozenset({"FAILED", "UNABLE_TO_INSPECT"})
UPCOMING = 8  # due times looked at for the next one; those already checked are passed over


class StatesUnavailable(ValueError):
    """The states cannot be calculated; Home and the other pages say so and still open."""


@dataclass(frozen=True)
class DueCheck:
    """A due time whose window is open and that still has items to check: one entry (EQC-16)."""

    due_at: datetime
    left: int
    overdue: bool

    @property
    def state(self):
        return OVERDUE if self.overdue else DUE


@dataclass(frozen=True)
class DateInUse:
    """The expiration date of one item, with the warning interval that it is within, if any."""

    item_id: str
    name: str
    on: date
    interval: int | None
    expired: bool

    @property
    def state(self):
        if self.expired:
            return EXPIRED
        return None if self.interval is None else EXPIRING


@dataclass(frozen=True)
class AssetState:
    """What the list says about one asset. An asset can be in several states at once."""

    asset_id: str
    checklist_id: str | None = None  # published, in force and not ended
    has_schedule: bool = False
    due: tuple[DueCheck, ...] = ()
    next_due_at: datetime | None = None
    last_checked_at: datetime | None = None  # of the item checked longest ago; None is "Not yet"
    dates: tuple[DateInUse, ...] = ()  # those that are expiring or expired
    problems: int = 0
    needs_attention: bool = False
    out_of_service: bool = False

    @property
    def has_checklist(self):
        return self.checklist_id is not None

    @property
    def states(self):
        """Its states, the most pressing first."""
        found = {each.state for each in (*self.due, *self.dates)}
        if self.needs_attention:
            found.add(ATTENTION)
        if self.out_of_service:
            found.add(OUT_OF_SERVICE)
        return tuple(state for state in LABELS if state in found)


def _checklists(organization_id, asset_ids, now):
    """({asset id: its open checklist with a version in force}, [the ids of those versions])."""
    opened = {
        str(asset_id): str(checklist_id)
        for asset_id, checklist_id in EquipmentChecklistOpen.objects.filter(
            organization_id=organization_id, asset_id__in=asset_ids
        ).values_list("asset_id", "checklist_id")
    }
    published = EquipmentChecklistVersionPublication.objects.filter(
        organization_id=organization_id, checklist_id__in=opened.values()
    )
    versions = {
        str(checklist_id): version_id
        for checklist_id, version_id in EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            checklist_id__in=opened.values(),
            effective_at__lte=now,
            pk__in=published.values("version_id"),
        )
        .order_by("effective_at", "revision")
        .values_list("checklist_id", "pk")
    }
    held = {pk: checklist for pk, checklist in opened.items() if checklist in versions}
    return held, list(versions.values())


def _schedules(organization_id, checklist_ids):
    """{checklist id: its schedule revisions, the first one first}."""
    found = defaultdict(list)
    for row in EquipmentCheckSchedule.objects.filter(
        organization_id=organization_id, checklist_id__in=checklist_ids
    ).order_by("revision"):
        found[str(row.checklist_id)].append(row)
    return found


def _open(due, now):
    """The DueCheck of a due time whose window opened, or None when nothing of it is left."""
    left, overdue = due.open_at(now)
    return DueCheck(due.due_at, len(left), overdue) if left and not due.paused else None


def _next(rows, dues, now):
    """The next due time that was not already checked, or None without a schedule."""
    checked = {due.due_at for due in dues if due.checked}
    times = (due.due_at for due in next_due_times(rows, now, UPCOMING))
    return next((due_at for due_at in times if due_at not in checked), None)


def _date(row, today, intervals):
    days = (row.date_in_use - today).days
    return DateInUse(
        str(row.item_id),
        row.name,
        row.date_in_use,
        expiry_warnings.classify(days, intervals),
        expired=days < 0,
    )


def asset_states(organization_id, subjects, now):
    """{asset id: AssetState} of these assets (``assets.asset_subjects``)."""
    organization_id = str(organization_id)
    subjects = {str(subject.pk): subject for subject in subjects}
    if not subjects:
        return {}
    held, versions = _checklists(organization_id, list(subjects), now)
    in_use = [asset_id for asset_id in held if subjects[asset_id].active]
    schedules = _schedules(organization_id, [held[asset_id] for asset_id in in_use])
    scheduled = {
        asset_id
        for asset_id in in_use
        if (row := in_force(schedules[held[asset_id]], now)) and row.event == "SET"
    }
    # Also of a schedule that has just ended or not begun: what was due before is still owed.
    owing = [asset_id for asset_id in in_use if schedules[held[asset_id]]]
    try:
        dues = checks.asset_newest_due_times(organization_id, owing, now)
    except TooManyStatusChanges as error:
        raise StatesUnavailable("too many changes of status") from error
    items = defaultdict(list)
    for row in checks.asset_item_facts(
        organization_id,
        EquipmentChecklistVersionItem.objects.filter(
            organization_id=organization_id, version_id__in=versions
        ).order_by("position"),
    ):
        items[str(row.asset_id)].append(row)
    problems = checks.assets_with_open_problems(organization_id, list(subjects))
    zone = Organization.objects.values_list("station_zone", flat=True).get(pk=organization_id)
    today = now.astimezone(ZoneInfo(zone)).date()
    intervals = expiry_warnings.effective_days(
        organization_id, expiry_warnings.EQUIPMENT_MAINTENANCE
    )
    found = {}
    for asset_id, subject in subjects.items():
        own, times = items.get(asset_id, ()), dues.get(asset_id, ())
        last = [row.last_checked_at for row in own]
        dates = ()
        if subject.active and subject.status != "PERMANENTLY_ISSUED":  # EQC-15
            dates = [_date(row, today, intervals) for row in own if row.date_in_use is not None]
        rows = schedules[held[asset_id]] if asset_id in in_use else ()
        found[asset_id] = AssetState(
            asset_id=asset_id,
            checklist_id=held.get(asset_id),
            has_schedule=asset_id in scheduled or bool(next_due_times(rows, now, 1)),
            due=tuple(entry for due in times if (entry := _open(due, now))),
            next_due_at=_next(rows, times, now),
            last_checked_at=min(last) if last and None not in last else None,
            dates=tuple(each for each in dates if each.state),
            problems=problems.get(asset_id, 0),
            needs_attention=asset_id in problems or any(row.newest_outcome in RED for row in own),
            out_of_service=subject.status == "OUT_OF_SERVICE",
        )
    return found
