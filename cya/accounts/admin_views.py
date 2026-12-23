"""The Accounts administration page (SPEC 9.0.0 §3.3, TEN-6; issue #365).

An Administrator adds one account, imports several from a CSV file, and turns the agency's
auto-enrollment on or off. Each form posts an operation id rendered into it, so a resubmitted
form replays rather than repeats. The commands in cya.accounts.administration decide who may
act and what is allowed; this page only parses the request and words the outcome. No exception
text reaches the page.
"""

import logging

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts import administration
from cya.accounts.models import Organization, User
from cya.core import admin_pages
from cya.core.admin_pages import UNAVAILABLE, can, context_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict

logger = logging.getLogger(__name__)

DENIAL = "VIEW_ACCOUNT_ADMINISTRATION"
PENDING_LIMIT = 100
STAGES = ("create", "import", "auto_enroll")

REFUSALS = {
    administration.DOMAIN_NOT_VERIFIED: (
        "These addresses are not on one of the agency's verified domains:"
    ),
    administration.EMAIL_IN_USE: (
        "These addresses already belong to an account. Deactivate an old account first if "
        "its address now belongs to someone else:"
    ),
}
UNAVAILABLE_TEXT = "The change could not be completed; nothing was changed. Try again."


def _page(request, user, roles, *, status=200, errors=(), refused=None, form=None, saved=None):
    org = str(user.organization_id)
    domains_unavailable = False
    try:
        domains = administration.verified_domains()
    except DatabaseError as error:
        logger.error("verified domains unavailable (%s)", type(error).__name__)
        domains, domains_unavailable, status = [], True, 503 if status == 200 else status
    pending = list(
        User.objects.filter(organization_id=org, idp_subject__isnull=True, active=True)
        .order_by("email", "id")
        .values("email", "display_name")[: PENDING_LIMIT + 1]
    )
    context = {
        "title": "Accounts",
        "domains": domains,
        "domains_unavailable": domains_unavailable,
        "auto_enroll": Organization.objects.values_list("auto_enroll", flat=True).get(pk=org),
        "can_set_auto_enroll": can(user, roles, administration.AUTO_ENROLL_ACTION),
        "pending": pending[:PENDING_LIMIT],
        "pending_more": len(pending) > PENDING_LIMIT,
        "max_accounts": administration.MAX_ACCOUNTS,
        "max_import_kb": administration.MAX_IMPORT_BYTES // 1024,
        "create_operation_id": admin_pages.new_operation_id(),
        "import_operation_id": admin_pages.new_operation_id(),
        "auto_enroll_operation_id": admin_pages.new_operation_id(),
        "errors": list(errors),
        "refused": refused,
        "form": form or {},
        "saved": saved,
    }
    return render(request, "accounts/administration.html", context, status=status)


def _saved(request):
    created = request.GET.get("created", "")
    if created.isdigit() and 0 < int(created) <= administration.MAX_ACCOUNTS:
        count = int(created)
        return (
            f"Created {count} account{'s' if count != 1 else ''} with the Crew role. Each "
            "can sign in with its Google Workspace account; give other roles on the role page."
        )
    auto_enroll = request.GET.get("auto_enroll")
    if auto_enroll in ("on", "off"):
        return f"Auto-enrollment is now {auto_enroll}."
    return None


def _accounts_from(request, stage):
    if stage == "create":
        return [
            administration.new_account(
                request.POST.get("email", ""), request.POST.get("display_name", "")
            )
        ]
    upload = request.FILES.get("accounts_file")
    if upload is None:
        raise administration.AccountRequestInvalid(["Choose a CSV file to import."])
    if upload.size > administration.MAX_IMPORT_BYTES:
        raise administration.AccountRequestInvalid(
            [f"The file is larger than {administration.MAX_IMPORT_BYTES // 1024} KB."]
        )
    return administration.parse_import(upload.read())


@never_cache
@require_http_methods(["GET", "POST"])
def accounts(request):
    allowed, refused = admin_pages.allowed(request, administration.CREATE_ACTION, DENIAL)
    if refused:
        return refused
    user, roles = allowed
    if request.method == "GET":
        return _page(request, user, roles, saved=_saved(request))
    stage = request.POST.get("stage", "")
    operation_id = admin_pages.operation_id_from(request)
    form = {
        "email": request.POST.get("email", "")[: administration.MAX_EMAIL],
        "display_name": request.POST.get("display_name", "")[: administration.MAX_DISPLAY_NAME],
    }
    if stage not in STAGES or operation_id is None:
        return _page(request, user, roles, status=400, errors=["The form expired. Try again."])
    context = {**context_ids(user), "operation_id": operation_id}
    try:
        if stage == "auto_enroll":
            value = request.POST.get("auto_enroll")
            if value not in ("on", "off"):
                return _page(request, user, roles, status=400, errors=["Choose on or off."])
            result = administration.set_auto_enrollment(enabled=value == "on", **context)
            target = f"?auto_enroll={value}"
        else:
            result = administration.create_accounts(
                accounts=_accounts_from(request, stage), **context
            )
            target = f"?created={result.body['created']}"
    except administration.AccountRequestInvalid as error:
        return _page(request, user, roles, status=400, errors=error.problems, form=form)
    except administration.AccountsRefused as error:
        refused = {"text": REFUSALS[error.reason_code], "emails": error.emails}
        return _page(request, user, roles, status=409, refused=refused, form=form)
    except CommandRefused as error:
        if error.reason_code != administration.NO_CHANGE:
            raise
        current = "on" if request.POST.get("auto_enroll") == "on" else "off"
        return _page(
            request, user, roles, status=409, errors=[f"Auto-enrollment is already {current}."]
        )
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return _page(request, user, roles, status=409, errors=[admin_pages.REUSED], form=form)
    except UNAVAILABLE as error:
        logger.error("account administration unavailable (%s)", type(error).__name__)
        return _page(request, user, roles, status=503, errors=[UNAVAILABLE_TEXT], form=form)
    if result.operation_reused:
        return _page(request, user, roles, status=409, errors=[admin_pages.REUSED], form=form)
    return HttpResponseRedirect(reverse("administration-accounts") + target)
