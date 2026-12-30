"""The page of the check reports and their audited export (SPEC RPT-2, RPT-12, issue #844).

A page of its own, because the reports of maintenance need *view*, and these are also for someone
with only *check equipment* (MAZ-6).
"""

import hashlib
import json
import logging
from datetime import datetime
from urllib.parse import urlencode
from uuid import UUID

from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, digest
from cya.authorization.policy import Role
from cya.core import admin_pages
from cya.core.audit_commands import (
    Actor,
    CommandDenied,
    CommandRefused,
    OperationConflict,
    Plan,
    run_command,
)
from cya.equipment_maintenance import check_reports
from cya.maintenance import reports
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.check_policy import check_access
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section
from cya.view_as.context import guard_effect

logger = logging.getLogger(__name__)
TOO_LARGE = "This report has too many records. Narrow the filters and try again."
UNAVAILABLE = "The report is temporarily unavailable. Try again."
FORMATS = {
    "csv": ("Export CSV", "text/csv; charset=utf-8", reports.render_csv),
    "xlsx": (
        "Export Excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        reports.render_xlsx,
    ),
}
# name: (label, type of its field, words of the empty choice)
FIELDS = {
    "asset": ("Asset", "select", "All assets"),
    "category": ("Category", "select", "All categories"),
    "place": ("Place", "select", "All places"),
    "person": ("Person", "select", "Everyone"),
    "result": ("Result", "select", "Any result"),
    "state": ("State", "select", "Any state"),
    "status": ("Status", "select", "Any status"),
    "from": ("From", "date", ""),
    "to": ("To", "date", ""),
    "as_of": ("As of (optional)", "datetime-local", ""),
    "later": ("Include later corrections and invalidations", "checkbox", ""),
}
TIMES = frozenset(
    {
        "saved_at",
        "due_at",
        "checked_at",
        "first_at",
        "last_at",
        "reported_at",
        "deadline",
        "corrected_at",
        "closed_at",
    }
)
WORDS = frozenset({"place", "note", "problem"})  # columns that get more width


def _class(key):
    return "maintenance-date" if key in TIMES else "report-words" if key in WORDS else ""


def _enter(request):
    """(user, access, None), or (None, None, the response) for someone who may not."""
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    access = check_access(user)
    if not access.may("see_equipment_checks"):
        denial = f"see_equipment_checks_{EQUIPMENT_MAINTENANCE}".upper()
        roles = navigation.roles_for(user)
        return None, None, deny_section(request, user, roles, denial)
    return user, access, None


def _named_error(refusal):
    """The message with the label of its field, because several fields can have the same one."""
    if refusal.field not in FIELDS:
        return refusal.message
    label = FIELDS[refusal.field][0].removesuffix(" (optional)")
    return f"{label}: {refusal.message}"


def _values(request, kind):
    names = check_reports.FILTERS[kind]
    return {name: request.GET[name] for name in names if request.GET.get(name)}


def _fields(user, kind, values, wrong):
    options = check_reports.choices(user)
    fields = []
    for name in check_reports.FILTERS[kind]:
        label, field_type, empty = FIELDS[name]
        offered = options.get(name, [])
        value = values.get(name, "")
        if value and field_type == "select" and value not in dict(offered):
            offered = [*offered, (value, "Not in the list")]
        fields.append(
            {
                "name": name,
                "label": label,
                "type": field_type,
                "empty": empty,
                "options": offered,
                "value": value,
                "wrong": name == wrong,
            }
        )
    return fields


def _page(request, user, access, kind, values, *, result=None, error="", wrong="", status=200):
    exports = []
    if result is not None:
        for name, (label, _type, _render) in FORMATS.items():
            operation_id = admin_pages.new_operation_id()
            query = {"report": kind, "format": name, "operation_id": operation_id, **values}
            address = reverse("equipment-maintenance-check-report-export")
            exports.append({"label": label, "url": f"{address}?{urlencode(query)}"})
    context = {
        "title": "Check reports",
        "kinds": list(check_reports.LABELS.items()),
        "kind": kind,
        "label": check_reports.LABELS[kind],
        "fields": _fields(user, kind, values, wrong),
        "result": result,
        "rows": [
            [{"value": row[key], "class": _class(key)} for key, _heading in result.columns]
            for row in result.rows
        ]
        if result
        else [],
        "exports": exports,
        "error": error,
        "may_view": "view" in access.groups,
        "cya_module_nav": module_nav(
            EQUIPMENT_MAINTENANCE, access.groups, "check-reports", top=True
        ),
    }
    return render(request, "equipment_maintenance/check_reports.html", context, status=status)


