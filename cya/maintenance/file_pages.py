"""Adding, opening and removing the files of maintenance work (SPEC 19.0.0 PHO-11, issue #809).

The work page and the draft page list the files (``work_pages``). A change that fails shows that
page again with the reason. Every view takes the module from its route. While an Administrator views as another user, and during
troubleshooting access, no file is served (PHO-6).
"""

import logging

from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.core.audit_commands import CommandDenied
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable
from cya.deficiencies.record_uploads import (
    INVALID_UPLOAD,
    add_upload,
    content_of,
    file_response,
)
from cya.maintenance import files as commands
from cya.maintenance import work_forms as forms
from cya.maintenance import work_pages
from cya.maintenance.rule_pages import _forbidden, _open, _save
from cya.maintenance.subjects import scope_for_module
from cya.maintenance.work import current_draft, current_work

logger = logging.getLogger(__name__)
PLAIN = "text/plain; charset=utf-8"


def _viewing_as(request):
    return getattr(request, "cya_view_as_context", None) is not None


def _show(request, user, groups, scope, owner, failed):
    if "draft_id" in owner:
        return work_pages.draft_page(
            request, user, groups, scope, owner["draft_id"], file_failed=failed
        )
    return work_pages.work_page(request, user, groups, scope, owner["work_id"], file_failed=failed)


def _saved(scope, owner):
    page, owner_id = ("draft", "draft_id") if "draft_id" in owner else ("work", "work_id")
    return work_pages._back(scope, page, owner[owner_id])


def _add(request, module, find, **owner):
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, work_pages.RECORD)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    (owner_id,) = owner.values()
    if find(str(user.organization_id), owner_id, scope) is None:
        raise Http404

    refusal, results = [], []

    def run(**values):
        body, failed = _save(
            request,
            user,
            commands.add_file,
            scope=scope,
            refused=forms.refusal,
            result_of=results.append,
            invoice={"1": True, "0": False}.get(request.POST.get("invoice")),
            **owner,
            **values,
        )
        if body is not None:
            return None, 200, results[0]
        status, message, wrong = failed
        refusal.append(wrong)
        return message, status, None

    try:
        error, status = add_upload(request, user.organization_id, run)
    except CommandDenied:
        return _forbidden(request)
    if error is None:
        return _saved(scope, owner)
    if error == INVALID_UPLOAD:
        error = forms.REFUSALS["INVALID_FILE"]
    wrong = refusal[0] if refusal else commands.WorkRefused("INVALID_FILE", "file")
    return _show(request, user, groups, scope, owner, (status, error, wrong))


@never_cache
@require_http_methods(["POST"])
def add_to_draft(request, module, draft_id):
    return _add(request, module, current_draft, draft_id=str(draft_id))


@never_cache
@require_http_methods(["POST"])
def add_to_work(request, module, work_id):
    return _add(request, module, current_work, work_id=str(work_id))


def _state_or_404(user, groups, scope, file_id):
    """The file, for someone who may know of it: an invoice only for the costs group and whoever
    added it (PHO-11)."""
    state = commands.file_state(str(user.organization_id), str(file_id), scope)
    if state is None or not (
        commands.may_open(groups, state) or commands.may_remove(user, groups, state)
    ):
        raise Http404
    return state


@never_cache
@require_http_methods(["GET"])
def file(request, module, file_id):
    """The file's content: a photo in the page or downloaded, a document only downloaded."""
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    try:
        state = _state_or_404(user, groups, scope_for_module(module), file_id)
        if not commands.may_open(groups, state):
            raise Http404
        if state.removed:
            return HttpResponse("This file was removed.", status=410, content_type=PLAIN)
        content = content_of(user.organization_id, state.row)
    except (DatabaseError, PhotoArchiveUnavailable) as failure:
        logger.error("maintenance file unavailable (%s)", type(failure).__name__)
        return HttpResponse(
            "The file can't be loaded just now. Try again later.", status=503, content_type=PLAIN
        )
    return file_response(
        state.row,
        content,
        f"maintenance-file-{state.row.sequence}",
        download=request.GET.get("download") == "1",
    )


@never_cache
@require_http_methods(["POST"])
def change_file(request, module, file_id):
    """Remove or purge a file, or say whether it is an invoice."""
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    if _viewing_as(request):
        return _forbidden(request)
    scope = scope_for_module(module)
    state = _state_or_404(user, groups, scope, file_id)
    row = state.row
    if row.work_id or row.draft.work_id:
        owner = {"work_id": str(row.work_id or row.draft.work_id)}
    else:
        owner = {"draft_id": str(row.draft_id)}
    reason = {"reason": request.POST.get("reason", "")}
    action = {
        "remove": (commands.remove_file, reason),
        "purge": (commands.purge_file, reason),
        "invoice": (commands.mark_file, {"invoice": True}),
        "not-invoice": (commands.mark_file, {"invoice": False}),
    }.get(request.POST.get("do", ""))
    if action is None:
        failed = forms.refusal(commands.WorkRefused("INVALID_REQUEST"))
        return _show(request, user, groups, scope, owner, failed)
    command, values = action
    try:
        body, failed = _save(
            request,
            user,
            command,
            refused=forms.refusal,
            scope=scope,
            file_id=str(file_id),
            **values,
        )
    except CommandDenied:
        return _forbidden(request)
    return _saved(scope, owner) if body else _show(request, user, groups, scope, owner, failed)
