"""Fleet readiness endpoint and screen for Supervisors and Administrators (issue 17).

GET /api/v1/fleet-readiness[?as_of=]   the picture as JSON
GET /fleet/readiness/[?as_of=]         the screen
GET /fleet/readiness/panel/            the screen's live part, which the open page re-reads

Read-only. Crew and Supply Officers are refused server-side (403; the screen audits the refusal
like any refused section). as_of answers for a past instant (AC-27); without it the answer is
for now and the screen stays live.
"""

import logging
import uuid
from datetime import datetime

from django.db import DatabaseError
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.attention.readiness import CATEGORIES, fleet_readiness
from cya.attention.shared_picture import live_picture
from cya.authorization.policy import Role
from cya.checks.api import _reply
from cya.deficiencies.api import _stamp
from cya.deficiencies.service import DeficiencyError
from cya.deficiencies.severity import levels_in_force, top_active_levels
from cya.inspections.views import STATUS_LABELS as VEHICLE_STATUS_LABELS
from cya.inspections.views import _authorized, reverse_socket
from cya.inspections.workflow_views import STATUS_LABELS
from cya.schedules.engine import resolve_local
from cya.shell.navigation import roles_for
from cya.shell.views import deny_section
from cya.view_as.context import current_frame

logger = logging.getLogger(__name__)
READERS = frozenset({Role.SUPERVISOR.value, Role.ADMINISTRATOR.value})
LIVE_SOCKETS = 3  # one fewer than the default per-user socket limit, leaving room for one tab
# The screen re-reads at least this often, hints or not. SPEC 8.4.0 §17.3 wants a change on the
# screen within 60 seconds. A re-read may show a picture up to CYA_READINESS_SHARED_PICTURE_SECONDS
# (15) old, which can predate a change a hint announced, so a change is certain to show only at
# the first re-read starting 15 s after it: at most 15 + this timer + one panel read (2-4 s at 3
# workers in the issue #278 rehearsal), well inside 60 s. It was 60.
REFRESH_SECONDS = 20


def _as_of(request, station_zone=None):
    """(instant or None, error) from ?as_of=, the only query parameter."""
    if set(request.GET) - {"as_of"} or len(request.GET.getlist("as_of")) > 1:
        return None, "INVALID_FIELDS"
    text = request.GET.get("as_of")
    if text is None:
        return None, None
    if text == "" and station_zone is not None:
        return None, None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None, "INVALID_AS_OF"
    if value.utcoffset() is None:
        if station_zone is None:
            return None, "INVALID_AS_OF"
        value = resolve_local(value.date(), value.time(), station_zone)
    if value > timezone.now():
        return None, "INVALID_AS_OF"
    return value, None


def _picture(user, as_of, share=None):
    """The picture for this request. share=None: the API (never shared or stored).

    share=False is the screen's live first load and share=True a live panel re-read
    (SPEC 8.4.0 §17.3; cya.attention.shared_picture). As-of reads always compute their own.
    """
    organization_id = str(user.organization_id)
    if as_of is not None or share is None:
        return fleet_readiness(organization_id, as_of=as_of, now=timezone.now())
    return live_picture(
        organization_id,
        lambda instant: fleet_readiness(organization_id, now=instant),
        timezone.now,
        share=share,
    )


def _json_vehicle(vehicle):
    def stamp(value):
        return None if value is None else _stamp(value)

    return {
        "vehicle_id": vehicle.vehicle_id,
        "display_name": vehicle.display_name,
        "active": vehicle.active,
        "status": vehicle.status,
        "restrictions": vehicle.restrictions,
        "obligations": vehicle.counts,
        "progress": vehicle.progress,
        "deficiencies": [
            {
                **row,
                "severity": row["severity"]["code"],
                "severity_label": row["severity"]["label"],
                "governing_deadline": stamp(row["governing_deadline"]),
                "follow_up_at": stamp(row["follow_up_at"]),
                "acknowledged_until": stamp(row["acknowledged_until"]),
            }
            for row in vehicle.deficiencies
        ],
        "deficiencies_truncated": vehicle.deficiencies_truncated,
        "deficiencies_by_severity": vehicle.by_severity,
        "deficiencies_by_status": vehicle.by_status,
        "suspensions": [
            {**row, "started_at": stamp(row["started_at"])} for row in vehicle.suspensions
        ],
        "suspensions_truncated": vehicle.suspensions_truncated,
    }


