"""Inventory report pages, saved definitions and audited exports (issue #604)."""

import hashlib
import logging
from urllib.parse import urlencode
from uuid import uuid4

from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import reports
from cya.inventory.catalog_views import _context
from cya.inventory.import_views import _deny, _unavailable
from cya.inventory.reports import (
    LABELS,
    REPORT_FILTERS,
    ReportAccessDenied,
    ReportError,
    ReportTooLarge,
    available_reports,
    definition_for_saved,
    normalize_definition,
    remove_filter,
    run_report,
    save_filter,
    saved_filter_for,
    visible_saved_filters,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

FILTER_LABELS = {
    "location": "Location",
    "item": "Item",
    "variant": "Variant",
    "category": "Category",
    "lot": "Lot",
    "expiry_before": "Expiry on or before",
    "as_of": "As of date",
    "transaction_type": "Transaction type",
    "status": "Status",
    "destination": "Destination",
    "from": "From",
    "to": "To",
    "supplier": "Supplier",
    "user": "User",
    "action": "Action",
    "holder": "Person, organization or other holder",
    "condition": "Condition",
    "accountability": "Accountability",
}
DATE_FILTERS = frozenset({"as_of", "expiry_before", "from", "to"})


def _report_error_message(error):
    if isinstance(error, ReportTooLarge):
        return "The report has too many records. Narrow the filters and try again."
    code = error.args[0] if error.args and isinstance(error.args[0], str) else ""
    if code == "UNKNOWN_REPORT":
        return "Choose a report type."
    if code == "INVALID_GROUPING":
        return "Choose a valid grouping."
    if code == "INVALID_SORT":
        return "Choose a valid sort column and direction."
    if code == "INVALID_FILTER":
        return "Enter valid filter values."
    if code == "LOT_REQUIRED":
        return "Enter a lot to trace."
    return "The report request was not valid."


def _operation_id(value):
    from uuid import UUID

    try:
        parsed = UUID(value)
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        return None
    return value


def _raw_definition(data, kind):
    filters = {}
    for key in REPORT_FILTERS.get(kind, ()):
        value = data.get(f"filter_{key}", "")
        if value:
            filters[key] = value
    return {
        "filters": filters,
        "columns": data.getlist("column") if hasattr(data, "getlist") else [],
        "group_by": data.get("group_by", ""),
        "sort": data.get("sort", ""),
        "direction": data.get("direction", "asc"),
    }


def _filter_fields(kind, definition):
    values = definition.get("filters", {})
    return [
        {
            "key": key,
            "label": FILTER_LABELS.get(key, key.replace("_", " ").title()),
            "value": values.get(key, ""),
            "date": key in DATE_FILTERS,
        }
        for key in REPORT_FILTERS.get(kind, ())
    ]


def _column_choices(user, kind, selected):
    from cya.inventory.reports import COLUMNS, financial_columns

    selected = set(selected)
    financial = financial_columns(user, kind)
    return [
        {
            "key": key,
            "label": label,
            "checked": key in selected,
            "financial": key in financial,
        }
        for key, label in COLUMNS[kind]
        if key in reports.columns_for(user, kind)
    ]


def _group_choices(kind):
    from cya.inventory.reports import COLUMNS, GROUPABLE

    return [("", "No grouping")] + [
        (key, dict(COLUMNS[kind]).get(key, key)) for key in GROUPABLE.get(kind, ())
    ]


def _sort_choices(user, kind):
    from cya.inventory.reports import COLUMNS

    choices = [
        (key, label) for key, label in COLUMNS[kind] if key in reports.columns_for(user, kind)
    ]
    return choices + [("count", "Rows in group")]


def _export_query(request, saved=None):
    if saved is not None:
        return urlencode({"saved": str(saved.pk)})
    values = []
    for key in request.GET:
        if key in {"run", "format", "operation_id"}:
            continue
        for value in request.GET.getlist(key):
            values.append((key, value))
    return urlencode(values)


def _saved_context(user):
    try:
        rows = visible_saved_filters(user)
    except ReportTooLarge:
        return []
    for row in rows:
        row.owned = str(row.owner_id) == str(user.pk)
        row.remove_operation_id = str(uuid4())
    return rows


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def report_page(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        available = available_reports(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory reports unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")
    if not available:
        return _deny(request, user, "VIEW_INVENTORY_REPORTS")
    saved = None
    saved_id = request.GET.get("saved", "")
    if saved_id:
        saved = saved_filter_for(user, saved_id)
        if saved is None:
            return _deny(request, user, "VIEW_INVENTORY_REPORTS")
        kind = saved.report_kind
    else:
        kind = request.GET.get("report", "") or next(iter(available))
    if kind not in available:
        return _deny(request, user, "VIEW_INVENTORY_REPORT")
    context = {
        "title": "Inventory reports",
        "available": available,
        "kind": kind,
        "label": LABELS[kind],
        "description": reports.DESCRIPTIONS[kind],
        "operation_id": str(uuid4()),
        "saved_filters": _saved_context(user),
        "saved": saved,
        "is_owner": bool(saved and str(saved.owner_id) == str(user.pk)),
        "shareable_roles": sorted(reports.current_role_ids(user)),
        "export_csv_operation_id": str(uuid4()),
        "export_xlsx_operation_id": str(uuid4()),
    }
    raw = saved.definition if saved is not None else _raw_definition(request.GET, kind)
    try:
        definition = (
            definition_for_saved(user, saved)
            if saved is not None
            else normalize_definition(user, kind, raw)
        )
    except ReportError as error:
        context.update(
            {
                "error": _report_error_message(error),
                "definition": {
                    "filters": raw.get("filters", {}) if isinstance(raw, dict) else {},
                    "columns": [],
                    "group_by": "",
                    "sort": "",
                    "direction": "asc",
                },
                "filter_fields": [],
                "column_choices": [],
                "group_choices": _group_choices(kind),
                "sort_choices": _sort_choices(user, kind),
                "export_query": _export_query(request),
            }
        )
        return render(request, "inventory/reports.html", context, status=400)
    context.update(
        {
            "definition": definition,
            "filter_fields": _filter_fields(kind, definition),
            "column_choices": _column_choices(user, kind, definition["columns"]),
            "group_choices": _group_choices(kind),
            "sort_choices": _sort_choices(user, kind),
            "export_query": _export_query(request, saved),
        }
    )
    should_run = saved is not None or request.GET.get("run") == "1"
    if should_run:
        try:
            result = run_report(user, kind, definition)
        except ReportTooLarge as error:
            context["error"] = _report_error_message(error)
        except ReportError as error:
            context["error"] = _report_error_message(error)
            return render(request, "inventory/reports.html", context, status=400)
        except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
            logger.error("inventory report unavailable (%s)", type(error).__name__)
            return _unavailable(request, "inventory/reports.html")
        else:
            context["result"] = result
            context["screen_rows"] = [
                tuple(row.get(column, "") for column in result.columns)
                for row in result.rows[: reports.SCREEN_ROWS]
            ]
            context["screen_truncated"] = len(result.rows) > reports.SCREEN_ROWS
    return render(request, "inventory/reports.html", context)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def report_export(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    from cya.view_as.context import current as view_as

    if view_as() is not None:
        from cya.view_as.context import guard_effect

        guard_effect("EXPORT_INVENTORY_REPORTS")
        return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
    try:
        available = available_reports(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory report export unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")
    if not available:
        return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
    saved_id = request.GET.get("saved", "")
    saved = saved_filter_for(user, saved_id) if saved_id else None
    if saved_id and saved is None:
        return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
    kind = saved.report_kind if saved is not None else request.GET.get("report", "")
    if kind not in available:
        return _deny(request, user, "EXPORT_INVENTORY_REPORT")
    fmt = request.GET.get("format", "xlsx")
    if fmt not in {"csv", "xlsx"}:
        return HttpResponse("Unsupported export format.", status=400, content_type="text/plain")
    operation_id = _operation_id(request.GET.get("operation_id", ""))
    if operation_id is None:
        return HttpResponse("The export request was not valid.", status=400)
    raw = saved.definition if saved is not None else _raw_definition(request.GET, kind)
    try:
        definition = (
            definition_for_saved(user, saved)
            if saved is not None
            else normalize_definition(user, kind, raw)
        )
    except ReportError as error:
        return HttpResponse(_report_error_message(error), status=400, content_type="text/plain")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory report export unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")

    from cya.view_as.context import current_offboarding

    offboarding = current_offboarding()
    read_only_frame = offboarding is not None
    produced = {}
    result = None

    def render_data(current_result):
        if fmt == "csv":
            return reports.render_csv(current_result.columns, current_result.rows)
        return reports.render_xlsx(
            current_result.columns,
            current_result.rows,
            sheet_name=LABELS[kind],
            in_memory=read_only_frame,
        )

    def content_digest(current_result):
        canonical = reports.render_csv(current_result.columns, current_result.rows)
        return hashlib.sha256(canonical).hexdigest()

    def values_for(current_result):
        return {
            "report": kind,
            "format": fmt,
            "definition": current_result.definition,
            "row_count": len(current_result.rows),
            "truncated": current_result.truncated,
            "content_sha256": content_digest(current_result),
        }

    if read_only_frame:
        try:
            from django.db import transaction

            from cya.routing.audit import RoutingActor, record_change

            result = run_report(user, kind, definition)
            data = render_data(result)
            values = values_for(result)
            actor = RoutingActor.agency_user(str(user.pk))
            agency_id = offboarding.agency_id
            with transaction.atomic(using="routing"):
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action="INVENTORY_REPORT_EXPORT",
                    target=None,
                    prior=None,
                    new=values,
                    agency=agency_id,
                )
            produced["data"] = data
        except Exception as error:
            from cya.routing.audit import OperationConflict as RoutingOperationConflict

            if isinstance(error, RoutingOperationConflict):
                return HttpResponse(
                    "That request was already used for different details.",
                    status=409,
                    content_type="text/plain",
                )
            if isinstance(error, ReportAccessDenied):
                return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
            if isinstance(error, ReportError):
                return HttpResponse(
                    _report_error_message(error), status=400, content_type="text/plain"
                )
            logger.error("offboarding report export failed (%s)", type(error).__name__)
            return _unavailable(request, "inventory/reports.html")
    else:
        try:
            from cya.core.audit_commands import Plan, run_command

            def build(actor):
                if kind not in available_reports(actor.user):
                    raise CommandDenied(actor)
                current_result = run_report(actor.user, kind, definition)
                data = render_data(current_result)
                produced["data"] = data
                produced["result"] = current_result
                values = values_for(current_result)
                return Plan(
                    response_body={
                        "report": kind,
                        "format": fmt,
                        "row_count": len(current_result.rows),
                        "truncated": current_result.truncated,
                        "content_sha256": values["content_sha256"],
                    },
                    apply=lambda receipt, current: None,
                    target_type="ORGANIZATION",
                    target_id=str(user.organization_id),
                    new_snapshot={"schema_version": 1, "values": values},
                )

            outcome = run_command(
                organization_id=str(user.organization_id),
                operation_id=operation_id,
                command_type="INVENTORY_REPORT_EXPORT",
                request_digest=reports.digest(
                    {"report": kind, "format": fmt, "definition": definition}
                ),
                correlation_id=str(uuid4()),
                request_attempt_id=str(uuid4()),
                authorize=reports.authorizer(str(user.organization_id), str(user.pk)),
                prepare=build,
            )
            if outcome.operation_reused:
                return HttpResponse(
                    "That request was already used for different details.",
                    status=409,
                    content_type="text/plain",
                )
            if outcome.replayed:
                current_result = run_report(user, kind, definition)
                data = render_data(current_result)
                expected = outcome.body.get("content_sha256")
                if not expected or content_digest(current_result) != expected:
                    return HttpResponse(
                        "The report changed since that export. Run it again with a new request.",
                        status=409,
                        content_type="text/plain",
                    )
                produced["data"] = data
                produced["result"] = current_result
            result = produced["result"]
        except Exception as error:
            from cya.core.audit_commands import CommandDenied, OperationConflict

            if isinstance(error, CommandDenied):
                return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
            if isinstance(error, OperationConflict):
                return HttpResponse(
                    "That request was already used for different details.",
                    status=409,
                    content_type="text/plain",
                )
            if isinstance(error, ReportAccessDenied):
                return _deny(request, user, "EXPORT_INVENTORY_REPORTS")
            if isinstance(error, ReportError):
                return HttpResponse(
                    _report_error_message(error), status=400, content_type="text/plain"
                )
            logger.error("inventory report export failed (%s)", type(error).__name__)
            return _unavailable(request, "inventory/reports.html")
    extension = "csv" if fmt == "csv" else "xlsx"
    content_type = (
        "text/csv"
        if fmt == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response = HttpResponse(produced["data"], content_type=content_type)
    response["Content-Disposition"] = (
        f'attachment; filename="inventory-{kind.replace("_", "-")}.{extension}"'
    )
    response["Cache-Control"] = "no-store"
    response["X-Report-Rows"] = str(len(result.rows))
    response["X-Report-Truncated"] = "true" if result.truncated else "false"
    return response


@never_cache
@require_module(INVENTORY)
@require_http_methods(["POST"])
def saved_filter_save(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    kind = request.POST.get("report", "")
    try:
        available = available_reports(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory saved report unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")
    if kind not in available:
        return _deny(request, user, "SAVE_INVENTORY_REPORT")
    operation_id = _operation_id(request.POST.get("operation_id", ""))
    if operation_id is None:
        return HttpResponse("The request was not valid.", status=400, content_type="text/plain")
    raw = _raw_definition(request.POST, kind)
    shared_roles = request.POST.getlist("shared_role")
    filter_id = request.POST.get("filter_id") or None
    revision = request.POST.get("revision") or None
    if revision is not None:
        try:
            revision = int(revision)
        except (TypeError, ValueError):
            return HttpResponse("The request was not valid.", status=400, content_type="text/plain")
    try:
        result = save_filter(
            name=request.POST.get("name", ""),
            report_kind=kind,
            definition=raw,
            shared_roles=shared_roles,
            filter_id=filter_id,
            revision=revision,
            **_context(user, operation_id),
        )
    except Exception as error:
        from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict

        if isinstance(error, CommandDenied):
            return _deny(request, user, "SAVE_INVENTORY_REPORT")
        if isinstance(error, CommandRefused):
            messages = {
                "INVALID_SAVED_FILTER_NAME": "Enter a name of up to 120 characters.",
                "SAVED_FILTER_NAME_EXISTS": "You already have a saved report with that name.",
                "INVALID_SHARED_ROLES": "Share only with roles you hold.",
                "SAVED_FILTER_NOT_FOUND": "That saved report was not found.",
                "STALE_REVISION": "This saved report changed. Reload and try again.",
                "SAVED_FILTER_LIMIT": "You have reached the saved-report limit. Remove one first.",
                "UNKNOWN_REPORT": "Choose a report type.",
                "INVALID_GROUPING": "Choose a valid grouping.",
                "INVALID_SORT": "Choose a valid sort column and direction.",
                "INVALID_FILTER": "Enter valid filter values.",
            }
            return HttpResponse(
                messages.get(error.reason_code, "The saved report could not be saved."),
                status=400,
                content_type="text/plain",
            )
        if isinstance(error, OperationConflict):
            return HttpResponse(
                "That request was already used for different details.",
                status=409,
                content_type="text/plain",
            )
        if isinstance(error, ReportError):
            return HttpResponse(_report_error_message(error), status=400, content_type="text/plain")
        logger.error("saved report failed (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")
    if result.operation_reused:
        return HttpResponse(
            "That request was already used for different details.",
            status=409,
            content_type="text/plain",
        )
    return HttpResponseRedirect(f"/inventory/reports/?saved={result.body['filter_id']}")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["POST"])
def saved_filter_remove(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    operation_id = _operation_id(request.POST.get("operation_id", ""))
    if operation_id is None:
        return HttpResponse("The request was not valid.", status=400, content_type="text/plain")
    revision = request.POST.get("revision") or None
    if revision is not None:
        try:
            revision = int(revision)
        except (TypeError, ValueError):
            return HttpResponse("The request was not valid.", status=400, content_type="text/plain")
    try:
        removed = remove_filter(
            filter_id=request.POST.get("filter_id", ""),
            revision=revision,
            **_context(user, operation_id),
        )
        if removed.operation_reused:
            return HttpResponse(
                "That request was already used for different details.",
                status=409,
                content_type="text/plain",
            )
    except Exception as error:
        from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict

        if isinstance(error, CommandDenied):
            return _deny(request, user, "SAVE_INVENTORY_REPORT")
        if isinstance(error, CommandRefused):
            return HttpResponse(
                "That saved report was not found or changed. Reload and try again.",
                status=400,
                content_type="text/plain",
            )
        if isinstance(error, OperationConflict):
            return HttpResponse(
                "That request was already used for different details.",
                status=409,
                content_type="text/plain",
            )
        logger.error("saved report removal failed (%s)", type(error).__name__)
        return _unavailable(request, "inventory/reports.html")
    return HttpResponseRedirect("/inventory/reports/")
