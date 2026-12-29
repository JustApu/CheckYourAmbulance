"""What the shared problem commands ask about an asset (SPEC EQC-11, MAZ-6, issue #836).

``cya.deficiencies.subjects`` reaches these through the ASSET_PROBLEMS registry.
"""

from cya.accounts.models import User
from cya.equipment_maintenance.models import (
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
)
from cya.maintenance import assets
from cya.maintenance.access import group_holders
from cya.maintenance.check_policy import check_access as access
from cya.notifications.recipients import notify
from cya.routing.modules import EQUIPMENT_MAINTENANCE

STATUS_CHANGED = "equipment_asset.status_changed"
# Those of its problems, and of the asset itself.
NOTICE_EVENTS = ("equipment_problem.", "equipment_asset.")


def link(deficiency_id):
    return f"/equipment-maintenance/problems/{deficiency_id}/"


def shown(organization_id, *, asset_id=None, problem_ids=None):
    """An asset's open problems, or those with these ids; the caller checked who asks."""
    from cya.vehicle_checks.facade import asset_problem_summaries

    return asset_problem_summaries(organization_id, asset_id=asset_id, problem_ids=problem_ids)


def people(organization_id):
    """{kind: ids} of who a notice may go to; see cya.deficiencies.subjects.notice_people."""
    found = {"SEES": set(), "SUPERVISORS": set(), "ADMINISTRATORS": set()}
    for user in (
        User.objects.filter(organization_id=organization_id, active=True)
        .select_related("organization")
        .order_by("pk")
    ):
        may = access(user).may
        for kind, action in (
            ("SEES", "see_equipment_checks"),
            ("SUPERVISORS", "assign_deficiency_deadline"),
            ("ADMINISTRATORS", "explicit_deficiency_close"),
        ):
            if may(action):
                found[kind].add(str(user.pk))
    return found


def status_changed(receipt, asset_id, status, event_id):
    """Tell that a person put the asset out of service or back in service (NOT-9, EQC-12)."""
    from cya.live_updates.publish import publish_asset_update

    notify(
        receipt,
        event_type=STATUS_CHANGED,
        source_event_type="property_asset_event",
        source_event_id=event_id,
        deep_link=f"/equipment-maintenance/assets/{asset_id}/",
        payload={"asset_id": str(asset_id), "status": status},
        actor_user_id=receipt.actor_user_id,
        allowed=people(str(receipt.organization_id)),
    )
    publish_asset_update(
        organization_id=str(receipt.organization_id),
        asset_id=str(asset_id),
        event_id=str(event_id),
        kind="status.changed",
    )


def assignees(organization_id):
    """[(user id, name)] of who may be assigned an asset's problem (MAZ-6)."""
    holders = group_holders(organization_id, EQUIPMENT_MAINTENANCE, "check_equipment")
    return [(str(user.pk), user.display_name) for user in holders]


def item_names(organization_id, asset_id):
    """The asset's item names: by (version id, item id) as a record pins them, and by item id the
    newest name, for a choice made now."""
    revisions = dict(
        EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            checklist_id__in=EquipmentChecklistVersionItem.objects.filter(
                organization_id=organization_id, asset_id=asset_id
            ).values("checklist_id"),
        ).values_list("pk", "effective_at")
    )
    found = {}
    rows = EquipmentChecklistVersionItem.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    ).values_list("version_id", "item_id", "name")
    for version_id, item_id, name in sorted(rows, key=lambda row: revisions[row[0]]):
        found[(str(version_id), str(item_id))] = name
        found[str(item_id)] = name
    return found


def notices_visible(rows, user):
    """{row id: whether the person may still be told}: what they may see can have changed."""
    if not rows:
        return {}
    visible = user.active and access(user).may("see_equipment_checks")
    return {row.pk: visible for row in rows}


def lock(organization_id, asset_id):
    """Lock the asset and then its open checklist: is the asset in use? None if it is unknown.

    Retiring the asset, publishing a version and ending the checklist take the same asset lock.
    """
    rows = assets.asset_subjects(organization_id, [asset_id], lock=True)
    if not rows:
        return None
    list(
        EquipmentChecklistOpen.objects.select_for_update()
        .filter(organization_id=organization_id, asset_id=asset_id)
        .values_list("pk", flat=True)
    )
    return rows[0].active


def checklist(organization_id, asset_id, now):
    """(checklist id, version id) in force for an asset in use, or None."""
    rows = assets.asset_subjects(organization_id, [asset_id])
    if not rows or not rows[0].active:
        return None
    checklist_id = (
        EquipmentChecklistOpen.objects.filter(organization_id=organization_id, asset_id=asset_id)
        .values_list("checklist_id", flat=True)
        .first()
    )
    if checklist_id is None:
        return None
    version_id = (
        EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            checklist_id=checklist_id,
            effective_at__lte=now,
            pk__in=EquipmentChecklistVersionPublication.objects.filter(
                organization_id=organization_id, checklist_id=checklist_id
            ).values("version_id"),
        )
        .order_by("-effective_at", "-revision")
        .values_list("pk", flat=True)
        .first()
    )
    return None if version_id is None else (str(checklist_id), str(version_id))


def pinned_item(organization_id, version_id, item_id):
    return EquipmentChecklistVersionItem.objects.filter(
        organization_id=organization_id, version_id=version_id, item_id=item_id
    ).first()


def pinned_items(organization_id, version_id):
    """The ids of the items of that version, in its order."""
    rows = EquipmentChecklistVersionItem.objects.filter(
        organization_id=organization_id, version_id=version_id
    ).order_by("position")
    return [str(item_id) for item_id in rows.values_list("item_id", flat=True)]


def items(organization_id, asset_id, now):
    """{item id: version id} an asset can be checked for now; nothing for a retired asset."""
    held = checklist(organization_id, asset_id, now)
    if held is None:
        return {}
    version_id = held[1]
    return {
        str(item_id): version_id
        for item_id in EquipmentChecklistVersionItem.objects.filter(
            organization_id=organization_id, version_id=version_id
        ).values_list("item_id", flat=True)
    }