@never_cache
@require_GET
def api(request):
    correlation_id = str(uuid.uuid4())
    user = request.cya_user
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    if not roles_for(user) & READERS:
        return _reply(403, "FORBIDDEN", correlation_id)
    as_of, error = _as_of(request)
    if error:
        return _reply(400, "MALFORMED_REQUEST", correlation_id, [("as_of", error)])
    try:
        picture = _picture(user, as_of)
    except (DatabaseError, DeficiencyError, ValueError) as failure:
        logger.error("fleet readiness unavailable (%s)", type(failure).__name__)
        return _reply(503, "RETRY_LATER", correlation_id)
    return JsonResponse(
        {
            "status": "OK",
            "correlation_id": correlation_id,
            "as_of": _stamp(picture.as_of),
            "window_start": _stamp(picture.window_start),
            "window_end": _stamp(picture.window_end),
            "categories": [{"code": c, "label": label} for c, label in CATEGORIES],
            "vehicles": [_json_vehicle(v) for v in picture.vehicles],
            "vehicles_truncated": picture.truncated,
            "totals": picture.totals,
        }
    )


def _screen(request, template, background=False):
    user, refusal = _authorized(request, "fleet", background=background)
    if refusal is not None:
        return refusal
    roles = roles_for(user)
    if not roles & READERS:
        return deny_section(request, user, roles, "VIEW_FLEET_READINESS")
    as_of, error = _as_of(request, user.organization.station_zone)
    if error:
        raise Http404
    try:
        # A view-as page may show the current picture, but it cannot update or lease the
        # agency-wide live snapshot. Compute this request's own picture instead.
        picture = _picture(
            user,
            as_of,
            share=None if current_frame() is not None else background,
        )
    except (DatabaseError, DeficiencyError, ValueError) as failure:
        logger.error("fleet readiness unavailable (%s)", type(failure).__name__)
        return render(
            request,
            "inspections/workflow_unavailable.html",
            {
                "title": "Readiness temporarily unavailable",
                "unavailable_content": "The readiness picture",
            },
            status=503,
        )
    picture.total_states = [
        (label, picture.totals[code]) for code, label in CATEGORIES if picture.totals[code]
    ]
    severity_in_force = levels_in_force(str(user.organization_id), picture.as_of)
    top_levels = top_active_levels(severity_in_force)
    severity_threshold = min((level.rank for level in top_levels), default=None)
    attention_severity_labels = list(dict.fromkeys(level.label for level in top_levels))
    attention_severity_label = " / ".join(attention_severity_labels) or "Active problems"
    for vehicle in picture.vehicles:
        vehicle.status_label = VEHICLE_STATUS_LABELS.get(vehicle.status, vehicle.status)
        vehicle.states = [
            (label, vehicle.counts[code]) for code, label in CATEGORIES if vehicle.counts[code]
        ]
        for row in vehicle.deficiencies:
            row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        vehicle.highest_severity_count = sum(
            severity_threshold is None
            or (
                severity_in_force[row["severity"]["code"]].rank
                if row["severity"]["code"] in severity_in_force
                else row["severity"]["rank"]
            )
            >= severity_threshold
            for row in vehicle.deficiencies
        )
        vehicle.highest_severity_label = attention_severity_label
        # This is only a filter predicate over independent attention signals, not a persisted
        # readiness or compliance state. Operational status remains an explicitly set fact.
        vehicle.needs_attention = any(
            (
                vehicle.status != "IN_SERVICE",
                vehicle.counts["FAILED"] > 0,
                vehicle.counts["OVERDUE"] > 0,
                vehicle.counts["MISSED"] > 0,
                vehicle.highest_severity_count > 0,
                vehicle.deficiencies_truncated,
                bool(vehicle.suspensions),
            )
        )
    live = as_of is None
    return render(
        request,
        template,
        {
            "title": "Fleet readiness",
            "picture": picture,
            # The filter help names the levels it counts (issue #235 C3); empty means any.
            "attention_levels": " / ".join(attention_severity_labels),
            "live": live,
            "config": {
                "panel_url": reverse("fleet-readiness-panel"),
                "sockets": [reverse_socket(v.vehicle_id) for v in picture.vehicles][:LIVE_SOCKETS]
                if live
                else [],
                "vehicle_count": len(picture.vehicles),
                "refresh_seconds": REFRESH_SECONDS,
            },
        },
    )


@never_cache
@require_GET
def screen(request):
    return _screen(request, "attention/readiness.html")


@never_cache
@require_GET
def panel(request):
    return _screen(request, "attention/readiness_panel.html", background=True)
