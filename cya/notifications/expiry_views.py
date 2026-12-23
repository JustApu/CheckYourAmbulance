"""Administration page for expiration warning intervals (SPEC 18.0.0 EXW-4, §3.3; issue #609).

An Administrator sets the agency's default intervals (core) and, for each module the agency has
(Ambulance checks; Inventory from issue #601), that module's override or its return to the
default. The commands in
cya.core.expiry_warnings decide who may act; hiding a form is a convenience only. An empty
Ambulance checks list with "use these days" turns that module's warnings off.
"""

import logging
import re

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.core import admin_pages
from cya.core import expiry_warnings as settings
from cya.core.admin_pages import UNAVAILABLE, context_ids
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, module_is_subscribed

logger = logging.getLogger(__name__)

DENIAL = "CONFIGURE_EXPIRY_WARNINGS"
INVALID = (
    "Enter up to 5 different whole numbers of days from 1 to 365, separated by commas, "
    "for example 90, 30, 7."
)
SCOPES = {
    "default": settings.DEFAULT,
    "vehicle_checks": settings.VEHICLE_CHECKS,
    "inventory": settings.INVENTORY,
}
# Each module override's form: its scope, its page key and the module it belongs to.
MODULE_FORMS = {settings.VEHICLE_CHECKS: "ambulance", settings.INVENTORY: "inventory"}
MODULE_NAMES = {settings.VEHICLE_CHECKS: "Ambulance checks", settings.INVENTORY: "Inventory"}


def _days(text):
    """Parse "90, 30 7" into whole days; None when it is not a list of whole numbers."""
    parts = [part for part in re.split(r"[,\s]+", text.strip()) if part]
    if not all(re.fullmatch(r"[0-9]{1,3}", part) for part in parts):
        return None
    return [int(part) for part in parts]


def _text(days):
    return ", ".join(str(n) for n in days)


@never_cache
@require_http_methods(["GET", "POST"])
def expiry_warning_settings(request):
    allowed, refused = admin_pages.allowed(request, settings.ACTIONS[settings.DEFAULT], DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    subscribed = {
        settings.VEHICLE_CHECKS: module_is_subscribed(VEHICLE_CHECKS),
        settings.INVENTORY: module_is_subscribed(INVENTORY),
    }

    def module_context(scope):
        key = MODULE_FORMS[scope]
        if not subscribed[scope]:
            return {key: False}
        own = settings.override(org, scope)
        return {
            key: True,
            f"{key}_uses_default": own is None,
            f"{key}_days": _text(own or []),
            f"{key}_effective": _text(settings.effective_days(org, scope)),
        }

    def page(status=200, errors=None, saved=None, typed=None):
        typed = typed or {}
        context = {
            "title": "Expiration warnings",
            "default_days": _text(settings.default_days(org)),
            **module_context(settings.VEHICLE_CHECKS),
            **module_context(settings.INVENTORY),
            "operation_id": admin_pages.new_operation_id(),
            "errors": errors or [],
            "saved": saved,
            **typed,
        }
        return render(request, "notifications/expiry_settings.html", context, status=status)

    if request.method == "GET":
        return page(saved="Saved." if request.GET.get("saved") else None)
    operation_id = admin_pages.operation_id_from(request)
    scope = SCOPES.get(request.POST.get("scope", ""))
    if operation_id is None or scope is None:
        return page(400, [INVALID])
    if scope != settings.DEFAULT and not subscribed[scope]:
        return page(400, [f"The agency does not have {MODULE_NAMES[scope]}."])
    use_default = scope != settings.DEFAULT and request.POST.get("source") == "default"
    raw = request.POST.get("days", "")
    days = [] if use_default else _days(raw)
    key = "default" if scope == settings.DEFAULT else MODULE_FORMS[scope]
    typed = {f"{key}_days": raw, "failed": key}
    if scope != settings.DEFAULT:
        typed[f"{key}_uses_default"] = use_default
    if days is None:
        return page(400, [INVALID], typed=typed)
    try:
        settings.set_expiry_warnings(
            scope=scope,
            days=days,
            use_default=use_default,
            **{**context_ids(user), "operation_id": operation_id},
        )
    except settings.ExpiryWarningError as error:
        message = "Those are already the settings." if error.code == "NO_CHANGE" else INVALID
        return page(400, [message], typed=typed)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return page(409, ["This form was already used; try again."])
    except UNAVAILABLE as error:
        logger.error("expiry warning settings unavailable (%s)", type(error).__name__)
        return page(503, ["The change could not be completed; nothing was changed. Try again."])
    return HttpResponseRedirect(reverse("expiry-warning-settings") + "?saved=1")
