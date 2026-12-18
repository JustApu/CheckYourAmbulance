"""Inventory import/export pages (SPEC 10.12 IRP-4, issue #605).

Preview is a read-only POST. Confirmation requires the same file again with the preview's state
token, so uploaded content is never stored between requests. Export is a write-free audited
command whose audit snapshot names only the format and counts, not the exported content.
"""

import logging
from uuid import UUID, uuid4

from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import import_planner, imports
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.import_exports import export_kinds, export_records
from cya.inventory.import_planner import build_plan, import_inventory
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

MAX_EXPORT_ROWS = 20_000
MAX_EXPORT_BYTES = 20_000_000

REFUSALS = {
    "STALE_PREVIEW": "The file or inventory changed since the preview. Preview it again.",
    "IMPORT_KEY_CONFLICT": "A row reuses a key for different data. Correct the file and preview again.",
    "DUPLICATE_ROW": "The file contains a duplicate row.",
    "PERMISSION_DENIED": "A row needs a permission you do not have.",
    "CATALOG_ITEM_NOT_FOUND": "A row names an item that is not in this agency.",
    "CATALOG_VARIANT_NOT_FOUND": "A row names a variant that is not in this agency.",
    "LOCATION_NOT_FOUND": "A row names a location that is not in this agency.",
    "SUPPLIER_NOT_FOUND": "A row names a supplier that is not in this agency.",
    "UNIT_NOT_AVAILABLE": "A row names a packaging unit that is not available.",
    "INVALID_RECEIPT_TYPE": "A receipt names an unknown receipt type.",
    "RECEIPT_TYPE_INACTIVE": "A receipt names a deactivated receipt type.",
    "INVALID_HEADER": "A sheet or CSV header does not match the template.",
    "UNSUPPORTED_FILE": "Choose one .xlsx workbook, one .csv template, or one .zip of CSV templates.",
    "XLSX_UNAVAILABLE": "Excel files are not available on this server.",
}
KIND_LABELS = {
    "catalog": "Catalog items",
    "variants": "Variants",
    "locations": "Storage locations",
    "suppliers": "Suppliers",
    "units": "Packaging units",
    "barcodes": "Barcodes",
    "opening_balances": "Opening balances",
    "thresholds": "Thresholds",
    "receipts": "Receipts",
    "receipt_lines": "Receipt lines",
    "counts": "Counts",
    "count_lines": "Count lines",
    "supplier_prices": "Supplier prices",
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request, template="inventory/import.html"):
    return render(
        request,
        template,
        {
            "title": "Inventory import unavailable",
            "error": "The import could not be read. Reload the page and try again.",
            "unavailable": True,
        },
        status=503,
    )


def _may_enter_import(user):
    from cya.inventory import suppliers
    from cya.inventory.receiving import Access

    access = Access(user)
    return (
        suppliers.may_at_root(user, "catalog")
        or suppliers.may_at_root(user, "financial_manage")
        or access.anywhere("manage_storage")
        or access.anywhere("manage_stock")
    )


def _upload(request):
    uploaded = request.FILES.get("file")
    if uploaded is None:
        raise ValueError("file required")
    if uploaded.size > imports.MAX_FILE_BYTES:
        raise ValueError("file too large")
    data = uploaded.read(imports.MAX_FILE_BYTES + 1)
    if len(data) > imports.MAX_FILE_BYTES:
        raise ValueError("file too large")
    return uploaded.name, data


def _operation(request):
    return _operation_id(request)


