"""System-administrator pages for troubleshooting access (SPEC TEN-8; issue #369).

These pages run in the separate system-administrator mode: request.cya_system_admin is the
signed-in administrator. Opening and ending are POSTs with CSRF and an operation id, so a
resubmitted form is an identical retry.

Before access opens, the open form can look up the vehicles or the user to name in the scope:
ids and labels only, read-only. Once access is open, the pages under /<access-id>/ show the
agency's data in scope, read-only, and only to the administrator who opened it. Every such
request checks the access again (open, unexpired, theirs, covering the object); anything else
answers 404, the same as an unknown id. They are GET-only and offer no search, export or links
into agency pages.
"""

from datetime import UTC, date, datetime, time

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.routing import troubleshoot
from cya.routing import troubleshoot_read as read
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    TROUBLESHOOT_MAX_HOURS,
    TROUBLESHOOT_MAX_VEHICLES,
    TROUBLESHOOT_REASON_MAX,
    TROUBLESHOOT_REASON_MIN,
    Agency,
    TroubleshootAccess,
)

HOME = "/system-admin/troubleshoot/"

REFUSALS = {
    "agency_not_found": "That agency was not found.",
    "agency_not_active": "That agency is not active.",
    "invalid_scope_kind": "Choose what to look at.",
    "invalid_scope_ids": "Choose the items to look at: one user, or 1 to 10 vehicles.",
    "invalid_reason": (
        f"Give a reason of {TROUBLESHOOT_REASON_MIN} to {TROUBLESHOOT_REASON_MAX} characters."
    ),
    "troubleshoot_access_already_open": "You already have open access. End it first.",
    "troubleshoot_access_not_found": "That access was not found.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "operation_id_conflict": "The form was already used for a different request. Try again.",
    "invalid_operation": "The form expired. Try again.",
    "agency_unavailable": "That agency cannot be read right now. Try again shortly.",
}


