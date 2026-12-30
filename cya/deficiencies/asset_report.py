"""Report a problem about an asset (SPEC EQC-11, issue #836).

The record, its first event and its notices are those of ``commands.report_deficiency``. The
subject is an asset, with or without a checklist, and the policy is that of Equipment maintenance.
"""

from django.utils import timezone

from cya.accounts.models import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import CommandDenied, Plan, run_command
from cya.deficiencies import service, subjects
from cya.deficiencies.commands import (
    ASSIGN_ACTION,
    LINK_ACTION,
    REPORT_ACTION,
    REPORT_COMMAND_TYPE,
    _authorizer,
    _operation_id,
    _related_ids,
)
from cya.deficiencies.service import AssetScopeRow, DeficiencyError

MAX_NAMED_ITEMS = 200


def _named_items(value):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_NAMED_ITEMS:
        raise service.malformed("item_ids", f"item_ids is a list of at most {MAX_NAMED_ITEMS} ids")
    items = [service.canonical(item, "item_ids") for item in value]
    if len(set(items)) != len(items):
        raise service.malformed("item_ids", "item_ids must not repeat")
    return items


def report_asset_problem(
    *,
    asset_id,
    item_id=None,
    item_ids=None,
    category_id,
    severity,
    summary,
    description,
    related_deficiency_ids=None,
    assignee_id=None,
    deadline=None,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """Report a problem about an asset, or about one item of its checklist (item_id).

    For a problem about the whole asset, item_ids names the items it affects; there may be none,
    and an asset without a checklist has none to name. A named item must be on the checklist
    version in force. An assignment or a deadline needs *manage checks*. Idempotent on
    operation_id.
    """
    for value in (organization_id, actor_id):
        canonical_id(value)
    _operation_id(operation_id)
    asset_id = service.canonical(asset_id, "asset_id")
    if item_id is not None:
        item_id = service.canonical(item_id, "item_id")
    named = _named_items(item_ids)
    if item_id is not None and named:
        raise service.malformed("item_ids", "a problem about one item names no other items")
    fields = service.report_fields(
        {
            "category_id": category_id,
            "severity": severity,
            "summary": summary,
            "description": description,
        },
        "$",
    )
    related = _related_ids(related_deficiency_ids)
    if assignee_id is not None:
        assignee_id = service.canonical(assignee_id, "assignee_id")
    deadline = service.instant(deadline, "deadline")
    request = {
        "asset_id": asset_id,
        "item_id": item_id,
        "item_ids": named,
        "category_id": category_id,
        "severity": severity,
        "summary": summary,
        "description": description,
        "related_deficiency_ids": related,
        "assignee_id": assignee_id,
        "deadline": deadline.isoformat() if deadline else None,
    }
    of_vehicles = any(subjects.asset_of(organization_id, other) is None for other in related)

    def build(actor):
        in_use = subjects.lock_asset(organization_id, asset_id)
        if in_use is None:
            raise DeficiencyError("NOT_FOUND", "asset was not found", status=404, path="asset_id")
        if not in_use:
            raise DeficiencyError("ASSET_RETIRED", "the asset is retired", path="asset_id")
        service.lock_deficiencies(organization_id, related, all_subjects=True)
        now = timezone.now()
        category = service.resolve_category(organization_id, fields["category_id"], now)
        level = service.resolve_severity_level(
            organization_id, fields["severity"], now, path="severity"
        )
        if (assignee_id is not None or deadline is not None) and not subjects.asset_access(
            actor.user
        ).may(ASSIGN_ACTION):
            raise CommandDenied(actor)
        if deadline is not None and deadline <= now:
            raise DeficiencyError(
                "INVALID_DEADLINE", "the deadline must be in the future", path="deadline"
            )
        held = subjects.items_in_force(organization_id, asset_id, now)
        affected = []
        for wanted in [item_id] if item_id is not None else named:
            if wanted not in held:
                raise DeficiencyError(
                    "ITEM_NOT_IN_CHECKLIST",
                    "the item is not on the asset's current checklist",
                    path="item_id" if item_id is not None else "item_ids",
                )
            affected.append(AssetScopeRow(wanted, asset_id, held[wanted]))
        deficiency_id, event_id = new_id(), new_id()
        link_ids = [new_id() for _ in related]

        def apply(receipt, current):
            service.insert_deficiency(
                receipt,
                current,
                organization_id=organization_id,
                deficiency_id=deficiency_id,
                event_id=event_id,
                operation_id=operation_id,
                vehicle_id=None,
                category=category,
                severity=level,
                fields=fields,
                affected=affected,
                asset_id=asset_id,
                asset_item=affected[0] if item_id is not None else None,
                assignee_id=assignee_id,
                deadline=deadline,
            )
            for link_id, other in zip(link_ids, related, strict=True):
                service.insert_link(
                    receipt,
                    current,
                    organization_id=organization_id,
                    first_id=deficiency_id,
                    second_id=other,
                    link_type="ADD",
                    link_id=link_id,
                )
            from cya.live_updates.publish import publish_asset_update

            publish_asset_update(
                organization_id=organization_id,
                asset_id=asset_id,
                event_id=event_id,
                kind="problem.changed",
            )

        return Plan(
            response_body={
                "code": "DEFICIENCY_REPORTED",
                "deficiency_id": deficiency_id,
                "creation_event_id": event_id,
                "related_link_event_ids": link_ids,
            },
            apply=apply,
            response_status=201,
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "deficiency_id": deficiency_id,
                    "asset_id": asset_id,
                    "category_version_id": category.pk,
                    "severity_version_id": level.pk,
                    "affected_item_count": len(affected),
                    "related_deficiency_ids": related,
                },
            },
            recorded_at=now,
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=REPORT_COMMAND_TYPE,
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(
            organization_id,
            actor_id,
            REPORT_ACTION,
            *((LINK_ACTION,) if related else ()),
            assignee_id=assignee_id,
            asset_id=asset_id,
            vehicle_actions=(LINK_ACTION,) if of_vehicles else (),
        ),
        prepare=subjects.owned(build, asset_id),
    )
