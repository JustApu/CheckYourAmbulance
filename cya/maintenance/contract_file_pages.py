"""Upload, open and manage contract files through the scoped MCO-6 projection."""

import logging

from django.db import DatabaseError
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.authorization.policy import Role
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable
from cya.deficiencies.record_uploads import (
    FILE_WARNING,
    INVALID_UPLOAD,
    MAX_FILE_BYTES,
    add_upload,
    content_of,
    file_response,
)
from cya.maintenance import contract_files as commands
from cya.maintenance import contract_pages, contracts
from cya.maintenance.models import MAX_FILES
from cya.maintenance.rule_pages import _forbidden, _open, _save, _url
from cya.maintenance.subjects import scope_for_module
from cya.shell import navigation

logger = logging.getLogger(__name__)
PLAIN = "text/plain; charset=utf-8"
CONTRACTS = "contracts"
ABOUT_LABELS = {"vehicle": "Vehicles", "asset": "Equipment", "both": "Both modules"}


def _viewing_as(request):
    return getattr(request, "cya_view_as_context", None) is not None


def file_context(request, user, module, view, *, at=None, failed=None):
    """Rows contain only files the file projection says this user may know about."""
    scope = scope_for_module(module)
    entries = []
    administrator = Role.ADMINISTRATOR in navigation.roles_for(user)
    for row in commands.contract_files(user, scope, view.id):
        if at is not None and row.added_at > at:
            continue
        state = commands.open_contract_file(user, scope, view.id, row.id)
        may_open = (
            state is not None
            and row.removed_at is None
            and row.purged_at is None
            and not _viewing_as(request)
        )
        removed_at = (
            row.removed_at if at is None or row.removed_at is None or row.removed_at <= at else None
        )
        purged_at = (
            row.purged_at if at is None or row.purged_at is None or row.purged_at <= at else None
        )
        entries.append(
            {
                "id": row.id,
                "kind": row.kind,
                "about": ABOUT_LABELS[row.about],
                # A file owner may list and remove their own invoice without cost access.
                # Do not reveal a later invoice mark to someone who cannot open it.
                "invoice": row.invoice if may_open else False,
                "added_at": row.added_at,
                "added_by": row.added_by,
                "removed_at": removed_at,
                "removed_by": row.removed_by if removed_at else "",
                "reason": row.reason if removed_at else "",
                "purged_at": purged_at,
                "may_open": may_open and removed_at is None and purged_at is None,
                "may_remove": removed_at is None
                and "remove" in row.can
                and at is None
                and not _viewing_as(request),
                "may_mark": removed_at is None
                and "mark" in row.can
                and at is None
                and not _viewing_as(request),
                "may_purge": bool(
                    administrator
                    and removed_at
                    and not purged_at
                    and at is None
                    and not _viewing_as(request)
                ),
                "url": _url(module, "contract-file", view.id, row.id),
                "operation_ids": {
                    action: admin_pages.new_operation_id()
                    for action in ("remove", "mark", "purge")
                },
            }
        )
    return {
        "contract_files": entries,
        "file_about_choices": tuple(
            (choice, ABOUT_LABELS[choice]) for choice in commands.may_add_about(user, view)
        )
        if at is None
        else (),
        "can_add_contract_file": at is None
        and bool(commands.may_add_about(user, view))
        and not _viewing_as(request),
        "file_error": failed[1] if failed else "",
        "file_error_field": getattr(failed[2], "field", None) if failed else None,
        "file_operation_id": admin_pages.new_operation_id(),
        "file_max_mb": MAX_FILE_BYTES // 1_000_000,
        "file_max_count": MAX_FILES,
        "file_form_about": (
            request.POST.get("about", "")
            if failed and request.method == "POST"
            else commands.may_add_about(user, view)[0]
            if commands.may_add_about(user, view)
            else ""
        ),
        "file_form_invoice": request.POST.get("invoice", "")
        if failed and request.method == "POST"
        else "",
        "file_warning": FILE_WARNING,
    }


