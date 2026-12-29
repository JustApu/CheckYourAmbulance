"""Administration page for expiration warning intervals (SPEC 18.0.0 EXW-4, §3.3; issue #609).

An Administrator sets the agency's default intervals (core) and, for each module the agency has
(Ambulance checks; Inventory from issue #601; both maintenance modules from issue #813), that module's override or its return to the
default. The commands in
cya.core.expiry_warnings decide who may act; hiding a form is a convenience only. An empty
Ambulance checks list with "use these days" turns that module's warnings off.
"""

import logging
import re
from typing import NamedTuple

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.core import admin_pages
from cya.core import expiry_warnings as settings
from cya.core.admin_pages import UNAVAILABLE, context_ids
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    module_is_subscribed,
)

logger = logging.getLogger(__name__)

DENIAL = "CONFIGURE_EXPIRY_WARNINGS"
INVALID = (
    "Enter up to 5 different whole numbers of days from 1 to 365, separated by commas, "
    "for example 90, 30, 7."
)


class ModuleForm(NamedTuple):
    """One module override's form. ``key`` begins its element ids; ``value`` is what it posts."""

    scope: str
    module: str
    key: str
    name: str
    about: str
    when_empty: str

    @property
    def value(self):
        return self.scope.lower()


_NO_WARNINGS = "shows no warnings"
MODULE_FORMS = (
    ModuleForm(
        settings.VEHICLE_CHECKS,
        VEHICLE_CHECKS,
        "ambulance",
        "Ambulance checks",
        "Seals, sealed kits and the items recorded on them.",
        _NO_WARNINGS,
    ),
    ModuleForm(
        settings.INVENTORY,
        INVENTORY,
        "inventory",
        "Inventory",
        "Stock with an expiration date; an item can also set its own intervals in the catalog.",
        f"{_NO_WARNINGS} unless an item sets its own",
    ),
    ModuleForm(
        settings.VEHICLE_MAINTENANCE,
        VEHICLE_MAINTENANCE,
        "vehicle-maintenance",
        "Vehicle maintenance",
        "Warranties and service contracts of vehicles.",
        _NO_WARNINGS,
    ),
    ModuleForm(
        settings.EQUIPMENT_MAINTENANCE,
        EQUIPMENT_MAINTENANCE,
        "equipment-maintenance",
        "Equipment maintenance",
        "Warranties and service contracts of assets.",
        _NO_WARNINGS,
    ),
)
FORM_OF = {form.value: form for form in MODULE_FORMS}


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

    def module_context(form, failed, typed):
        own = settings.override(org, form.scope)
        shown = {
            "form": form,
            "uses_default": own is None,
            "days": _text(own or []),
            "effective": _text(settings.effective_days(org, form.scope)),
        }
        return {**shown, **typed, "failed": True} if failed == form.value else shown

    def page(status=200, errors=None, saved=None, failed=None, typed=None):
        typed = typed or {}
        default = failed == "default"
        context = {
            "title": "Expiration warnings",
            "default_days": typed["days"] if default else _text(settings.default_days(org)),
            "default_failed": default,
            "modules": [
                module_context(form, failed, typed)
                for form in MODULE_FORMS
                if module_is_subscribed(form.module)
            ],
            "operation_id": admin_pages.new_operation_id(),
            "errors": errors or [],
            "saved": saved,
        }
        return render(request, "notifications/expiry_settings.html", context, status=status)

    if request.method == "GET":
        return page(saved="Saved." if request.GET.get("saved") else None)
    operation_id = admin_pages.operation_id_from(request)
    posted = request.POST.get("scope", "")
    form = FORM_OF.get(posted)
    if operation_id is None or (form is None and posted != "default"):
        return page(400, [INVALID])
    if form and not module_is_subscribed(form.module):
        return page(400, [f"The agency does not have {form.name}."])
    scope = form.scope if form else settings.DEFAULT
    use_default = form is not None and request.POST.get("source") == "default"
    raw = request.POST.get("days", "")
    days = [] if use_default else _days(raw)
    typed = {"days": raw, "uses_default": use_default}
    if days is None:
        return page(400, [INVALID], failed=posted, typed=typed)
    try:
        settings.set_expiry_warnings(
            scope=scope,
            days=days,
            use_default=use_default,
            **{**context_ids(user), "operation_id": operation_id},
        )
    except settings.ExpiryWarningError as error:
        message = "Those are already the settings." if error.code == "NO_CHANGE" else INVALID
        return page(400, [message], failed=posted, typed=typed)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return page(409, ["This form was already used; try again."])
    except UNAVAILABLE as error:
        logger.error("expiry warning settings unavailable (%s)", type(error).__name__)
        return page(503, ["The change could not be completed; nothing was changed. Try again."])
    return HttpResponseRedirect(reverse("expiry-warning-settings") + "?saved=1")
