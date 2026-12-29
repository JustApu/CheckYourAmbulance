"""Notifications caused by deficiency events (SPEC 13 NOT-3, 8.7, AC-17; issue 14).

Every writer of a deficiency event that SPEC names as a notification calls notify_event(receipt,
event) from its Plan.apply, after the event and the projection are written. The notification event
and its recipients come from cya.notifications.recipients (documented defaults plus administrator
overrides); this module only says who "assignee", "reporter" and "requester" are for the event:

- assignee: the deficiency's assignee after the event (for ASSIGNED, the new assignee);
- reporter: the user who reported the deficiency;
- requester: for EXTENSION_DECIDED, the author of the request it decides.

A problem about an asset has notification events of its own, which belong to Equipment maintenance
(NOT-9, issue #836): an agency may have that module without Vehicle checks. Its supervisors are the
people with *manage checks*, a vehicle's crew is never told, and no one is told who may not see it.

The intent commits or rolls back with the event. A deficiency event type not listed here notifies
nobody. Overdue deadlines have no event; cya.deficiencies.overdue evaluates them on a schedule.
"""

from cya.deficiencies import subjects
from cya.deficiencies.models import Deficiency, DeficiencyEvent, DeficiencyProjection
from cya.notifications.recipients import notify

# deficiency_event.event_type -> notification event type (default_recipients.json)
EVENT_NOTICES = {
    # SPEC 15.4 ASG-7 (issue #202): a report tells the vehicle's current crew and supervisors.
    "REPORTED": "deficiency.reported",
    "ASSIGNED": "deficiency.assigned",
    "VERIFICATION_ADDED": "deficiency.reopened_verification_added",
    "VERIFICATION_REOPENED": "deficiency.reopened_verification_invalidated",
    "ADMINISTRATOR_REOPENED": "deficiency.reopened_by_administrator",
    "REOPENED": "deficiency.reopened_reported_in_error",
    "CORRECTION_NOTICE": "deficiency.correction_notice",
    "EXTENSION_REQUESTED": "deficiency.extension_requested",
    "EXTENSION_DECIDED": "deficiency.extension_decided",
    "ADMINISTRATOR_CLOSED": "deficiency.administrator_closed",
}
# The same for a problem about an asset. An event that only a check can cause is added with checks
# of assets (issue #837).
ASSET_EVENT_NOTICES = {
    "REPORTED": "equipment_problem.reported",
    "ASSIGNED": "equipment_problem.assigned",
    "ADMINISTRATOR_REOPENED": "equipment_problem.reopened_by_administrator",
    "EXTENSION_REQUESTED": "equipment_problem.extension_requested",
    "EXTENSION_DECIDED": "equipment_problem.extension_decided",
    "ADMINISTRATOR_CLOSED": "equipment_problem.administrator_closed",
}
SOURCE = "deficiency_event"


def deficiency_link(deficiency_id):
    return f"/problems/{deficiency_id}/"


def people(organization_id, deficiency_id):
    """(assignee, reporter, vehicle, asset) of a problem, under its lock; one of the last is None."""
    deficiency = Deficiency.all_subjects.only("reporter_id", "vehicle_id", "asset_id").get(
        organization_id=organization_id, pk=deficiency_id
    )
    assignee = (
        DeficiencyProjection.all_subjects.filter(
            organization_id=organization_id, deficiency_id=deficiency_id
        )
        .values_list("assignee_id", flat=True)
        .first()
    )
    return assignee, deficiency.reporter_id, deficiency.vehicle_id, deficiency.asset_id


def subject_of_notice(organization_id, deficiency_id, vehicle_id, asset_id):
    """The arguments of notify() that depend on what the problem is about, and its payload ids."""
    if asset_id is None:
        return (
            {"deep_link": deficiency_link(deficiency_id), "crew_vehicle_id": vehicle_id},
            {"vehicle_id": str(vehicle_id)},
        )
    return (
        {
            "deep_link": subjects.problem_link(deficiency_id),
            "allowed": subjects.notice_people(organization_id),
        },
        {"asset_id": str(asset_id)},
    )


def notify_event(receipt, event):
    """Enqueue the notification an event of this type causes, if any; returns the rows."""
    if event.event_type not in EVENT_NOTICES:
        return []
    organization_id = str(event.organization_id)
    deficiency_id = str(event.deficiency_id)
    assignee, reporter, vehicle, asset = people(organization_id, deficiency_id)
    names = EVENT_NOTICES if asset is None else ASSET_EVENT_NOTICES
    notification = names.get(event.event_type)
    if notification is None:
        return []
    requester = None
    if event.event_type == "EXTENSION_DECIDED":
        requester = (
            DeficiencyEvent.objects.filter(
                organization_id=organization_id, pk=event.request_event_id
            )
            .values_list("actor_user_id", flat=True)
            .first()
        )
    subject, subject_ids = subject_of_notice(organization_id, deficiency_id, vehicle, asset)
    payload = {
        "deficiency_id": deficiency_id,
        **subject_ids,
        "event": event.event_type,
        "status": event.to_status,
        "decision": event.decision,
    }
    payload = {key: value for key, value in payload.items() if value}
    return notify(
        receipt,
        event_type=notification,
        source_event_type=SOURCE,
        source_event_id=event.pk,
        payload=payload,
        actor_user_id=receipt.actor_user_id,
        assignee_id=assignee,
        reporter_id=reporter,
        requester_id=requester,
        **subject,
    )