def _refusal(refused):
    labels = {
        "INVALID_FILE": "This file type or file size is not accepted.",
        "INVOICE_NOT_SAID": "Say whether this file is an invoice.",
        "FILE_NOT_FOUND": "This file is not available.",
        "FILE_REMOVED": "This file has already been removed.",
        "FILE_NOT_REMOVED": "Only a removed file can be purged.",
        "FILE_PURGED": "This file has already been purged.",
        # The limit includes files hidden by MCO-6, so never describe its count.
        "FILE_LIMIT_REACHED": "The file could not be added. Check the coverage and try again.",
    }
    message = labels.get(refused.reason_code, "Check the file action and try again.")
    return (
        (409 if refused.reason_code in {"FILE_REMOVED", "FILE_PURGED"} else 400),
        message,
        refused,
    )


@never_cache
@require_http_methods(["POST"])
def add_to_contract(request, module, contract_id):
    scope = scope_for_module(module)
    user, _groups, refused = _open(request, module, CONTRACTS)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    view = contracts.contract_view(user, scope, str(contract_id))
    if view is None:
        raise Http404
    result, failures = [], []

    def run(**values):
        about = request.POST.get("about", "")
        invoice = {"1": True, "0": False}.get(request.POST.get("invoice", ""))
        body, failed = _save(
            request,
            user,
            commands.add_contract_file,
            refused=_refusal,
            result_of=result.append,
            scope=scope,
            contract_id=str(contract_id),
            about=about,
            invoice=invoice,
            **values,
        )
        if body is not None:
            return None, 201, result[0]
        message, status, wrong = failed[1], failed[0], failed[2]
        failures.append(wrong)
        return message, status, None

    try:
        error, status = add_upload(request, user.organization_id, run)
    except CommandDenied:
        return _forbidden(request)
    if error is None:
        return HttpResponseRedirect(_url(module, "contract", contract_id) + "?saved=1")
    error = "This file could not be accepted." if error == INVALID_UPLOAD else error
    wrong = failures[0] if failures else contracts.ContractRefused("INVALID_FILE", "file")
    return contract_pages._contract_detail(
        request, module, contract_id, file_failed=(status, error, wrong)
    )


@never_cache
@require_http_methods(["GET"])
def contract_file(request, module, contract_id, file_id):
    scope = scope_for_module(module)
    user, _groups, refused = _open(request, module, CONTRACTS)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    state = commands.open_contract_file(user, scope, str(contract_id), str(file_id))
    if state is None:
        raise Http404
    if state.removed:
        return HttpResponse("This file was removed.", status=410, content_type=PLAIN)
    try:
        content = content_of(user.organization_id, state.row)
    except (DatabaseError, PhotoArchiveUnavailable) as failure:
        logger.error("maintenance contract file unavailable (%s)", type(failure).__name__)
        return HttpResponse(
            "The file can't be loaded just now. Try again later.",
            status=503,
            content_type=PLAIN,
        )
    return file_response(
        state.row, content, "maintenance-contract-file", download=request.GET.get("download") == "1"
    )


@never_cache
@require_http_methods(["POST"])
def change_contract_file(request, module, contract_id, file_id):
    scope = scope_for_module(module)
    user, _groups, refused = _open(request, module, CONTRACTS)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    action = request.POST.get("do", "")
    invoice = {"invoice": True, "not-invoice": False}.get(action)
    if action == "remove":
        command, values = commands.remove_contract_file, {"reason": request.POST.get("reason", "")}
    elif action == "purge":
        command, values = commands.purge_contract_file, {"reason": request.POST.get("reason", "")}
    elif action in {"invoice", "not-invoice"}:
        command, values = commands.mark_contract_file, {"invoice": invoice}
    else:
        command, values = None, {}
    if command is None:
        wrong = contracts.ContractRefused("INVALID_CONTRACT", "file")
        return contract_pages._contract_detail(
            request, module, contract_id, file_failed=_refusal(wrong)
        )
    try:
        body, failed = _save(
            request,
            user,
            command,
            refused=_refusal,
            scope=scope,
            contract_id=str(contract_id),
            file_id=str(file_id),
            **values,
        )
    except CommandDenied:
        return _forbidden(request)
    if body is not None:
        return HttpResponseRedirect(_url(module, "contract", contract_id) + "?saved=1")
    return contract_pages._contract_detail(request, module, contract_id, file_failed=failed)
