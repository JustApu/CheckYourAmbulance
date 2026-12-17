"""Property incidents (SPEC 10.13 PROP-12, OQ-110; issue #617 part A).

**Reporting.** An incident is a loss, damage or malfunction report about an individually tracked
asset, or a loss or damage report about a returnable quantity assignment. It names its subject
by the asset (``asset_id``) or by an open assignment (``assignment_id``; for an asset's
assignment, the incident names both). A recipient may report on their own open assignments,
permanent issues included, with no Inventory permission: the assignment's recipient record is
linked to them. Anyone else needs ``property`` at the subject's home location: the asset's home,
or the quantity's source location (IAZ-2). A retired or written-off asset takes no new incident
(``ASSET_CLOSED``). The reporter may record the condition they saw, one of the agency's active
values; it stays on the incident and changes nothing else. Reporting changes no status, custody,
condition or assignment.

**Resolving.** Resolving needs ``property`` at the subject's home location and gives exactly one
outcome, once:

- ``AVAILABLE``: the asset is in service;
- ``UNAVAILABLE``: it is out of service;
- ``RECOVERED``: after a loss, the asset is found, with the availability chosen
  (``recovered_status``);
- ``RETIRED`` or ``WRITTEN_OFF``: the asset is closed (``property.CLOSED_STATUSES``);
- ``RECORDED``: nothing changes.

Retired, written off and recorded need a reason. Recorded is the only outcome for a quantity
assignment, a permanently issued asset or an asset that is already closed. A resolution never
returns or ends an assignment, and never writes off a quantity (OQ-110).

Each write runs under the agency row lock. The report inserts the incident, then its REPORTED
event; the resolution appends its RESOLVED event, updates the incident to match, then, when the
outcome changes the asset's status, appends the asset's STATUS_CHANGED event with the reason.
The database repeats these rules (migration 0055).
"""

from django.db.models import Q

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandRefused, Plan, run_command
from cya.inventory import conditions
from cya.inventory import property as assets
from cya.inventory.assignment import is_closed, latest_event
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    MAX_INCIDENT_DESCRIPTION,
    MAX_INCIDENT_REASON,
    PROPERTY_INCIDENT_KINDS,
    PROPERTY_INCIDENT_OUTCOMES,
    PROPERTY_INCIDENT_QUANTITY_KINDS,
    PROPERTY_INCIDENT_REASON_OUTCOMES,
    PropertyAssignment,
    PropertyIncident,
    PropertyIncidentEvent,
    Recipient,
)

REPORT = "PROPERTY_INCIDENT_REPORT"
RESOLVE = "PROPERTY_INCIDENT_RESOLVE"
COMMAND_TYPES = (REPORT, RESOLVE)
TARGET = "PROPERTY_INCIDENT"
# The asset status each outcome sets; RECOVERED sets the recovered status and RECORDED none.
OUTCOME_STATUS = {
    "AVAILABLE": "IN_SERVICE",
    "UNAVAILABLE": "OUT_OF_SERVICE",
    "RETIRED": "RETIRED",
    "WRITTEN_OFF": "WRITTEN_OFF",
}
RECOVERED_STATUSES = ("IN_SERVICE", "OUT_OF_SERVICE")


def _id(value, code):
    if value is None:
        return None
    if not isinstance(value, str):
        raise CommandRefused(code)
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(code) from None


def _description(value):
    if not isinstance(value, str) or len(value) > MAX_INCIDENT_DESCRIPTION:
        raise CommandRefused("INVALID_DESCRIPTION")
    value = value.strip()
    if not value or "\x00" in value:
        raise CommandRefused("DESCRIPTION_REQUIRED" if not value else "INVALID_DESCRIPTION")
    return value


def _reason(value):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > MAX_INCIDENT_REASON or "\x00" in value:
        raise CommandRefused("INVALID_REASON")
    return value.strip()


def snapshot(row):
    """The incident as its event leaves it (AUD-1): these ten keys, equal to the row."""

    def text(value):
        return None if value is None else str(value)

    return {
        "asset_id": text(row.asset_id),
        "assignment_id": text(row.assignment_id),
        "kind": row.kind,
        "description": row.description,
        "reported_condition_id": text(row.reported_condition_id),
        "status": row.status,
        "outcome": row.outcome,
        "recovered_status": row.recovered_status,
        "resolution_reason": row.resolution_reason,
        "revision": row.revision,
    }


