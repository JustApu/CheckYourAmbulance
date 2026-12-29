"""Vehicle-maintenance filtered reports and audited exports (MRP-1, RPT-2)."""

import hashlib
import json
import logging
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.persistence import digest
from cya.core import admin_pages
from cya.core.audit_commands import (
    CommandDenied,
    CommandRefused,
    OperationConflict,
    Plan,
    run_command,
)
from cya.maintenance import reports, work_forms
from cya.maintenance import rules as rule_commands
from cya.maintenance.assets import asset_contexts
from cya.maintenance.models import MaintenanceWorkVersion
from cya.maintenance.rule_pages import MODULE_LABELS, _open, _page
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, scope_for_module
from cya.maintenance.vendors import service_vendors
from cya.routing.modules import VEHICLE_MAINTENANCE

logger = logging.getLogger(__name__)
MODULE = VEHICLE_MAINTENANCE
FILTER_LABELS = {
    "vehicle": "Vehicle",
    "asset": "Asset",
    "state": "State",
    "vendor": "Service vendor",
    "search": "Search visible contract details",
    "ended": "Include ended contracts",
    "from": "Performed on or after",
    "to": "Performed on or before",
    "place": "Place",
}
REPORT_ROUTES = {
    VEHICLE_SCOPE: ("vehicle-maintenance-reports", "vehicle-maintenance-report-export"),
    ASSET_SCOPE: ("equipment-maintenance-reports", "equipment-maintenance-report-export"),
}
DATE_FILTERS = frozenset({"from", "to"})
DATE_COLUMNS = frozenset({"due_on", "start_on", "performed_at", "recorded_at"})


def _values(request, kind, scope=VEHICLE_SCOPE):
    return {
        key: request.GET.get(key, "")
        for key in reports.filter_names(scope, kind)
        if request.GET.get(key)
    }


def _filter_rows(kind, values, scope):
    return [
        {
            "key": key,
            "label": reports.subject_label(scope) if key == scope.kind else FILTER_LABELS[key],
            "value": "1" if key == "ended" and values.get(key) == "1" else values.get(key, ""),
            "date": key in DATE_FILTERS,
        }
        for key in reports.filter_names(scope, kind)
    ]


def _export_query(kind, values, fmt, operation_id):
    pairs = [("report", kind), ("format", fmt), ("operation_id", operation_id)]
    pairs.extend((key, value) for key, value in values.items())
    return urlencode(pairs)


def _context(user, scope, kind, values, *, result=None, error="", invalid_fields=()):
    organization_id = str(user.organization_id)
    subject_choices = [
        {
            "id": str(row.pk),
            "name": row.display_name,
            "selected": str(row.pk) == values.get(scope.kind),
        }
        for row in scope.subjects(organization_id, active_only=(kind == "due"))
    ]
    vendor_map = {row["id"]: row["name"] for row in service_vendors(organization_id)}
    named_vendor_ids = set(
        MaintenanceWorkVersion.objects.filter(organization_id=organization_id)
        .exclude(vendor_id__isnull=True)
        .values_list("vendor_id", flat=True)
        .distinct()[: reports.MAX_SOURCE_ROWS + 1]
    )
    from cya.maintenance.vendors import vendor_names

    vendor_map.update(vendor_names(organization_id, named_vendor_ids))
    vendor_choices = [
        {"id": vendor_id, "name": name, "selected": vendor_id == values.get("vendor")}
        for vendor_id, name in sorted(vendor_map.items(), key=lambda item: item[1].casefold())
    ]
    place_choices = []
    if "place" in reports.filter_names(scope, kind):
        # The due list's menu: a place the user may not see is named as in the asset pages.
        found = asset_contexts(user, [row["id"] for row in subject_choices])
        names = {record.place_label for record in found.values()} | {values.get("place", "")}
        place_choices = sorted(names - {""}, key=str.casefold)
    display_rows = []
    if result is not None:
        for row in result.rows:
            cells = []
            for key, _heading in result.columns:
                value = row.get(key)
                if result.kind == "costs" and key == "total":
                    value = "Unknown" if value is None else work_forms.money(value)
                else:
                    value = "" if value is None else value
                cells.append({"value": value, "nowrap": key in DATE_COLUMNS})
            display_rows.append(cells)
    summaries = []
    if result is not None:
        for row in result.summaries:
            summaries.append(
                {
                    **row,
                    "group_label": (
                        reports.subject_label(scope)
                        if row["group"] == "subject"
                        else reports.SUMMARY_GROUP_LABELS.get(row["group"], row["group"])
                    ),
                    "known_total_label": work_forms.money(row["known_total"]),
                }
            )
    reports_url, export_url = REPORT_ROUTES[scope]
    subject_label = reports.subject_label(scope)
    return {
        "title": f"{MODULE_LABELS[scope.module]} reports",
        "kinds": [
            (key, reports.label_for(scope, key)) for key in reports.available_reports(user, scope)
        ],
        "kind": kind,
        "label": reports.label_for(scope, kind),
        "filters": _filter_rows(kind, values, scope),
        "subject_filter": scope.kind,
        "subject_label": subject_label,
        "subject_plural": "vehicles" if scope == VEHICLE_SCOPE else "assets",
        "subject_choices": subject_choices,
        "vehicle_choices": subject_choices if scope == VEHICLE_SCOPE else (),
        "vendor_choices": vendor_choices,
        "place_choices": place_choices,
        "contract_states": (
            ("not_started", "Not started"),
            ("active", "Active"),
            ("expiring", "Expiring"),
            ("expired", "Expired"),
            ("ended", "Ended"),
        ),
        "result": result,
        "display_rows": display_rows,
        "summaries": summaries,
        "error": error,
        "invalid_fields": frozenset(invalid_fields),
        "reports_url": reverse(reports_url),
        "report_export_url": reverse(export_url),
        "export_csv_query": _export_query(kind, values, "csv", admin_pages.new_operation_id()),
        "export_xlsx_query": _export_query(kind, values, "xlsx", admin_pages.new_operation_id()),
    }


