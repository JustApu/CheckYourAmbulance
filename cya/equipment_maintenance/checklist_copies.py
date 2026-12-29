"""Starting an asset's checklist from another asset's (SPEC §11.12 EQC-6, issue #835).

The copy is a first draft. It takes the items in their order and, if kept, the schedule with a new
first date; no check, date, problem or history, and no identity of an item.
"""

from datetime import date

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused, Plan
from cya.equipment_maintenance.checklist_commands import _evidence, _execute, _latest
from cya.equipment_maintenance.models import (
    EquipmentChecklistDraft,
    EquipmentChecklistOpen,
    EquipmentChecklistVersionItem,
)
from cya.equipment_maintenance.schedule_values import (
    ScheduleCommandRefused,
    schedule_from_json,
    schedule_json,
    schedule_of,
)
from cya.equipment_maintenance.schedules import in_force, revisions
from cya.maintenance import assets


def item_values(row):
    """What a published item says, as a draft keeps it."""
    item = {"name": row.name, "instructions": row.instructions, "kind": row.kind}
    if row.kind == "count":
        item.update(expected_count=row.expected_count, count_unit=row.count_unit)
    elif row.kind == "measurement":
        item["measurement_unit"] = row.measurement_unit
        for name in ("measurement_min", "measurement_max"):
            value = getattr(row, name)
            item[name] = None if value is None else str(value)
    return item


def source_of(organization_id, asset_id, at):
    """(checklist id, newest version, its items, the schedule's revision) of a checklist in use.

    The newest version may still wait, as an edit starts from it too. The schedule is the one in
    force, or else the first one that waits. None for an asset without a checklist in use.
    """
    opened = EquipmentChecklistOpen.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    ).first()
    if opened is None:
        return None
    version = _latest(organization_id, opened.checklist_id)
    items = EquipmentChecklistVersionItem.objects.filter(
        organization_id=organization_id, version_id=version.id
    ).order_by("position")
    rows = revisions(organization_id, opened.checklist_id)
    now = in_force(rows, at)
    if now is None or now.event != "SET":
        now = next((row for row in rows if row.event == "SET" and row.effective_at > at), None)
    return str(opened.checklist_id), version, [item_values(item) for item in items], now


def copy_checklist(
    *, asset_id, source_asset_id, source_version_id, schedule_id=None, first_date=None, **context
):
    """Start the asset's first draft from the checklist of another asset.

    ``source_version_id`` and ``schedule_id`` are the ones that the person saw; without the latter
    the schedule is left out. Any asset of the agency may be the source, also a retired one.
    """
    organization_id = str(context["organization_id"])

    def build(_actor):
        try:
            target, source = canonical_id(asset_id), canonical_id(source_asset_id)
            version_id = canonical_id(source_version_id)
            kept = canonical_id(schedule_id) if schedule_id else None
        except (TypeError, ValueError):
            raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
        locked = assets.asset_subjects(organization_id, [target, source], lock=True)
        subjects = {str(subject.pk): subject for subject in locked}
        if not {target, source} <= set(subjects):
            raise CommandRefused("ASSET_NOT_FOUND")
        if not subjects[target].active:
            raise CommandRefused("ASSET_RETIRED")
        named = {"organization_id": organization_id, "asset_id": target}
        if any(
            model.objects.filter(**named).exists()
            for model in (EquipmentChecklistOpen, EquipmentChecklistDraft)
        ):
            raise CommandRefused("CHECKLIST_EXISTS")
        found = source_of(organization_id, source, timezone.now())
        if found is None:
            raise CommandRefused("COPY_SOURCE_CHANGED")
        _checklist_id, version, items, row = found
        if str(version.id) != version_id or (kept and (row is None or str(row.id) != kept)):
            raise CommandRefused("COPY_SOURCE_CHANGED")
        schedule = None
        if kept:
            if type(first_date) is not date:
                raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "first_date")
            # Counted from its new first date, the schedule has to fit EQC-8 again.
            again = schedule_from_json(schedule_json(schedule_of(row)), first_date)
            schedule = schedule_json(again)
        draft_id = new_id()

        def apply(receipt, actor):
            EquipmentChecklistDraft.objects.create(
                id=draft_id,
                asset_id=target,
                revision=1,
                items=[{**item, "draft_item_id": new_id()} for item in items],
                schedule=schedule,
                **_evidence(receipt, actor),
            )

        return Plan(
            response_body={"code": "COPIED", "draft_id": draft_id, "revision": 1},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "asset_id": target,
                    "draft_id": draft_id,
                    "source_asset_id": source,
                    "source_version_id": version_id,
                    "schedule": schedule,
                },
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type="EQUIPMENT_CHECKLIST_COPY",
        intent={
            "asset_id": asset_id,
            "source_asset_id": source_asset_id,
            "source_version_id": source_version_id,
            "schedule_id": schedule_id,
            "first_date": str(first_date) if first_date else None,
        },
        build=build,
    )
