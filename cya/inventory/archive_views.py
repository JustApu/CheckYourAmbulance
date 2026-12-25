"""The inventory archive settings page (SPEC 10.12 IRP-5, issue #606).

The page needs *inventory settings* at the agency root. It sets each record type's rule, places
and releases legal holds, and restores or archives records, through ``cya.inventory.archive``,
which checks the grant again.
"""

import logging
import uuid

from django.db import DatabaseError
from django.db.models import Exists, OuterRef
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import archive
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import MAX_ARCHIVE_MONTHS, MAX_ARCHIVE_REASON, ArchiveEvent
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
TEMPLATE = "inventory/archive.html"
MAX_SHOWN = 200
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    "INVALID_RECORD_TYPE": INVALID_REQUEST,
    "INVALID_MONTHS": f"Enter a whole number of months from 1 to {MAX_ARCHIVE_MONTHS}, or leave "
    "it empty to keep records indefinitely.",
    "INVALID_REASON": f"Give a reason of at most {MAX_ARCHIVE_REASON} characters.",
    "STALE_REVISION": "Someone else changed that rule. Reload the page and try again.",
    "NO_CHANGE": "That is already the rule in force.",
    "RECORD_NOT_FOUND": "No record of that type has that ID.",
    "HOLD_NOT_FOUND": "That hold was not found.",
    "HOLD_RELEASED": "That hold was already released.",
    "RECORD_NOT_FINISHED": "Only a finished record can be archived.",
    "LEGAL_HOLD": "That record is under a legal hold.",
    "OPEN_WORK": "That record still has open work, so it cannot be archived.",
    "ALREADY_ARCHIVED": "That record is already archived.",
    "NOT_ARCHIVED": "That record is not archived.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_ARCHIVE")


def _unavailable(request):
    return render(
        request,
        TEMPLATE,
        {
            "title": "Archive unavailable",
            "error": "The archive settings could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _months(value):
    """(valid, months): empty means indefinitely."""
    value = (value or "").strip()
    if not value:
        return True, None
    if not value.isascii() or not value.isdigit() or len(value) > 4:
        return False, None
    return True, int(value)


def _command(request, user):
    """The posted action as a callable, or None when the form is not valid."""
    post = request.POST
    action = post.get("action")
    record_type = post.get("record_type", "")

    def context():
        return _context(user, _operation_id(request))

    if action == "rule":
        valid, months = _months(post.get("after_months"))
        revision = post.get("revision", "")
        if not valid or not revision.isascii() or not revision.isdigit() or len(revision) > 9:
            return None
        return lambda: archive.set_rule(
            record_type=record_type, after_months=months, revision=int(revision), **context()
        )
    if action == "hold":
        return lambda: archive.place_hold(
            record_type=record_type,
            record_id=post.get("record_id", "").strip(),
            reason=post.get("reason", ""),
            **context(),
        )
    if action == "release":
        return lambda: archive.release_hold(
            hold_id=post.get("hold_id", ""), reason=post.get("reason", ""), **context()
        )
    if action == "restore":
        return lambda: archive.restore_record(
            record_type=record_type,
            record_id=post.get("record_id", ""),
            reason=post.get("reason", ""),
            **context(),
        )
    if action == "archive":
        return lambda: archive.archive_record(
            record_type=record_type, record_id=post.get("record_id", "").strip(), **context()
        )
    return None


def _page_data(organization_id):
    rules = archive.current_rules(organization_id)
    types = []
    for key, spec in archive.TYPES.items():
        rule = rules.get(key)
        types.append(
            {
                "key": key,
                "label": spec.label,
                "months": rule.after_months if rule else None,
                "revision": rule.revision if rule else 0,
            }
        )
    holds = archive.active_holds(organization_id)
    for hold in holds:
        hold.label = archive.TYPES[hold.record_type].label
    archived = []
    for key, spec in archive.TYPES.items():
        # One per record: its latest ARCHIVED event, chosen before the page limit applies.
        later = ArchiveEvent.objects.filter(
            organization_id=organization_id,
            record_type=key,
            record_id=OuterRef("record_id"),
            sequence__gt=OuterRef("sequence"),
        )
        events = (
            ArchiveEvent.objects.filter(
                organization_id=organization_id, record_type=key, event_type="ARCHIVED"
            )
            .exclude(Exists(later))
            .order_by("-recorded_at", "-id")[: MAX_SHOWN + 1]
        )
        for event in events:
            event.label = spec.label
            event.url = reverse(spec.url_name, args=[event.record_id])
            archived.append(event)
    archived.sort(key=lambda found: (found.recorded_at, str(found.pk)), reverse=True)
    return types, holds, archived[:MAX_SHOWN], len(archived) > MAX_SHOWN


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def archive_settings(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not archive.may_manage(user):
            return _deny(request, user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("archive settings unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    error, status = None, 200
    if request.method == "POST":
        command = _command(request, user)
        if command is None:
            is_rule = request.POST.get("action") == "rule"
            error, status = REFUSALS["INVALID_MONTHS"] if is_rule else INVALID_REQUEST, 400
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                return HttpResponseRedirect(reverse("inventory-archive") + "?saved=1")
            status = refused
    try:
        types, holds, archived, more = _page_data(user.organization_id)
    except DatabaseError:
        logger.error("archive settings unavailable")
        return _unavailable(request)
    return render(
        request,
        TEMPLATE,
        {
            "title": "Archive and legal holds",
            "types": types,
            "holds": holds,
            "archived": archived,
            "more": more,
            "max_months": MAX_ARCHIVE_MONTHS,
            "max_reason": MAX_ARCHIVE_REASON,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