@never_cache
@require_GET
def report_page(request, module=MODULE):
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    available = reports.available_reports(user, scope)
    if not available:
        return _page(
            request,
            "reports",
            module,
            groups,
            {
                "title": f"{MODULE_LABELS[scope.module]} reports",
                "kinds": (),
                "kind": "",
                "error": "Reports are not available.",
            },
            status=403,
            current="reports",
        )
    kind = request.GET.get("report") or available[0]
    if kind not in available:
        if kind == "costs":
            _user, _groups, refused = _open(request, module, reports.COSTS_GROUP)
            if refused:
                return refused
        return _page(
            request,
            "reports",
            module,
            groups,
            _context(user, scope, available[0], {}, error="Choose an available report."),
            status=400,
            current="reports",
        )
    values = _values(request, kind, scope)
    result, error, invalid_fields = None, "", ()
    if request.GET.get("run") == "1":
        try:
            result = reports.run_report(user, scope, kind, values)
        except reports.ReportTooLarge:
            error = "This report has too many records. Narrow the filters and try again."
        except reports.ReportAccessDenied:
            return _page(
                request,
                "reports",
                module,
                groups,
                _context(user, scope, kind, values),
                status=403,
                current="reports",
            )
        except reports.ReportError as failure:
            if failure.args and failure.args[0] == reports.DATE_RANGE_REVERSED:
                error = (
                    "The Performed on or after filter must not be later than the Performed on "
                    "or before filter."
                )
                invalid_fields = DATE_FILTERS
            else:
                error = "Check the report type and filters, then try again."
            return _page(
                request,
                "reports",
                module,
                groups,
                _context(user, scope, kind, values, error=error, invalid_fields=invalid_fields),
                status=400,
                current="reports",
            )
        except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
            logger.error("maintenance report unavailable (%s)", type(failure).__name__)
            error = "The report is temporarily unavailable. Try again."
            return _page(
                request,
                "reports",
                module,
                groups,
                _context(user, scope, kind, values, error=error),
                status=503,
                current="reports",
            )
    return _page(
        request,
        "reports",
        module,
        groups,
        _context(
            user,
            scope,
            kind,
            values,
            result=result,
            error=error,
            invalid_fields=invalid_fields,
        ),
        current="reports",
    )


