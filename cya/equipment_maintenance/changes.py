"""A change of a schedule or checklist that nobody has made yet, and its effect (CFG-6, EQC-9)."""

from dataclasses import dataclass, field, replace
from datetime import date, datetime

from cya.core.audit_commands import CommandRefused
from cya.equipment_maintenance.check_windows import local_date
from cya.equipment_maintenance.models import EquipmentCheckSchedule
from cya.maintenance.check_schedule import DueTime
from cya.vehicle_checks.facade import asset_change_effect

SHOWN_DUE_TIMES = 3


@dataclass(frozen=True)
class History:
    """All that decides what one checklist owes."""

    schedules: tuple  # its revisions
    versions: tuple  # (effective at, version id, item ids)
    ended_at: datetime | None


@dataclass(frozen=True)
class Change:
    """The next schedule, the items of the next version, or without both the checklist's end.

    ``asked`` is what the person asked for, in JSON's types: the digest of the effect covers it, so
    a confirmation makes the very change that was shown (CFG-6).
    """

    asset_id: str
    checklist_id: str
    effective_at: datetime
    schedule: EquipmentCheckSchedule | None = None  # not saved
    items: tuple[str, ...] | None = None  # a new item has an id that nothing else has
    asked: dict = field(default_factory=dict)
    # The next ones from when it applies, as the page shows them, each with its local date.
    due_times: tuple[tuple[DueTime, date], ...] = ()

    def of(self, history):
        """The history as it would be after this change."""
        if self.schedule is not None:
            return replace(history, schedules=(*history.schedules, self.schedule))
        if self.items is not None:
            version = (self.effective_at, "", self.items)
            return replace(history, versions=(*history.versions, version))
        return replace(history, ended_at=self.effective_at)


def effect_of(organization_id, change, now):
    """What the change would do to what the asset owes, now and next."""
    # Not at the top: the commands of the schedule use this module.
    from cya.equipment_maintenance.schedules import next_due_times, revisions

    if change.schedule is not None or change.items is not None:
        rows = revisions(organization_id, change.checklist_id)
        if change.schedule is not None:
            rows.append(change.schedule)
        if rows and rows[-1].event == "SET":
            at = max(now, change.effective_at)
            due_times = tuple(
                (due, local_date(rows[-1], due.due_at))
                for due in next_due_times(rows, at, SHOWN_DUE_TIMES)
            )
            change = replace(change, due_times=due_times)
    return asset_change_effect(organization_id, change.asset_id, change, now)


def refuse_other_effect(organization_id, change, now, shown):
    """Refuse a change that does something else than the person was shown (CFG-6).

    ``shown`` is the digest of the effect on the page. Without one, nobody was shown anything, so
    nothing that is open may change. The caller holds the locks.
    """
    effect = effect_of(organization_id, change, now)
    if effect.changes if shown is None else effect.digest != shown:
        raise CommandRefused("STALE_EFFECT")