def _valid_operation_id(value):
    try:
        if UUID(value).version != 4:
            raise ValueError
    except (TypeError, ValueError):
        return None
    return value


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def import_page(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if not _may_enter_import(user):
        return _deny(request, user, "IMPORT_INVENTORY")
    context = {
        "title": "Inventory import",
        "operation_id": str(uuid4()),
        "max_megabytes": imports.MAX_FILE_BYTES // 1_000_000,
    }
    if request.method == "POST":
        action = request.POST.get("action", "preview")
        try:
            filename, data = _upload(request)
            if action == "confirm":
                token = request.POST.get("token", "")
                operation_id = _operation(request)
                context["operation_id"] = operation_id
                error, status, result = _run(
                    request,
                    user,
                    lambda: import_inventory(
                        data=data,
                        filename=filename,
                        token=token,
                        **_context(user, operation_id),
                    ),
                    REFUSALS,
                )
                if status == 403:
                    return _forbidden(request)
                if error is not None:
                    context.update(
                        {
                            "error": error,
                            "status": status,
                            "filename": filename,
                            "token": token,
                            "action": "confirm",
                        }
                    )
                else:
                    context.update(
                        {
                            "applied": True,
                            "result": result.body,
                            "replayed": result.replayed,
                        }
                    )
            else:
                parsed = imports.parse_upload(filename, data)
                plan = build_plan(user_actor(user), parsed)
                context.update(
                    {
                        "filename": filename,
                        "parsed": parsed,
                        "plan": plan,
                        "token": plan.token,
                        "action": "preview",
                    }
                )
        except ValueError:
            context.update(
                {
                    "error": "Choose a non-empty file no larger than the limit.",
                    "action": action,
                }
            )
        except (DatabaseError, AuthorizationUnavailable) as error:
            logger.error("inventory import unavailable (%s)", type(error).__name__)
            return _unavailable(request)
    return render(request, "inventory/import.html", context)


def user_actor(user):
    """The same current roles the command authorizer will lock and use."""
    from cya.authorization.backend import load_state
    from cya.authorization.persistence import DatabaseRoleBackend
    from cya.authorization.policy import Role
    from cya.core.audit_commands import Actor

    roles = frozenset(
        Role.CREW if role == Role.EMT else role
        for role in load_state(DatabaseRoleBackend(), user).grants
    )
    return Actor(user=user, roles=tuple(sorted(role.value for role in roles)))


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def export_page(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        allowed = export_kinds(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory export unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/export.html")
    if not allowed:
        return _deny(request, user, "EXPORT_INVENTORY")
    context = {
        "title": "Inventory export",
        "kinds": [(kind, label) for kind, label in KIND_LABELS.items() if kind in allowed],
        "operation_id": str(uuid4()),
    }
    if request.GET.get("download") != "1":
        return render(request, "inventory/export.html", context)
    selected = [
        kind for kind in imports.IMPORT_ORDER if kind in allowed and request.GET.get(kind) == "1"
    ]
    if "receipts" in selected and "receipt_lines" not in selected:
        selected.append("receipt_lines")
    if "counts" in selected and "count_lines" not in selected:
        selected.append("count_lines")
    if "receipt_lines" in selected and "receipts" not in selected:
        selected.append("receipts")
    if "count_lines" in selected and "counts" not in selected:
        selected.append("counts")
    fmt = request.GET.get("format", "xlsx")
    if fmt not in {"xlsx", "csv"} or not selected:
        context["error"] = "Choose at least one record type and a format."
        return render(request, "inventory/export.html", context, status=400)
    operation_id = _valid_operation_id(request.GET.get("operation_id", ""))
    if operation_id is None:
        context["error"] = "The request was not valid. Reload the page and try again."
        return render(request, "inventory/export.html", context, status=400)
    context["operation_id"] = operation_id
    produced = {}
    read_only_frame = False

    def render_data(records):
        if sum(len(rows) for rows in records.values()) > MAX_EXPORT_ROWS:
            raise import_planner.ImportPlanError("EXPORT_TOO_LARGE")
        if fmt == "xlsx":
            data = imports.render_xlsx(records, in_memory=read_only_frame)
        elif len(records) == 1:
            kind = next(iter(records))
            data = imports.render_csv(kind, records[kind])
        else:
            data = imports.render_csv_zip(records)
        if len(data) > MAX_EXPORT_BYTES:
            raise import_planner.ImportPlanError("EXPORT_TOO_LARGE")
        produced["types"] = {kind: len(rows) for kind, rows in records.items()}
        return data

    def values():
        return {"format": fmt, "types": produced.get("types", {})}

    def build(actor):
        records = export_records(actor.user, selected)
        if not records:
            raise import_planner.ImportPlanError("NOTHING_TO_EXPORT")
        data = render_data(records)
        produced["data"] = data
        from cya.core.audit_commands import Plan

        return Plan(
            response_body={"exported": True, **values()},
            apply=lambda receipt, current: None,
            target_type="ORGANIZATION",
            target_id=str(actor.user.organization_id),
            new_snapshot={"schema_version": 1, "values": values()},
        )

    from cya.view_as.context import current as view_as
    from cya.view_as.context import current_offboarding

    offboarding = current_offboarding()
    viewing_as = view_as()
    read_only_frame = offboarding is not None or viewing_as is not None
    if read_only_frame:
        # The agency database is read-only in these frames. Record the successful export in
        # routing's audit and delivery outbox instead of opening an agency command.
        try:
            from django.db import transaction

            from cya.routing.audit import RoutingActor, record_change

            records = export_records(user, selected)
            if not records:
                raise import_planner.ImportPlanError("NOTHING_TO_EXPORT")
            produced["data"] = render_data(records)
            if offboarding is not None:
                actor = RoutingActor.agency_user(str(user.pk))
                agency_id = offboarding.agency_id
            else:
                actor = RoutingActor.system_admin(viewing_as.administrator_id)
                agency_id = viewing_as.agency_id
            with transaction.atomic(using="routing"):
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action="INVENTORY_EXPORT",
                    target=None,
                    prior=None,
                    new={"format": fmt, "types": selected},
                    agency=agency_id,
                )
        except import_planner.ImportPlanError as error:
            context["error"] = (
                "The export is too large. Choose fewer record types."
                if error.args and error.args[0] == "EXPORT_TOO_LARGE"
                else "There is nothing to export for that selection."
            )
            return render(request, "inventory/export.html", context, status=400)
        except Exception as error:
            from cya.routing.audit import OperationConflict

            if isinstance(error, OperationConflict):
                context["error"] = "That request was already used for different details."
                return render(request, "inventory/export.html", context, status=409)
            logger.exception("offboarding inventory export failed")
            context["error"] = "The export could not be prepared. Reload the page and try again."
            return render(request, "inventory/export.html", context, status=503)
    else:
        try:
            from cya.authorization.persistence import digest
            from cya.core.audit_commands import run_command
            from cya.inventory.commands import authorizer

            result = run_command(
                organization_id=str(user.organization_id),
                operation_id=operation_id,
                command_type="INVENTORY_EXPORT",
                request_digest=digest({"format": fmt, "types": selected}),
                correlation_id=str(uuid4()),
                request_attempt_id=str(uuid4()),
                authorize=authorizer(str(user.organization_id), str(user.pk)),
                prepare=build,
            )
        except import_planner.ImportPlanError as error:
            context["error"] = (
                "The export is too large. Choose fewer record types."
                if error.args and error.args[0] == "EXPORT_TOO_LARGE"
                else "There is nothing to export for that selection."
            )
            return render(request, "inventory/export.html", context, status=400)
        except Exception as error:
            from cya.core.audit_commands import CommandDenied, OperationConflict

            if isinstance(error, CommandDenied):
                return _forbidden(request)
            if isinstance(error, OperationConflict):
                context["error"] = "That request was already used for different details."
                return render(request, "inventory/export.html", context, status=409)
            logger.error("inventory export failed (%s)", type(error).__name__)
            context["error"] = "The export could not be prepared. Reload the page and try again."
            return render(request, "inventory/export.html", context, status=503)
        if result.operation_reused:
            context["error"] = "That request was already used for different details."
            return render(request, "inventory/export.html", context, status=409)
        if "data" not in produced:
            records = export_records(user, selected)
            if not records:
                context["error"] = "There is nothing to export for that selection."
                return render(request, "inventory/export.html", context, status=400)
            produced["data"] = render_data(records)
    extension = "xlsx" if fmt == "xlsx" else "csv" if len(produced["types"]) == 1 else "zip"
    content_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if extension == "xlsx"
        else "text/csv"
        if extension == "csv"
        else "application/zip"
    )
    response = HttpResponse(produced["data"], content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="inventory-export.{extension}"'
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def import_templates(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if not _may_enter_import(user):
        return _deny(request, user, "IMPORT_INVENTORY")
    fmt = request.GET.get("format", "xlsx")
    if fmt not in {"xlsx", "csv"}:
        return HttpResponse("Unsupported template format.", status=400, content_type="text/plain")
    from cya.view_as.context import current_frame

    data = imports.render_templates(fmt=fmt, in_memory=current_frame() is not None)
    extension = "xlsx" if fmt == "xlsx" else "zip"
    response = HttpResponse(data)
    response["Content-Disposition"] = (
        f'attachment; filename="inventory-import-templates.{extension}"'
    )
    response["Cache-Control"] = "no-store"
    return response