def _export(request, user, kind, values, fmt, operation_id, module):
    scope = scope_for_module(module)
    if fmt not in {"csv", "xlsx"} or operation_id is None:
        return HttpResponse(
            "The export request was not valid.", status=400, content_type="text/plain"
        )
    from cya.view_as.context import guard_effect

    guard_effect("EXPORT_MAINTENANCE_REPORT")
    produced = {}

    def prepare(actor):
        if kind not in reports.available_reports(actor.user, scope):
            raise CommandDenied(actor)
        try:
            result = reports.run_report(actor.user, scope, kind, values)
        except reports.ReportError as error:
            reason = (
                error.args[0] if error.args and isinstance(error.args[0], str) else "INVALID_REPORT"
            )
            raise CommandRefused(reason) from None
        data = reports.render_csv(result) if fmt == "csv" else reports.render_xlsx(result)
        produced["data"] = data
        digest_value = _result_digest(result)
        return Plan(
            response_body={
                "module": scope.module,
                "subject_kind": scope.kind,
                "report": kind,
                "format": fmt,
                "rows": result.total,
                "sha256": digest_value,
            },
            apply=lambda receipt, current: None,
            target_type="ORGANIZATION",
            target_id=str(user.organization_id),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "module": scope.module,
                    "subject_kind": scope.kind,
                    "report": kind,
                    "format": fmt,
                    "filters": values,
                    "rows": result.total,
                    "sha256": digest_value,
                },
            },
        )

    prepare.cya_module = module
    try:
        outcome = run_command(
            organization_id=str(user.organization_id),
            operation_id=operation_id,
            command_type="MAINTENANCE_REPORT_EXPORT",
            request_digest=digest(
                {
                    "module": scope.module,
                    "subject_kind": scope.kind,
                    "report": kind,
                    "format": fmt,
                    "filters": values,
                }
            ),
            correlation_id=str(uuid4()),
            request_attempt_id=str(uuid4()),
            authorize=rule_commands._authorizer(
                str(user.organization_id),
                str(user.pk),
                module,
                agency_lock=False,
                group="view",
                role=None,
            ),
            prepare=prepare,
        )
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except CommandRefused:
        return HttpResponse("The report request was not valid.", status=400)
    except OperationConflict:
        return HttpResponse("That request was already used for different details.", status=409)
    except reports.ReportTooLarge:
        return HttpResponse("Narrow the filters and try again.", status=400)
    except reports.ReportError:
        return HttpResponse("The report request was not valid.", status=400)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("maintenance report export unavailable (%s)", type(failure).__name__)
        return HttpResponse("The report is temporarily unavailable.", status=503)
    if outcome.operation_reused:
        return HttpResponse("That request was already used for different details.", status=409)
    if outcome.replayed:
        result = reports.run_report(user, scope, kind, values)
        data = reports.render_csv(result) if fmt == "csv" else reports.render_xlsx(result)
        if _result_digest(result) != outcome.body.get("sha256"):
            return HttpResponse("The report changed. Run it again with a new request.", status=409)
        produced["data"] = data
    content_type = (
        "text/csv; charset=utf-8"
        if fmt == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response = HttpResponse(produced["data"], content_type=content_type)
    filename = "vehicle-maintenance" if module == VEHICLE_MAINTENANCE else "equipment-maintenance"
    response["Content-Disposition"] = f'attachment; filename="{filename}-{kind}.{fmt}"'
    response["Cache-Control"] = "no-store"
    return response


def _result_digest(result):
    content = {
        "module": result.scope.module,
        "subject_kind": result.scope.kind,
        "kind": result.kind,
        "filters": result.filters,
        "columns": result.columns,
        "rows": result.rows,
        "unknown_costs": result.unknown_costs,
        "summaries": result.summaries,
    }
    encoded = json.dumps(
        content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@never_cache
@require_GET
def export(request, module=MODULE):
    scope = scope_for_module(module)
    user, _groups, refused = _open(request, module)
    if refused:
        return refused
    kind = request.GET.get("report", "")
    if kind not in reports.available_reports(user, scope):
        if kind == "costs":
            _user, _groups, refused = _open(request, module, reports.COSTS_GROUP)
            if refused:
                return refused
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    values = _values(request, kind, scope)
    raw_operation_id = request.GET.get("operation_id", "")
    try:
        value = UUID(raw_operation_id)
        operation_id = (
            raw_operation_id if value.version == 4 and str(value) == raw_operation_id else None
        )
    except (ValueError, AttributeError):
        operation_id = None
    return _export(
        request,
        user,
        kind,
        values,
        request.GET.get("format", ""),
        operation_id,
        module,
    )
