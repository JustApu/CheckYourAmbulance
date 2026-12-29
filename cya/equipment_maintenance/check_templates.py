"""Checklist templates and applying one to several assets (SPEC §11.12 EQC-6, issue #835).

Each change of a template is a new revision, so its history shows a renaming and a time out of use
as well. Applying copies: the checklists that it starts never follow the template afterwards.
"""

from datetime import date
from time import monotonic

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused, Plan
from cya.equipment_maintenance.checklist_commands import (
    _evidence,
    _execute,
    _normalize_items,
    agency_zone,
    item_refusal,
    write_version,
)
from cya.equipment_maintenance.models import (
    MAX_ITEM_NAME,
    SCHEDULE_FIELDS,
    EquipmentChecklistDraft,
    EquipmentChecklistOpen,
    EquipmentCheckTemplate,
)
from cya.equipment_maintenance.schedule_values import (
    NO_FIRST_DATE,
    ScheduleCommandRefused,
    build_schedule,
    schedule_from_json,
    schedule_json,
)
from cya.maintenance import assets
from cya.vehicle_checks.facade import asset_schedule_changed

MAX_ASSETS = 100
# How long applying a template may spend on what the new checklists owe, while the person waits.
# generate_obligations does the rest.
OWED_SECONDS = 10
# Why an asset is left out when a template is applied.
RETIRED, CHECKLIST, DRAFT = "RETIRED", "CHECKLIST", "DRAFT"
_SCHEDULE_VALUES = set(SCHEDULE_FIELDS) - {"first_date", "zone"}


# Reading


def template_revisions(organization_id, template_id):
    """The template's revisions, the first one first; none for another agency's template."""
    return EquipmentCheckTemplate.objects.filter(
        organization_id=organization_id, template_key=template_id
    ).order_by("revision")


def templates(organization_id):
    """The newest revision of every template of the agency, those in use first."""
    newest = {
        row.template_key: row
        for row in EquipmentCheckTemplate.objects.filter(organization_id=organization_id).order_by(
            "revision"
        )
    }
    return sorted(newest.values(), key=lambda row: (not row.active, row.name.casefold(), row.pk))


def left_out(organization_id, subjects):
    """{asset id: why} for those of these assets that cannot start a checklist."""
    ids = [str(subject.pk) for subject in subjects]
    named = {"organization_id": organization_id, "asset_id__in": ids}
    why = {}
    for model, reason in ((EquipmentChecklistDraft, DRAFT), (EquipmentChecklistOpen, CHECKLIST)):
        found = model.objects.filter(**named).values_list("asset_id", flat=True)
        why.update((str(asset_id), reason) for asset_id in found)
    why.update((str(subject.pk), RETIRED) for subject in subjects if not subject.active)
    return why


# Changing


def _expected(organization_id, template_id, revision):
    try:
        template_id = canonical_id(template_id)
    except (TypeError, ValueError):
        raise CommandRefused("INVALID_TEMPLATE_REFERENCE") from None
    if type(revision) is not int:
        raise CommandRefused("INVALID_TEMPLATE_REFERENCE")
    latest = template_revisions(organization_id, template_id).last()
    if latest is None:
        raise CommandRefused("TEMPLATE_NOT_FOUND")
    if latest.revision != revision:
        raise CommandRefused("STALE_CHECK_TEMPLATE")
    return latest


def _name(value):
    name = value.strip() if isinstance(value, str) else ""
    if not name or len(name) > MAX_ITEM_NAME or "\x00" in name:
        raise CommandRefused("INVALID_TEMPLATE_NAME")
    return name


def _items(items):
    """The items as a draft keeps them, but with no identity."""
    if not isinstance(items, list):
        raise CommandRefused("INVALID_CHECKLIST_ITEMS")
    if not items:
        raise CommandRefused("TEMPLATE_NEEDS_ITEMS")
    identified = []
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise item_refusal(item, number, "The item cannot be read")
        if {"item_id", "draft_item_id"} & set(item):
            raise item_refusal(
                item, number, "It is an item of a checklist, and a template takes only new items"
            )
        identified.append({**item, "draft_item_id": new_id()})
    cleaned = _normalize_items(
        identified, source_ids=set(), removed_ids=set(), removed_draft_ids=set()
    )
    return [
        {name: value for name, value in item.items() if name != "draft_item_id"} for item in cleaned
    ]


def _schedule(values):
    if values is None:
        return None
    if not isinstance(values, dict) or set(values) != _SCHEDULE_VALUES:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "repeat")
    return schedule_json(build_schedule(first_date=NO_FIRST_DATE, **values), first_date=False)


def _write(command_type, intent, context, values_of):
    """Add one revision. ``values_of()`` gives the one before it, or None, and the new values."""
    organization_id = str(context["organization_id"])

    def build(_actor):
        prior, values = values_of(organization_id)
        key = str(prior.template_key) if prior else new_id()
        revision = prior.revision + 1 if prior else 1

        def apply(receipt, actor):
            EquipmentCheckTemplate.objects.create(
                template_key=key, revision=revision, **values, **_evidence(receipt, actor)
            )

        return Plan(
            response_body={"code": "SAVED", "template_id": key, "revision": revision},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot=prior
            and {
                "schema_version": 1,
                "values": {
                    "template_id": key,
                    "revision": prior.revision,
                    **{name: getattr(prior, name) for name in values},
                },
            },
            new_snapshot={
                "schema_version": 1,
                "values": {"template_id": key, "revision": revision, **values},
            },
        )

    return _run(command_type, intent, context, build)


