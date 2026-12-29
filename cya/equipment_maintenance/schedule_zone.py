"""Asset check schedules in a change of the agency's time zone (SPEC EQC-8, TIME-5; issue #839).

A schedule keeps its local time. The zone change is one audited command of the schema owner, for
every schedule of the agency (cya.schedules.zone_change). It asks this module, through the
ZONE_SCHEDULES registry, what its schedules get, and writes that in its own transaction.
"""

from dataclasses import dataclass

from cya.equipment_maintenance.models import (
    SCHEDULE_FIELDS,
    EquipmentChecklistOpen,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.schedule_words import schedule_text

# The audit event holds at most 256 KB. Each revision names the command that wrote it as well.
AUDITED = 3_000


@dataclass(frozen=True)
class ZoneSchedules:
    """The new revisions, and the schedules that keep the change from applying."""

    rows: tuple
    later: tuple

    @property
    def lines(self):
        return [
            f"asset {row.asset_id} check schedule revision {row.revision}: "
            f"{schedule_text(row).rstrip('.')}, in {row.zone}"
            for row in self.rows
        ]

    @property
    def revisions(self):
        """{checklist id: its new revision}, with the number of all of them."""
        return {
            "count": len(self.rows),
            "revisions": {str(row.checklist_id): row.revision for row in self.rows[:AUDITED]},
        }

    def write(self, receipt):
        for row in self.rows:
            row.command, row.recorded_at = receipt, receipt.recorded_at
        EquipmentCheckSchedule.objects.bulk_create(self.rows, batch_size=500)


def read(organization_id, new_zone, effective_at):
    """What the change would do now. A checklist or a schedule that has ended gets nothing."""
    latest = {}
    in_use = EquipmentChecklistOpen.objects.filter(organization_id=organization_id)
    rows = EquipmentCheckSchedule.objects.filter(
        organization_id=organization_id, checklist_id__in=in_use.values("checklist_id")
    ).order_by("asset_id", "checklist_id", "-revision")
    for row in rows:
        latest.setdefault(row.checklist_id, row)
    return ZoneSchedules(
        rows=tuple(
            EquipmentCheckSchedule(
                organization_id=organization_id,
                checklist_id=row.checklist_id,
                asset_id=row.asset_id,
                revision=row.revision + 1,
                prior_id=row.pk,
                event="SET",
                effective_at=effective_at,
                **{**{name: getattr(row, name) for name in SCHEDULE_FIELDS}, "zone": new_zone},
            )
            for row in latest.values()
            if row.event == "SET"
        ),
        later=tuple(
            f"check schedule of asset {row.asset_id}"
            for row in latest.values()
            if row.effective_at >= effective_at
        ),
    )