def _event(receipt, actor, row, event_type, sequence):
    return PropertyIncidentEvent.objects.create(
        organization_id=row.organization_id,
        incident=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=sequence,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def _plan(incident_id, asset_id, apply, values):
    # The database reads these: the incident and its events name the incident, and an asset's
    # status event names the asset (cya_property_asset_evt_bi).
    body = {"incident_id": incident_id}
    if asset_id is not None:
        body["asset_id"] = asset_id
    return Plan(
        response_body=body,
        apply=apply,
        target_type=TARGET,
        target_id=incident_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def home_of(*, asset=None, assignment=None):
    """Where the ``property`` grant for a subject is read (IAZ-2): the asset's home, or the
    quantity's source location."""
    if asset is not None:
        return asset.home_location_id
    if assignment.asset_id is not None:
        return assignment.asset.home_location_id
    return assignment.home_location_id


def is_own(user, assignment):
    """Whether ``assignment`` is to a recipient record linked to ``user`` (PROP-5)."""
    return (
        assignment is not None
        and assignment.recipient_id is not None
        and Recipient.objects.filter(
            organization_id=user.organization_id, pk=assignment.recipient_id, user=user
        ).exists()
    )


def _subject(org_id, asset_id, assignment_id, *, lock=False):
    """``(asset, assignment)`` for a report; the assignment must be open."""
    assignment = None
    if assignment_id is not None:
        rows = PropertyAssignment.objects.filter(organization_id=org_id, pk=assignment_id)
        assignment = (rows.select_for_update() if lock else rows).select_related("asset").first()
        if assignment is None:
            raise CommandRefused("ASSIGNMENT_NOT_FOUND")
        if is_closed(latest_event(assignment)):
            raise CommandRefused("ASSIGNMENT_RETURNED")
        asset_id = assignment.asset_id
    asset = assets._asset(org_id, asset_id, lock=lock) if asset_id is not None else None
    return asset, assignment


def _may_report(actor, asset, assignment):
    if is_own(actor.user, assignment):
        return
    assets._require(actor, "property", home_of(asset=asset, assignment=assignment))


def report_incident(
    *, kind, description, asset_id=None, assignment_id=None, condition_id=None, **context
):
    """Report a loss, damage or malfunction (PROP-12). Name the subject by ``asset_id`` or by an
    open ``assignment_id``, never both. ``condition_id`` is the condition the reporter saw, one
    of the agency's active values, or None."""
    org_id = context["organization_id"]
    incident_id = new_id()
    request = {
        "kind": kind,
        "description": description,
        "asset_id": asset_id,
        "assignment_id": assignment_id,
        "condition_id": condition_id,
    }
    holder = {}

    def build(actor):
        chosen_asset = _id(asset_id, "ASSET_NOT_FOUND")
        chosen_assignment = _id(assignment_id, "ASSIGNMENT_NOT_FOUND")
        if (chosen_asset is None) == (chosen_assignment is None):
            raise CommandRefused("INVALID_SUBJECT")
        if kind not in PROPERTY_INCIDENT_KINDS:
            raise CommandRefused("INVALID_KIND")
        text = _description(description)
        _id(condition_id, "INVALID_CONDITION")
        asset, assignment = _subject(org_id, chosen_asset, chosen_assignment)
        _may_report(actor, asset, assignment)
        holder["asset_id"] = str(asset.pk) if asset is not None else None

        def apply(receipt, current):
            assets._lock(org_id)
            asset, assignment = _subject(org_id, chosen_asset, chosen_assignment, lock=True)
            # The lock is taken after authorization; authorize again on the locked rows.
            _may_report(current, asset, assignment)
            if asset is None and kind not in PROPERTY_INCIDENT_QUANTITY_KINDS:
                # A quantity is lost or damaged; a malfunction is an asset's (OQ-110).
                raise CommandRefused("INVALID_KIND")
            if asset is not None and asset.status in assets.CLOSED_STATUSES:
                raise CommandRefused("ASSET_CLOSED")
            condition = conditions.chosen_condition(org_id, condition_id)
            if condition is not None and asset is None:
                # A condition value is recorded of an asset only (PROP-12).
                raise CommandRefused("INVALID_SUBJECT")
            row = PropertyIncident.objects.create(
                id=incident_id,
                organization_id=org_id,
                asset=asset,
                assignment=assignment,
                kind=kind,
                description=text,
                reported_condition=condition,
                reported_by=current.user,
                reported_at=receipt.recorded_at,
            )
            history = _event(receipt, current, row, "REPORTED", 1)
            # IRP-1 (issue #602): in the reporting command's transaction.
            from cya.inventory import notices

            notices.incident(receipt, row, history, event="inventory.incident_reported")

        return _plan(incident_id, holder["asset_id"], apply, {"kind": kind, "reported": True})

    return _run(context, REPORT, request, build)


def _incident(org_id, incident_id, *, lock=False):
    rows = PropertyIncident.objects.filter(organization_id=org_id, pk=incident_id)
    row = (
        (rows.select_for_update() if lock else rows)
        .select_related("asset", "assignment__asset")
        .first()
    )
    if row is None:
        raise CommandRefused("INCIDENT_NOT_FOUND")
    return row


def _subject_home(row):
    if row.asset_id is not None:
        return row.asset.home_location_id
    return row.assignment.home_location_id


def outcomes_for(row, asset=None):
    """The outcomes an open incident may be resolved with (OQ-110)."""
    asset = asset if asset is not None else row.asset
    if asset is None or asset.status not in RECOVERED_STATUSES:
        # A quantity assignment, a permanent issue or a closed asset: recorded only.
        return ("RECORDED",)
    return tuple(
        outcome
        for outcome in PROPERTY_INCIDENT_OUTCOMES
        if outcome != "RECOVERED" or row.kind == "LOSS"
    )


def resolve_incident(
    *, incident_id, revision, outcome, reason="", recovered_status=None, **context
):
    """Resolve an open incident with one outcome (PROP-12, OQ-110). ``revision`` is the
    incident's (1 while open). ``recovered_status`` is for RECOVERED only."""
    canonical_id(incident_id)
    org_id = context["organization_id"]
    request = {
        "incident_id": incident_id,
        "revision": revision,
        "outcome": outcome,
        "reason": reason,
        "recovered_status": recovered_status,
    }
    holder = {}

    def check(actor, row):
        assets._require(actor, "property", _subject_home(row))

    def build(actor):
        expected = assets._revision(revision)
        if outcome not in PROPERTY_INCIDENT_OUTCOMES:
            raise CommandRefused("INVALID_OUTCOME")
        text = _reason(reason)
        if outcome in PROPERTY_INCIDENT_REASON_OUTCOMES and not text:
            raise CommandRefused("REASON_REQUIRED")
        if outcome == "RECOVERED":
            if recovered_status not in RECOVERED_STATUSES:
                raise CommandRefused("INVALID_RECOVERED_STATUS")
        elif recovered_status is not None:
            raise CommandRefused("INVALID_RECOVERED_STATUS")
        row = _incident(org_id, incident_id)
        holder["asset_id"] = str(row.asset_id) if row.asset_id is not None else None
        check(actor, row)

        def apply(receipt, current):
            assets._lock(org_id)
            row = _incident(org_id, incident_id, lock=True)
            check(current, row)
            if row.status != "OPEN":
                raise CommandRefused("INCIDENT_RESOLVED")
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            asset = None
            if row.asset_id is not None:
                asset = assets._asset(org_id, row.asset_id, lock=True)
            if outcome == "RECOVERED" and row.kind != "LOSS":
                raise CommandRefused("RECOVERY_NEEDS_LOSS")
            if outcome not in outcomes_for(row, asset):
                raise CommandRefused("OUTCOME_NOT_ALLOWED")
            row.status = "RESOLVED"
            row.outcome = outcome
            row.recovered_status = recovered_status
            row.resolution_reason = text
            row.resolved_by = current.user
            row.resolved_at = receipt.recorded_at
            row.revision += 1
            # The event comes first; the database lets the incident change only to it.
            history = _event(receipt, current, row, "RESOLVED", 2)
            row.save(
                update_fields=[
                    "status",
                    "outcome",
                    "recovered_status",
                    "resolution_reason",
                    "resolved_by",
                    "resolved_at",
                    "revision",
                ]
            )
            status = recovered_status if outcome == "RECOVERED" else OUTCOME_STATUS.get(outcome)
            if asset is not None and status is not None and asset.status != status:
                asset.status = status
                assets._save(receipt, current, asset, ["status"], "STATUS_CHANGED", text)
            from cya.inventory import notices

            notices.incident(receipt, row, history, event="inventory.incident_resolved")

        return _plan(
            incident_id,
            holder["asset_id"],
            apply,
            {"outcome": outcome, "resolved": True},
        )

    return _run(context, RESOLVE, request, build)


# Reading --------------------------------------------------------------------------------------


def managed_incidents(user, access):
    """Incidents whose subject's home grants ``user`` property (IAZ-2, IAZ-5): an asset's home,
    or a quantity assignment's source location; others are absent."""
    homes = access.locations("property")
    return PropertyIncident.objects.filter(organization_id=user.organization_id).filter(
        Q(asset__home_location_id__in=homes)
        | Q(asset__isnull=True, assignment__home_location_id__in=homes)
    )


def own_incidents(user):
    """Incidents the user reported, or about an assignment to a recipient record linked to
    them (PROP-5)."""
    return PropertyIncident.objects.filter(organization_id=user.organization_id).filter(
        Q(reported_by=user) | Q(assignment__recipient__user=user)
    )


def may_view(user, access, row):
    """Whether ``user`` may see the incident: property at its subject's home, or it is about
    their own assignment, or they reported it."""
    if access is not None and access.allows("property", _subject_home(row)):
        return True
    return row.reported_by_id == user.pk or is_own(user, row.assignment)


def may_resolve(access, row):
    return access is not None and access.allows("property", _subject_home(row))
