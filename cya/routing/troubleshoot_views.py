"""System-administrator pages for troubleshooting access (SPEC TEN-8; issue #369).

These pages run in the separate system-administrator mode: request.cya_system_admin is the
signed-in administrator. Opening and ending are POSTs with CSRF and an operation id, so a
resubmitted form is an identical retry.

There is no lookup before access opens: the open form names vehicles by exact number or VIN, or one
user by exact email, in the POST body, never the URL. The open resolves them read-only and opens the
access with their ids; if any does not match, the attempt is refused and still audited, with its
reason and agency but without the numbers or email tried (troubleshoot.refuse_open). Once access
is open, the pages under /<access-id>/ show the
agency's data in scope, read-only, and only to the administrator who opened it. Every such
request checks the access again (open, unexpired, theirs, covering the object); anything else
answers 404, the same as an unknown id. They are GET-only and offer no search, export or links
into agency pages.

View as a user (TEN-15; issue #415) opens from the same form: the administrator names one user by
exact email in the POST body. Every outcome after the agency is chosen is either the open or a
refusal audited with a fixed code and without the email (_open_view_as). The view-as pages
themselves come with issue #417; until then an open view-as access shows only its record here.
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
VIEW_AS_LANDING = "/status/"
# Vehicle.number's max_length.
VEHICLE_NUMBER_MAX = 50

REFUSALS = {
    "agency_not_found": "That agency was not found.",
    "agency_not_active": "That agency is not active.",
    "invalid_scope_kind": "Choose what to look at.",
    "invalid_scope_ids": (
        f"Name one user by email, or 1 to {TROUBLESHOOT_MAX_VEHICLES} vehicles by number or VIN."
    ),
    "scope_not_found": (
        "Not every vehicle or the email matched exactly one record in that agency. Nothing was opened;"
        " the attempt was recorded."
    ),
    "invalid_reason": (
        f"Give a reason of {TROUBLESHOOT_REASON_MIN} to {TROUBLESHOOT_REASON_MAX} characters."
    ),
    "troubleshoot_access_already_open": "You already have open access. End it first.",
    "invalid_target_email": "Enter the email of the one user to view as.",
    "view_as_no_match": (
        "No user in that agency has that email. Nothing was opened; the attempt was recorded."
    ),
    "view_as_several_matches": (
        "More than one user in that agency has that email. Nothing was opened; the attempt was"
        " recorded."
    ),
    "view_as_target_inactive": (
        "That user is not active. Nothing was opened; the attempt was recorded."
    ),
    "view_as_target_has_no_roles": (
        "That user holds no role. Nothing was opened; the attempt was recorded."
    ),
    "agency_not_current": (
        "That agency is being upgraded or is not at its current version. Nothing was opened;"
        " the attempt was recorded."
    ),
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


def _render(request, *, error="", status=200, form=None):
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
    form = form or {}
    # An agency already chosen (from its console page, #469) is shown by name, not as a list.
    chosen = next((a for a in agencies if str(a.pk) == form.get("agency_id")), None)
    body = render_to_string(
        "routing/troubleshoot/home.html",
        {
            "access": access,
            "agency_name": agency_name,
            "agencies": agencies,
            "chosen_agency": chosen,
            "form": form,
            "scope_kind": form.get("scope_kind") or TroubleshootAccess.CONFIGURATION,
            "error": REFUSALS.get(error, error),
            "operation_id": new_id(),
            "max_hours": TROUBLESHOOT_MAX_HOURS,
            "max_vehicles": TROUBLESHOOT_MAX_VEHICLES,
            "reason_min": TROUBLESHOOT_REASON_MIN,
            "reason_max": TROUBLESHOOT_REASON_MAX,
            "view_as": TroubleshootAccess.VIEW_AS,
        },
        request=request,
    )
    return _page(request, "Troubleshooting access", mark_safe(body), status=status)  # noqa: S308


@never_cache
@require_GET
def home(request):
    """The open form, or the administrator's open access. It reads no agency data.

    An agency's console page links here with ?agency=<id> (#468) to preselect it. Only the
    agency id may be in the address; the scope, email, vehicles and reason stay in the POST.
    """
    agency_id = request.GET.get("agency", "")
    return _render(request, form={"agency_id": agency_id} if _canonical_uuid(agency_id) else None)


def _named(form):
    """The identifiers the form names for its scope kind, or raise TroubleshootRefused."""
    if form["scope_kind"] == TroubleshootAccess.VEHICLES:
        numbers = []
        for part in form["vehicles"].replace(",", "\n").splitlines():
            part = part.strip()
            if part and part.casefold() not in {n.casefold() for n in numbers}:
                numbers.append(part)
        if not 1 <= len(numbers) <= TROUBLESHOOT_MAX_VEHICLES or any(
            len(n) > VEHICLE_NUMBER_MAX for n in numbers
        ):
            raise troubleshoot.TroubleshootRefused("invalid_scope_ids")
        return numbers
    if form["scope_kind"] == TroubleshootAccess.USER:
        email = form["email"].strip()
        if not 3 <= len(email) <= 254 or "@" not in email:
            raise troubleshoot.TroubleshootRefused("invalid_scope_ids")
        return [email]
    return []


def _resolve(agency_id, kind, named):
    """The ids named, read-only from the agency, or None unless every one matched."""
    with read.agency_reader(agency_id):
        if kind == TroubleshootAccess.VEHICLES:
            return read.vehicle_ids_by_name(agency_id, named)
        found = read.user_id_by_email(agency_id, named[0])
        return [found] if found is not None else None


def _open_view_as(administrator_id, form, operation_id):
    """Open view as a user (TEN-15), or raise TroubleshootRefused with a fixed code.

    A malformed form or an unknown agency is refused before anything is read, and records
    nothing. Every other refusal (the agency is not active or not current, the email matches no
    user or several, the user is inactive or holds no role, another access is open, the form id is
    reused) is recorded by refuse_open with the agency, the reason and the code, never the email.
    The target is read through the read-only agency connection.
    """
    email = form["email"].strip()
    if not 3 <= len(email) <= 254 or "@" not in email:
        raise troubleshoot.TroubleshootRefused("invalid_target_email")
    troubleshoot.normalize_reason(form["reason"])
    agency_id = form["agency_id"]
    agency = (
        Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).only("id", "state").first()
        if _canonical_uuid(agency_id)
        else None
    )
    if agency is None:
        raise troubleshoot.TroubleshootRefused("agency_not_found")
    code = "agency_not_active" if agency.state != Agency.ACTIVE else None
    if code is None:
        try:
            with read.agency_reader(agency_id):
                code, user_id, roles = read.view_as_target(agency_id, email)
        except read.AgencyUnavailable as exc:
            code = (
                "agency_not_active" if exc.args[0] == "agency_not_active" else "agency_not_current"
            )
    if code is None:
        try:
            # It refuses another open access; an identical retry returns the access it opened.
            troubleshoot.open_access(
                administrator_id=administrator_id,
                agency_id=agency_id,
                scope_kind=TroubleshootAccess.VIEW_AS,
                scope_ids=[user_id],
                target_roles=roles,
                reason=form["reason"],
                operation_id=operation_id,
            )
            return
        except troubleshoot.TroubleshootRefused as exc:
            code = exc.args[0]
    troubleshoot.refuse_open(
        administrator_id=administrator_id,
        agency_id=agency_id,
        scope_kind=TroubleshootAccess.VIEW_AS,
        reason=form["reason"],
        operation_id=operation_id,
        named=[email],
        code=code.upper(),
    )
    raise troubleshoot.TroubleshootRefused(code)


def _refuse_after_read(administrator_id, form, operation_id, named, code=None):
    """Audit an attempt refused after its names were read from the agency (troubleshoot.py)."""
    troubleshoot.refuse_open(
        administrator_id=administrator_id,
        agency_id=form["agency_id"],
        scope_kind=form["scope_kind"],
        reason=form["reason"],
        operation_id=operation_id,
        named=named,
        code=code.upper() if code else troubleshoot.SCOPE_NOT_FOUND,
    )


@never_cache
@require_POST
def open_access(request):
    operation_id = request.POST.get("operation_id")
    form = {
        "agency_id": request.POST.get("agency_id", ""),
        "scope_kind": request.POST.get("scope_kind", ""),
        "reason": request.POST.get("reason", ""),
        "vehicles": request.POST.get("vehicles", ""),
        # One email field serves both user scopes (#469); it is read only for them.
        "email": request.POST.get("email", ""),
    }
    if not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400, form=form)
    administrator_id = str(request.cya_system_admin.pk)
    try:
        if form["scope_kind"] not in {kind for kind, _label in TroubleshootAccess.SCOPES}:
            raise troubleshoot.TroubleshootRefused("invalid_scope_kind")
        if form["scope_kind"] == TroubleshootAccess.VIEW_AS:
            _open_view_as(administrator_id, form, operation_id)
            # The console is refused while view-as is open (TEN-15, #417): land on the target's
            # own vehicle list, which every role may read.
            return HttpResponseRedirect(VIEW_AS_LANDING)
        troubleshoot.normalize_reason(form["reason"])
        named = _named(form)
        scope_ids = []
        if named:
            # Checked before the agency is read, so a refused open reads nothing.
            if not _canonical_uuid(form["agency_id"]):
                raise troubleshoot.TroubleshootRefused("agency_not_found")
            if troubleshoot.current_access(administrator_id) is not None:
                raise troubleshoot.TroubleshootRefused("troubleshoot_access_already_open")
            scope_ids = _resolve(form["agency_id"], form["scope_kind"], named)
            if scope_ids is None:
                _refuse_after_read(administrator_id, form, operation_id, named)
                raise troubleshoot.TroubleshootRefused("scope_not_found")
        try:
            troubleshoot.open_access(
                administrator_id=administrator_id,
                agency_id=form["agency_id"],
                scope_kind=form["scope_kind"],
                scope_ids=scope_ids,
                reason=form["reason"],
                operation_id=operation_id,
            )
        except troubleshoot.TroubleshootRefused as exc:
            if named:
                # The agency was read for this attempt, so its refusal is audited too.
                _refuse_after_read(administrator_id, form, operation_id, named, exc.args[0])
            raise
    except troubleshoot.TroubleshootRefused as exc:
        return _render(request, error=exc.args[0], status=409, form=form)
    except read.AgencyUnavailable:
        return _render(request, error="agency_unavailable", status=503, form=form)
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
                ("vehicle_related", "Vehicle related"),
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