def _text(value):
    """A cell as plain text: instants in UTC, lists joined, None as a dash."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return ", ".join(_text(item) for item in value) or "—"
    return str(value)


def _section(title, columns, rows, *, limit=None):
    rows = [rows] if isinstance(rows, dict) else (rows or [])
    return {
        "title": title,
        "columns": [label for _key, label in columns],
        "rows": [[_text(row.get(key)) for key, _label in columns] for row in rows],
        "note": f"The most recent {limit} are shown." if limit and len(rows) >= limit else "",
    }


def _render(request, *, error="", status=200, form=None, found=None):
    administrator = request.cya_system_admin
    try:
        access = troubleshoot.current_access(str(administrator.pk))
        agencies = (
            []
            if access is not None
            else list(
                Agency.objects.using(ROUTING_ALIAS)
                .filter(state=Agency.ACTIVE)
                .only("id", "name")
                .order_by("name", "id")
            )
        )
        agency_name = (
            Agency.objects.using(ROUTING_ALIAS)
            .filter(pk=access.agency_id)
            .values_list("name", flat=True)
            .first()
            if access is not None
            else None
        )
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting page unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/troubleshoot/home.html",
        {
            "access": access,
            "agency_name": agency_name,
            "agencies": agencies,
            "form": form or {},
            "found": found,
            "error": REFUSALS.get(error, error),
            "operation_id": new_id(),
            "max_hours": TROUBLESHOOT_MAX_HOURS,
            "max_vehicles": TROUBLESHOOT_MAX_VEHICLES,
            "reason_min": TROUBLESHOOT_REASON_MIN,
            "reason_max": TROUBLESHOOT_REASON_MAX,
        },
        request=request,
    )
    return _page(request, "Troubleshooting access", mark_safe(body), status=status)  # noqa: S308


@never_cache
@require_GET
def home(request):
    """The open form or the open access. With agency_id, scope_kind and q, it looks up candidates."""
    form = {
        "agency_id": request.GET.get("agency_id", ""),
        "scope_kind": request.GET.get("scope_kind", ""),
        "q": request.GET.get("q", ""),
    }
    if form["scope_kind"] not in (TroubleshootAccess.VEHICLES, TroubleshootAccess.USER):
        return _render(request, form=form)
    if not _canonical_uuid(form["agency_id"]) or not form["q"].strip():
        return _render(request, form=form)
    try:
        if troubleshoot.current_access(str(request.cya_system_admin.pk)) is not None:
            # The lookup is only for choosing a scope; open access has no search.
            return _render(request, form=form)
        with read.agency_reader(form["agency_id"]):
            if form["scope_kind"] == TroubleshootAccess.VEHICLES:
                found = [
                    {"id": row["id"], "label": f"{row['number']} {row['display_name']}".strip()}
                    for row in read.find_vehicles(form["agency_id"], form["q"])
                ]
            else:
                found = [
                    {"id": row["id"], "label": f"{row['email']} ({row['display_name']})"}
                    for row in read.find_user(form["agency_id"], form["q"])
                ]
    except read.AgencyUnavailable:
        return _render(request, error="agency_unavailable", status=503, form=form)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting lookup unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return _render(request, form=form, found=found)


@never_cache
@require_POST
def open_access(request):
    operation_id = request.POST.get("operation_id")
    form = {
        "agency_id": request.POST.get("agency_id", ""),
        "scope_kind": request.POST.get("scope_kind", ""),
        "reason": request.POST.get("reason", ""),
    }
    if not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400, form=form)
    scope_ids = request.POST.getlist("scope_id")
    try:
        troubleshoot.open_access(
            administrator_id=str(request.cya_system_admin.pk),
            agency_id=form["agency_id"],
            scope_kind=form["scope_kind"],
            scope_ids=scope_ids,
            reason=form["reason"],
            operation_id=operation_id,
        )
    except troubleshoot.TroubleshootRefused as exc:
        return _render(request, error=exc.args[0], status=409, form=form)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting access could not be opened", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(HOME)


@never_cache
@require_POST
def end_access(request, access_id):
    if not _canonical_uuid(access_id):
        return _render(request, error="troubleshoot_access_not_found", status=404)
    try:
        troubleshoot.end_access(access_id, administrator_id=str(request.cya_system_admin.pk))
    except troubleshoot.TroubleshootRefused as exc:
        status = 404 if exc.args[0] == "troubleshoot_access_not_found" else 409
        return _render(request, error=exc.args[0], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting access could not be ended", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(HOME)


def _not_found(request):
    return _page(request, "Not found", mark_safe("<p>Not found.</p>"), status=404)  # noqa: S308


def _scope_page(request, access_id, *, kind, object_id=None, title, build):
    """Check the access, then build the sections inside the read-only agency reader."""
    if not _canonical_uuid(access_id) or (object_id is not None and not _canonical_uuid(object_id)):
        return _not_found(request)
    try:
        access = read.usable_access(
            access_id, request.cya_system_admin.pk, kind=kind, object_id=object_id
        )
        with read.agency_reader(str(access.agency_id)):
            sections = build(str(access.agency_id))
    except read.NotInScope:
        return _not_found(request)
    except read.AgencyUnavailable:
        return _render(request, error="agency_unavailable", status=503)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting read unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    if sections is None:
        return _not_found(request)
    body = render_to_string(
        "routing/troubleshoot/scope.html",
        {"title": title, "access": access, "sections": sections},
        request=request,
    )
    return _page(request, title, mark_safe(body))  # noqa: S308


@never_cache
@require_GET
def access_home(request, access_id):
    if not _canonical_uuid(access_id):
        return _not_found(request)
    try:
        access = read.usable_access(access_id, request.cya_system_admin.pk)
    except read.NotInScope:
        return _not_found(request)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting access unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string("routing/troubleshoot/access.html", {"access": access}, request=request)
    return _page(request, "Troubleshooting access", mark_safe(body))  # noqa: S308


def _configuration_sections(agency_id):
    data = read.configuration(agency_id)
    limit = read.CONFIG_LIMIT
    return [
        _section(
            "Organization",
            [("name", "Name"), ("station_zone", "Time zone"), ("active", "Active")],
            data["organization"],
        ),
        _section(
            "Outgoing mail relay",
            [
                ("host", "Host"),
                ("port", "Port"),
                ("tls_mode", "TLS"),
                ("auth_mode", "Authentication"),
                ("username", "Username"),
                ("password_set", "Password set"),
                ("sender", "Sender"),
                ("operator_addresses", "Operator addresses"),
                ("deputy_addresses", "Deputy addresses"),
                ("revision", "Revision"),
            ],
            data["mail_relay"],
        ),
        _section(
            "Notification policy",
            [("event_type", "Event"), ("channel", "Channel"), ("mandatory", "Mandatory")],
            data["notification_policy"],
            limit=limit,
        ),
        _section(
            "Notification recipients",
            [("event_type", "Event"), ("recipient", "Recipient"), ("enabled", "Enabled")],
            data["recipient_rules"],
            limit=limit,
        ),
        _section(
            "Deficiency categories",
            [
                ("label", "Label"),
                ("revision", "Revision"),
                ("supply_related", "Supply related"),
                ("effective_at", "Effective"),
                ("stable_category_id", "Category id"),
            ],
            data["categories"],
            limit=limit,
        ),
        _section(
            "Deficiency severities",
            [
                ("code", "Code"),
                ("label", "Label"),
                ("rank", "Rank"),
                ("revision", "Revision"),
                ("active", "Active"),
                ("effective_at", "Effective"),
            ],
            data["severities"],
            limit=limit,
        ),
        _section(
            "Deficiency age rule",
            [
                ("revision", "Revision"),
                ("age_thresholds_days", "Age thresholds (days)"),
                ("long_running_age_days", "Long-running after (days)"),
                ("recorded_at", "Recorded"),
            ],
            data["age_rule"],
        ),
        _section(
            "Acknowledgement rule",
            [
                ("revision", "Revision"),
                ("maximum_days", "Maximum days"),
                ("recorded_at", "Recorded"),
            ],
            data["acknowledgement_rule"],
        ),
        _section(
            "Schedule rules",
            [
                ("slot", "Slot"),
                ("revision", "Revision"),
                ("zone", "Zone"),
                ("wall_time", "Time"),
                ("recurrence", "Recurrence"),
                ("interval_days", "Interval (days)"),
                ("anchor_date", "Anchor"),
                ("early_seconds", "Early (s)"),
                ("grace_seconds", "Grace (s)"),
                ("effective_at", "Effective"),
            ],
            data["schedule_rules"],
            limit=limit,
        ),
        _section(
            "Checklist templates",
            [
                ("label", "Label"),
                ("key", "Key"),
                ("active", "Active"),
                ("vehicle_id", "Vehicle"),
                ("precedence", "Precedence"),
                ("id", "Template id"),
            ],
            data["templates"],
            limit=limit,
        ),
        _section(
            "Checklist versions",
            [
                ("template_id", "Template id"),
                ("revision", "Revision"),
                ("created_at", "Created"),
                ("published_effective_at", "Published, effective"),
            ],
            data["versions"],
            limit=limit,
        ),
        _section(
            "Inspection resume limit",
            [("revision", "Revision"), ("hours", "Hours")],
            data["resume_limit"],
        ),
        _section(
            "Crew assignment limit",
            [("revision", "Revision"), ("max_hours", "Maximum hours")],
            data["assignment_limit"],
        ),
    ]


def _vehicle_sections(vehicle_id):
    def build(agency_id):
        data = read.vehicle(agency_id, vehicle_id)
        if data is None:
            return None
        limit = read.HISTORY_LIMIT
        return [
            _section(
                "Vehicle",
                [
                    ("number", "Number"),
                    ("display_name", "Name"),
                    ("active", "Active"),
                    ("key", "Key"),
                    ("id", "Id"),
                ],
                data["vehicle"],
            ),
            _section(
                "Checks",
                [
                    ("performed_at", "Performed"),
                    ("outcome", "Outcome"),
                    ("purpose", "Purpose"),
                    ("session_id", "Session"),
                    ("recorded_at", "Recorded"),
                ],
                data["checks"],
                limit=limit,
            ),
            _section(
                "Inspection sessions",
                [
                    ("session__opened_at", "Opened"),
                    ("state", "State"),
                    ("last_activity_at", "Last activity"),
                    ("ends_at", "Ends"),
                    ("session_id", "Session"),
                ],
                data["sessions"],
                limit=limit,
            ),
            _section(
                "Deficiencies",
                [
                    ("reported_at", "Reported"),
                    ("category_version__label", "Category"),
                    ("severity_version__code", "Severity"),
                    ("status", "Status"),
                    ("id", "Id"),
                ],
                data["deficiencies"],
                limit=limit,
            ),
            _section(
                "Status changes",
                [("recorded_at", "Recorded"), ("status", "Status"), ("sequence", "Sequence")],
                data["status_events"],
                limit=limit,
            ),
            _section(
                "Crew assignment events",
                [
                    ("recorded_at", "Recorded"),
                    ("action", "Action"),
                    ("source", "Source"),
                    ("ends_at", "Ends"),
                ],
                data["assignment_events"],
                limit=limit,
            ),
            _section(
                "Odometer readings",
                [
                    ("performed_at", "Performed"),
                    ("value", "Value"),
                    ("unit", "Unit"),
                    ("anomaly_confirmed", "Anomaly confirmed"),
                ],
                data["odometer"],
                limit=limit,
            ),
        ]

    return build


def _user_sections(user_id):
    def build(agency_id):
        data = read.user(agency_id, user_id)
        if data is None:
            return None
        limit = read.HISTORY_LIMIT
        return [
            _section(
                "Account",
                [
                    ("email", "Email"),
                    ("display_name", "Name"),
                    ("active", "Active"),
                    ("idp_issuer", "Identity issuer"),
                    ("idp_subject", "Subject (shortened)"),
                ],
                data["user"],
            ),
            _section("Current roles", [("role", "Role")], [{"role": r} for r in data["roles"]]),
            _section(
                "Role history",
                [
                    ("recorded_at", "Recorded"),
                    ("action", "Action"),
                    ("role", "Role"),
                    ("actor_user__email", "Changed by"),
                ],
                data["role_history"],
                limit=limit,
            ),
            _section(
                "Sign-in events",
                [
                    ("recorded_at", "Recorded"),
                    ("action", "Event"),
                    ("outcome", "Outcome"),
                    ("reason_code", "Reason"),
                ],
                data["sign_in_events"],
                limit=limit,
            ),
        ]

    return build


@never_cache
@require_GET
def configuration_view(request, access_id):
    return _scope_page(
        request,
        access_id,
        kind=TroubleshootAccess.CONFIGURATION,
        title="Agency configuration",
        build=_configuration_sections,
    )


@never_cache
@require_GET
def vehicle_view(request, access_id, vehicle_id):
    return _scope_page(
        request,
        access_id,
        kind=TroubleshootAccess.VEHICLES,
        object_id=vehicle_id,
        title="Vehicle",
        build=_vehicle_sections(vehicle_id),
    )


@never_cache
@require_GET
def user_view(request, access_id, user_id):
    return _scope_page(
        request,
        access_id,
        kind=TroubleshootAccess.USER,
        object_id=user_id,
        title="User account",
        build=_user_sections(user_id),
    )