def _run(command_type, intent, context, build):
    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type=command_type,
        intent=intent,
        build=build,
    )


def save_template(
    *, name, items, schedule=None, template_id=None, expected_revision=None, **context
):
    """Add a template, or change what one says. No asset's checklist changes with it.

    ``schedule`` has the values of ``build_schedule`` but the first date.
    """

    def values_of(organization_id):
        prior = None
        if template_id is not None:
            prior = _expected(organization_id, template_id, expected_revision)
        values = {
            "name": _name(name),
            "active": prior.active if prior else True,
            "items": _items(items),
            "schedule": _schedule(schedule),
        }
        if prior and all(getattr(prior, field) == value for field, value in values.items()):
            raise CommandRefused("NO_CHANGE")
        return prior, values

    intent = {
        "template_id": template_id,
        "expected_revision": expected_revision,
        "name": name,
        "items": items,
        "schedule": {key: str(value) for key, value in schedule.items()}
        if isinstance(schedule, dict)
        else schedule,
    }
    return _write("EQUIPMENT_CHECK_TEMPLATE_SAVE", intent, context, values_of)


def set_template_active(*, template_id, expected_revision, active, **context):
    """Take a template out of use, or back into use. It is never deleted."""

    def values_of(organization_id):
        prior = _expected(organization_id, template_id, expected_revision)
        if type(active) is not bool:
            raise CommandRefused("INVALID_TEMPLATE_REFERENCE")
        if prior.active == active:
            raise CommandRefused("NO_CHANGE")
        return prior, {
            "name": prior.name,
            "active": active,
            "items": prior.items,
            "schedule": prior.schedule,
        }

    intent = {"template_id": template_id, "expected_revision": expected_revision, "active": active}
    return _write("EQUIPMENT_CHECK_TEMPLATE_SET_ACTIVE", intent, context, values_of)


# Applying


def _chosen(asset_ids, skipped):
    """The two lists of the preview with canonical ids: assets to start, and {asset: why not}."""
    try:
        start = [canonical_id(asset_id) for asset_id in asset_ids]
        skip = {canonical_id(asset_id): why for asset_id, why in skipped.items()}
    except (AttributeError, TypeError, ValueError):
        raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
    if len(set(start)) != len(start) or set(start) & set(skip):
        raise CommandRefused("INVALID_CHECKLIST_REFERENCE")
    if not start or len(start) + len(skip) > MAX_ASSETS:
        raise CommandRefused("TEMPLATE_ASSET_COUNT")
    return start, skip


def schedule_for(template, first_date):
    """The template's schedule from this first date, or None when it has none."""
    if (template.schedule is None) != (first_date is None):
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "first_date")
    if template.schedule is None:
        return None
    if type(first_date) is not date:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "first_date")
    return schedule_from_json(template.schedule, first_date)


def apply_template(
    *, template_id, expected_revision, asset_ids, skipped, first_date=None, **context
):
    """Give each of these assets a published checklist of its own from the template, or none.

    ``skipped`` is {asset id: why} of the chosen assets that the preview left out. If either list
    is no longer what it was there, nothing is applied.
    """
    organization_id = str(context["organization_id"])

    def build(_actor):
        start, skip = _chosen(asset_ids, skipped)
        subjects = assets.asset_subjects(organization_id, [*start, *skip], lock=True)
        if len(subjects) != len(start) + len(skip):
            raise CommandRefused("ASSET_NOT_FOUND")
        template = _expected(organization_id, template_id, expected_revision)
        if not template.active:
            raise CommandRefused("CHECK_TEMPLATE_NOT_IN_USE")
        if left_out(organization_id, subjects) != skip:
            raise CommandRefused("TEMPLATE_ASSETS_CHANGED")
        schedule = schedule_for(template, first_date)
        zone = agency_zone(organization_id)
        started = {asset_id: new_id() for asset_id in start}

        def apply(receipt, actor):
            for asset_id, checklist_id in started.items():
                write_version(
                    asset_id=asset_id,
                    checklist_id=checklist_id,
                    version_id=new_id(),
                    revision=1,
                    effective_at=receipt.recorded_at,
                    items=template.items,
                    schedule=schedule,
                    zone=zone,
                    evidence=_evidence(receipt, actor),
                )

        named = {"template_id": str(template.template_key), "template_revision": template.revision}
        return Plan(
            response_body={"code": "APPLIED", **named, "checklists": started},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    **named,
                    "first_date": first_date.isoformat() if first_date else None,
                    "checklists": started,
                    "left_out": skip,
                },
            },
        )

    intent = {
        "template_id": template_id,
        "expected_revision": expected_revision,
        "asset_ids": asset_ids,
        "skipped": skipped,
        "first_date": str(first_date) if first_date else None,
    }
    result = _run("EQUIPMENT_CHECK_TEMPLATE_APPLY", intent, context, build)
    stop = monotonic() + OWED_SECONDS
    for asset_id in result.body["checklists"]:
        if monotonic() >= stop:
            break
        asset_schedule_changed(organization_id, asset_id)
    return result
