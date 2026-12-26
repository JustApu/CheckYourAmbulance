"""The maintenance permissions page and the first page of each module (SPEC 19.0.0 §11.2)."""

import logging

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.models import CustomRole
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.maintenance.access import current_grants, module_groups, user_groups
from cya.maintenance.grants import ACTION, set_role_groups
from cya.maintenance.models import GRANT_MODULES
from cya.routing.modules import VEHICLE_MAINTENANCE, module_is_subscribed
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)

MODULE_LABELS = {
    "vehicle_maintenance": "Vehicle maintenance",
    "equipment_maintenance": "Equipment maintenance",
}
GROUP_LABELS = {
    "view": ("View", "See vehicles or equipment, what is due, and past work."),
    "record_work": ("Record work", "Record work done and meter readings."),
    "manage_rules": ("Manage rules", "Set what work is due, and when."),
    "costs": ("Costs", "See and enter costs and invoices."),
    "contracts": ("Contracts", "See and manage warranties and service contracts."),
    "manage_equipment": ("Manage equipment", "Add equipment, and move or retire it."),
}
ROLE_LABELS = (
    ("ADMINISTRATOR", "Administrator"),
    ("VEHICLE_OFFICER", "Vehicle Officer"),
    ("SUPERVISOR", "Supervisor"),
    ("SUPPLY_OFFICER", "Supply Officer"),
    ("CREW", "Crew"),
)
INVALID = "The form was not valid. Reload the page and try again."
REFUSALS = {
    "STALE_GROUPS": "Someone else changed this role. Check what it has now, then try again.",
    "NO_CHANGE": "The role already has those permissions.",
    "LAST_MAINTENANCE_ACCESS": (
        "At least one active person must keep every permission of the module. "
        "Give them all to another role that someone has, then try again."
    ),
    "CUSTOM_ROLE_NOT_FOUND": "That role is no longer in use.",
}


def _roles(user):
    custom = CustomRole.objects.filter(organization_id=user.organization_id, active=True).order_by(
        "name", "id"
    )
    return [*ROLE_LABELS, *((str(role.pk), role.name) for role in custom)]


def _access_page(request, user, *, status=200, error=None):
    roles = _roles(user)
    modules = []
    for module in GRANT_MODULES:
        if not module_is_subscribed(module):
            continue
        grants = current_grants(str(user.organization_id), module)
        modules.append(
            {
                "key": module,
                "label": MODULE_LABELS[module],
                "groups": [GROUP_LABELS[group] for group in module_groups(module)],
                "roles": [
                    {
                        "id": role_id,
                        "label": label,
                        "groups": [
                            {
                                "key": group,
                                "label": GROUP_LABELS[group][0],
                                "held": role_id in grants[group],
                            }
                            for group in module_groups(module)
                        ],
                        "operation_id": admin_pages.new_operation_id(),
                    }
                    for role_id, label in roles
                ],
            }
        )
    context = {
        "title": "Maintenance permissions",
        "modules": modules,
        "error": error,
        "saved": error is None and request.GET.get("saved") == "1",
    }
    return render(request, "maintenance/access.html", context, status=status)


@never_cache
@require_http_methods(["GET", "POST"])
def maintenance_access(request):
    """MAZ-3: Administrators choose each role's permission groups; one Save per role."""
    allowed, refused = admin_pages.allowed(request, ACTION, "MANAGE_MAINTENANCE_ACCESS")
    if refused:
        return refused
    user, _user_roles = allowed
    if request.method == "GET":
        return _access_page(request, user)
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return _access_page(request, user, status=400, error=INVALID)
    try:
        result = set_role_groups(
            module=request.POST.get("module", ""),
            role_id=request.POST.get("role", ""),
            expected_groups=request.POST.getlist("current"),
            groups=request.POST.getlist("groups"),
            **{**admin_pages.context_ids(user), "operation_id": operation_id},
        )
    except CommandRefused as refusal:
        message = REFUSALS.get(refusal.reason_code)
        status = 409 if message else 400
        return _access_page(request, user, status=status, error=message or INVALID)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return _access_page(request, user, status=409, error=INVALID)
    except admin_pages.UNAVAILABLE as error:
        logger.error("maintenance permissions unavailable (%s)", type(error).__name__)
        return _access_page(
            request,
            user,
            status=503,
            error="The change could not be confirmed. Reload the page before trying again.",
        )
    except ValueError:
        return _access_page(request, user, status=400, error=INVALID)
    if result.operation_reused:
        return _access_page(request, user, status=409, error=INVALID)
    return HttpResponseRedirect(reverse("maintenance-access") + "?saved=1")


@never_cache
@require_GET
def module_home(request, module):
    """The module's first page: what to set up before there is anything to show."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if "view" not in user_groups(user, module):
        return deny_section(request, user, roles, f"VIEW_{module.upper()}")
    context = {
        "title": MODULE_LABELS[module],
        "vehicles": module == VEHICLE_MAINTENANCE,
        "can_manage_vehicles": admin_pages.can(user, roles, "manage_vehicles"),
        "can_manage_access": admin_pages.can(user, roles, ACTION),
    }
    return render(request, "maintenance/home.html", context)
