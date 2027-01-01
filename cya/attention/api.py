"""HTTP endpoints for the checklist views and the view preference (issue 83 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/83), SPEC 6.5).

GET  /api/v1/vehicles/{id}/checklist        rows, attention, known deficiencies, vehicle status;
                                            ?session_id= lists that session's pinned version
                                            (participants only, CHK-4);
                                            ?paper_entry_batch_id= the version printed on
                                            the user's own batch (SPEC 8.0.0 LATE-4)
GET  /api/v1/me/view-preferences            the signed-in user's saved view and filter
POST /api/v1/me/view-preferences            save them (audited, idempotent on operation_id)

Authenticated same-origin JSON like the other endpoints. The checklist uses the user's saved view
and filter unless the query string names them, so every device shows the same default. Reads need
only a signed-in active user of the organization; a vehicle of another organization is 404.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import require_http_methods

from cya.attention import preferences
from cya.attention.checklist import ChecklistQueryError, vehicle_checklist
from cya.authorization.backend import canonical_id
from cya.checks.api import Rejected, _reply
from cya.checks.models import CheckRecord
from cya.deficiencies.api import _json_body, _run, _stamp
from cya.inspections.models import InspectionSession, SessionParticipant
from cya.routing.modules import VEHICLE_CHECKLIST, require_module
from tools.command_identity import human_operation_id

logger = logging.getLogger(__name__)

PREFERENCE_FIELDS = frozenset({"operation_id", "preferred_view", "needs_attention_only"})
CHECKLIST_QUERY = frozenset(
    {
        "view",
        "needs_attention_only",
        "checklist_version_id",
        "session_id",
        "item_ids",
        "paper_entry_batch_id",
    }
)
# Each names the version the rows come from; at most one may be given.
PINNING_QUERY = ("session_id", "checklist_version_id", "paper_entry_batch_id")


def _stamped(value):
    return None if value is None else _stamp(value)


def _paper_source(found):
    if found is None:
        return None
    return {**found, "entered_at": _stamp(found["entered_at"])}


def _date_in_use(found):
    if found is None:
        return None
    return {
        **found,
        "expires_on": found["expires_on"].isoformat(),
        "read_at": _stamp(found["read_at"]),
    }


def checklist_row(row, authors, paper=None):
    """The wire shape of one checklist row; shared by the checklist and workflow readers.

    paper is check_paper_sources' answer for the rows' newest checks (None reads as none):
    latest_check_paper names the performers and entry actor when the newest check is a paper
    check (SPEC 8.0.0 LATE-5: it stays marked Paper entry with both times and performers).
    """
    return {
        "item_id": row.item_id,
        "item_label": row.item_label,
        "kit_id": row.kit_id,
        "kit_requirement_id": row.kit_requirement_id,
        "kit_presence": row.kit_presence,
        "item_requirement_id": row.item_requirement_id,
        "kit_label": row.kit_label,
        "definition_id": row.definition_id,
        "kind": row.kind,
        "instructions": row.instructions,
        "compartment_id": row.compartment_id,
        "compartment_label": row.compartment_label,
        "system_id": row.system_id,
        "system_label": row.system_label,
        "not_placed": row.not_placed,
        "display_order": row.display_order,
        "obligation_state": row.obligation_state,
        "obligation_outcome": row.obligation_outcome,
        "obligation_completed_at": _stamped(row.obligation_completed_at),
        "due_at": _stamped(row.due_at),
        "item_attention": row.attention.state,
        "attention_check_id": row.attention.check_id,
        "attention_check_outcome": row.attention.check_outcome,
        "latest_check_id": row.latest_check_id,
        "latest_check_outcome": row.latest_check_outcome,
        "latest_check_at": _stamped(row.latest_check_at),
        "latest_check_by": authors,
        "needs_action": row.needs_action,
        "deficiencies": [{**d, "reported_at": _stamp(d["reported_at"])} for d in row.deficiencies],
        "checklist_version_id": row.checklist_version_id,
        "expected_quantity": row.expected_quantity,
        "unit": row.unit,
        "allowed_outcomes": list(row.allowed_outcomes),
        "latest_check_paper": _paper_source((paper or {}).get(row.latest_check_id)),
        "paper_entry_check": (
            {"check_id": row.paper_entry_check_id, "outcome": row.paper_entry_check_outcome}
            if row.paper_entry_check_id
            else None
        ),
        "expiration_tracked": row.expiration_tracked,
        "date_in_use": _date_in_use(row.date_in_use),
        "measurement_rules": row.measurement_rules,
    }


def paper_sources(organization, rows):
    """check_paper_sources for each row's newest effective check (one or two reads)."""
    from cya.paper.readers import check_paper_sources

    return check_paper_sources(organization, [row.latest_check_id for row in rows])