@never_cache
@equipment_checks_page
@require_GET
def report_page(request):
    user, access, refused = _enter(request)
    if refused:
        return refused
    kind = request.GET.get("report") or next(iter(check_reports.LABELS))
    if kind not in check_reports.LABELS:
        kind = next(iter(check_reports.LABELS))
        return _page(
            request, user, access, kind, {}, error="Choose a report from the list.", status=400
        )
    values = _values(request, kind)
    if request.GET.get("run") != "1":
        return _page(request, user, access, kind, values)
    try:
        result = check_reports.run_report(user, kind, values)
    except check_reports.InvalidFilter as refusal:
        return _page(
            request,
            user,
            access,
            kind,
            values,
            error=_named_error(refusal),
            wrong=refusal.field,
            status=400,
        )
    except reports.ReportTooLarge:
        return _page(request, user, access, kind, values, error=TOO_LARGE)
    except (*admin_pages.UNAVAILABLE, ValueError) as error:
        logger.error("check report unavailable (%s)", type(error).__name__)
        return _page(request, user, access, kind, values, error=UNAVAILABLE, status=503)
    return _page(request, user, access, kind, values, result=result)


# The export ------------------------------------------------------------------------------------


def _authorize(organization_id, actor_id):
    """The person's right, read again under the lock that every change of a grant takes."""
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        with locked_identities(
            organization_id, [actor_id], lock_organization=False, share_organization=True
        ) as (_org, users):
            user = users[actor_id]
            state = load_state(backend, user)
            roles = {Role.CREW if role == Role.EMT else role for role in state.grants}
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in roles)))
            if not check_access(user).may("see_equipment_checks"):
                raise CommandDenied(actor)
            return actor

    return authorize


def _sha256(result):
    content = [result.kind, result.note, result.columns, result.rows]
    encoded = json.dumps(content, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _operation_id(value):
    try:
        found = UUID(value)
    except ValueError:
        return None
    return value if found.version == 4 and str(found) == value else None


def _plain(message, status):
    return HttpResponse(message, status=status, content_type="text/plain; charset=utf-8")


@never_cache
@equipment_checks_page
@require_GET
def export(request):
    user, _access, refused = _enter(request)
    if refused:
        return refused
    kind, name = request.GET.get("report", ""), request.GET.get("format", "")
    context = admin_pages.context_ids(user)
    operation_id = _operation_id(request.GET.get("operation_id", ""))
    if kind not in check_reports.LABELS or name not in FORMATS or operation_id is None:
        return _plain("The export request was not valid.", 400)
    guard_effect("EXPORT_CHECK_REPORT")
    values = _values(request, kind)
    asked = {"report": kind, "format": name, "filters": values}
    produced = {}

    def prepare(actor):
        now = timezone.now()
        try:
            result = check_reports.run_report(actor.user, kind, values, now=now)
        except reports.ReportAccessDenied:
            raise CommandDenied(actor) from None
        except reports.ReportTooLarge:
            raise CommandRefused("REPORT_TOO_LARGE") from None
        except reports.ReportError as error:
            raise CommandRefused(error.args[0]) from None
        produced["result"] = result
        body = {
            "report": kind,
            "format": name,
            "rows": result.total,
            "at": now.isoformat(),
            "sha256": _sha256(result),
        }
        return Plan(
            response_body=body,
            apply=lambda receipt, current: None,
            target_type="ORGANIZATION",
            target_id=str(user.organization_id),
            new_snapshot={"schema_version": 1, "values": {**body, "filters": values}},
        )

    prepare.cya_module = EQUIPMENT_MAINTENANCE
    try:
        outcome = run_command(
            organization_id=str(user.organization_id),
            operation_id=operation_id,
            command_type="EQUIPMENT_CHECK_REPORT_EXPORT",
            request_digest=digest(asked),
            correlation_id=context["correlation_id"],
            request_attempt_id=context["request_attempt_id"],
            authorize=_authorize(str(user.organization_id), str(user.pk)),
            prepare=prepare,
        )
        if outcome.replayed and not outcome.operation_reused:
            # The same answer again: as of the moment of the first one, whatever was recorded since.
            at = datetime.fromisoformat(outcome.body["at"])
            produced["result"] = check_reports.run_report(user, kind, values, now=at)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except CommandRefused as refusal:
        if refusal.reason_code == "REPORT_TOO_LARGE":
            return _plain(TOO_LARGE, 400)
        return _plain("The report request was not valid.", 400)
    except OperationConflict:
        return _plain("That request was already used for different details.", 409)
    except (*admin_pages.UNAVAILABLE, reports.ReportError, ValueError) as error:
        logger.error("check report export unavailable (%s)", type(error).__name__)
        return _plain(UNAVAILABLE, 503)
    if outcome.operation_reused:
        return _plain("That request was already used for different details.", 409)
    result = produced["result"]
    if _sha256(result) != outcome.body.get("sha256"):
        return _plain("The report changed. Run it again.", 409)
    _label, content_type, make = FORMATS[name]
    response = HttpResponse(make(result), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="equipment-{kind}.{name}"'
    return response