def check_authors(organization, rows):
    """check id -> author display name for each row's newest effective check.

    The name is what the conflict warning already shows every signed-in crew member (CON-3).
    """
    ids = {row.latest_check_id for row in rows if row.latest_check_id}
    if not ids:
        return {}
    found = CheckRecord.objects.filter(organization_id=organization, pk__in=ids).select_related(
        "actor_user"
    )
    return {str(c.pk): c.actor_user.display_name for c in found}


def _session(organization, vehicle, user, session_id):
    """The session whose pinned version lists the rows (CHK-4), or None for the vehicle's own.

    Only a recorded participant of a session on this vehicle gets it; any other session, real or
    not, answers 404 alike, so nothing reveals whether it exists (as the session page does).
    """
    if session_id is None:
        return None
    try:
        session_id = canonical_id(session_id)
    except (ValueError, TypeError, AttributeError):
        raise Rejected(400, "MALFORMED_REQUEST", [("session_id", "INVALID")]) from None
    found = (
        InspectionSession.objects.select_related("checklist_version")
        .filter(organization_id=organization, vehicle_id=vehicle, pk=session_id)
        .first()
    )
    if found is None or not SessionParticipant.objects.filter(session=found, user=user).exists():
        raise Rejected(404, "NOT_FOUND")
    return found


def _paper_batch(organization, vehicle, user, batch_id):
    """The user's own paper-entry batch on this vehicle (SPEC 8.0.0 LATE-4), or None.

    Only its entry actor adds records to a batch (Part B2), so only they read its sheet's rows.
    Another user's batch, another vehicle's or another organization's answers 404 like one
    that does not exist.
    """
    if batch_id is None:
        return None
    from cya.paper.readers import own_batch, parse_batch_id

    canonical = parse_batch_id(batch_id)
    if canonical is None:
        raise Rejected(400, "MALFORMED_REQUEST", [("paper_entry_batch_id", "INVALID")])
    found = own_batch(user, canonical, vehicle_id=vehicle)
    if found is None or str(found.organization_id) != organization:
        raise Rejected(404, "NOT_FOUND")
    return found


def _flag(value):
    if value in ("true", "false"):
        return value == "true"
    raise Rejected(400, "MALFORMED_REQUEST", [("needs_attention_only", "INVALID")])


@never_cache
@gzip_page  # the largest response a phone waits for (issue #883)
@require_http_methods(["GET"])
@require_module(VEHICLE_CHECKLIST)
def checklist(request, vehicle_id):
    correlation_id = str(uuid.uuid4())
    user = request.cya_user
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    try:
        if set(request.GET) - CHECKLIST_QUERY:
            raise Rejected(400, "MALFORMED_REQUEST", [("$", "INVALID_FIELDS")])
        if sum(name in request.GET for name in PINNING_QUERY) > 1:
            # A session or a paper-entry batch pins its own version, so naming two conflicts;
            # refused before either is looked up, whether or not it exists.
            raise Rejected(400, "MALFORMED_REQUEST", [("$", "INVALID_FIELDS")])
        try:
            vehicle = canonical_id(vehicle_id)
        except ValueError:
            raise Rejected(404, "NOT_FOUND") from None
        organization = str(user.organization_id)
        saved = preferences.get_preferences(organization, user.pk)
        view = request.GET.get("view", saved["preferred_view"])
        only = (
            _flag(request.GET["needs_attention_only"])
            if "needs_attention_only" in request.GET
            else saved["needs_attention_only"]
        )
        result = vehicle_checklist(
            organization,
            vehicle,
            view=view,
            needs_attention_only=only,
            checklist_version_id=request.GET.get("checklist_version_id"),
            session=_session(organization, vehicle, user, request.GET.get("session_id")),
            # Issue #278: comma-separated item ids read only those rows, without group progress.
            item_ids=(request.GET["item_ids"].split(",") if "item_ids" in request.GET else None),
            paper_batch=_paper_batch(
                organization, vehicle, user, request.GET.get("paper_entry_batch_id")
            ),
        )
    except Rejected as error:
        return _reply(error.status, error.code, correlation_id, error.field_errors)
    except ChecklistQueryError as error:
        return _reply(error.status, error.code, correlation_id)
    except (DatabaseError, ValueError):
        logger.error("vehicle checklist unavailable")
        return _reply(503, "RETRY_LATER", correlation_id)
    status = result.vehicle_status
    authors = check_authors(organization, result.rows)
    paper = paper_sources(organization, result.rows)
    return JsonResponse(
        {
            "status": "OK",
            "correlation_id": correlation_id,
            "vehicle_id": result.vehicle_id,
            "as_of": _stamp(result.as_of),
            "view": result.view,
            "needs_attention_only": result.needs_attention_only,
            "vehicle_status": {**status, "since": _stamped(status["since"])},
            "group_progress": (
                None if result.group_progress is None else list(result.group_progress)
            ),
            "items": [
                checklist_row(row, authors.get(row.latest_check_id), paper) for row in result.rows
            ],
        }
    )


@never_cache
@require_http_methods(["GET", "POST"])
def view_preferences(request):
    if request.method == "GET":
        return _read_preferences(request)

    def call(user, correlation_id):
        body = _json_body(request, PREFERENCE_FIELDS)
        try:
            result = preferences.save_preferences(
                preferred_view=body["preferred_view"],
                needs_attention_only=body["needs_attention_only"],
                operation_id=_operation_id(body["operation_id"]),
                organization_id=str(user.organization_id),
                actor_id=str(user.pk),
                correlation_id=correlation_id,
                request_attempt_id=str(uuid.uuid4()),
            )
        except preferences.PreferenceError:
            raise Rejected(400, "MALFORMED_REQUEST", [("$", "INVALID_PREFERENCE")]) from None

        def acknowledge(stored):
            return {
                "preferred_view": stored.body["preferred_view"],
                "needs_attention_only": stored.body["needs_attention_only"],
            }

        return body["operation_id"], result, acknowledge

    return _run(request, "view preference", call)


def _operation_id(value):
    # The command layer requires a version 4 UUID; refuse anything else here as a 400.
    try:
        return str(human_operation_id(canonical_id(value)))
    except ValueError:
        raise Rejected(400, "MALFORMED_REQUEST", [("operation_id", "INVALID")]) from None


def _read_preferences(request):
    correlation_id = str(uuid.uuid4())
    user = request.cya_user
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    if request.GET:
        return _reply(400, "MALFORMED_REQUEST", correlation_id, [("$", "INVALID_FIELDS")])
    try:
        saved = preferences.get_preferences(str(user.organization_id), user.pk)
    except DatabaseError:
        logger.error("view preferences unavailable")
        return _reply(503, "RETRY_LATER", correlation_id)
    return JsonResponse({"status": "OK", "correlation_id": correlation_id, **saved})
