"""Shell pages: the home page, the Administration landing page and the 403 page.

Each section is enforced on the server: a signed-out visitor is sent to
sign-in, and a signed-in user without a permitted role gets 403 (SPEC 3.2),
whatever the navigation shows.
"""

import logging

from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, get_backend
from cya.authorization.guard import AuditUnavailable, Denial, PermissionDenied, record_denial
from cya.authorization.policy import permitted
from cya.routing.registries import registered_objects
from cya.shell import navigation

logger = logging.getLogger(__name__)


def deny_section(request, user, roles, action):
    """Audit a refused section view, then answer 403 (503 if the audit fails)."""
    try:
        record_denial(
            PermissionDenied(
                Denial(
                    str(user.organization_id),
                    str(user.pk),
                    tuple(sorted(roles)),
                    action,
                    "FORBIDDEN",
                )
            ),
            get_backend().record_denial,
        )
    except (AuthorizationUnavailable, AuditUnavailable):
        return JsonResponse({"code": "AUTHORIZATION_UNAVAILABLE"}, status=503)
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


# The administration pages and the action each needs (SPEC 3.3); the landing page lists only
# those the user may open, and every page still checks its own action on the server.
ADMINISTRATION_LINKS = (
    (
        "system-administrator-access",
        "System administrator access",
        "see when the system's administrators opened troubleshooting access, and why.",
        None,
    ),
    (
        "administration-roles",
        "Role administration",
        "grant or revoke a role and review the role history.",
        None,
    ),
    (
        "maintenance-access",
        "Maintenance permissions",
        "choose what each role may see and do in Vehicle and Equipment maintenance.",
        None,
    ),
    (
        "administration-accounts",
        "Accounts",
        "add or import accounts on the agency's domains, and turn auto-enrollment on or off.",
        "create_import_user_accounts",
    ),
    (
        "vehicle-admin-list",
        "Vehicles",
        "add, search, rename, deactivate, reactivate and duplicate vehicles.",
        "manage_vehicles",
    ),
    (
        "kit-library",
        "Kit library",
        "kit definitions, templates, export and import.",
        "export_configuration",
    ),
    (
        "mail-relay",
        "Outgoing mail",
        "set the relay for operations alerts and email, and send a test message.",
        "configure_notifications",
    ),
    (
        "crew-assignment-settings",
        "Crew assignments",
        "set the longest a vehicle crew assignment may run.",
        "configure_schedules_thresholds_notifications",
    ),
    (
        "item-alternate-names",
        "Item alternate names",
        "add or remove other names crews may search for an item, such as BVM.",
        "manage_item_alternate_names",
    ),
    (
        "expiry-warning-settings",
        "Expiration warnings",
        "set how many days before expiry seals and items are shown as expiring soon.",
        "configure_notifications",
    ),
    (
        "inspection-session-settings",
        "Inspection sessions",
        "set how long an inspection can be resumed after it starts.",
        "set_inspection_resume_limit",
    ),
    (
        "deficiency-configuration",
        "Deficiency categories and severity",
        "manage reporting categories and severity levels, and review their history.",
        "configure_deficiency_categories_severities",
    ),
    (
        "check-schedules",
        "Check schedules",
        "set when vehicle checks are due, and how early and late they may be done.",
        "configure_schedules_thresholds_notifications",
    ),
    (
        "vehicle-files",
        "Vehicle files",
        "export and import one vehicle's VIN, compartments, items and kit list.",
        "export_configuration",
    ),
    (
        "kit-definitions",
        "Kit definitions",
        "Define what each kit type contains; create, edit, duplicate, publish and deactivate it.",
        "manage_kit_definitions",
    ),
    (
        "kit-instance-inventory",
        "Physical kit inventory",
        "Create and label individual physical kits before assigning them to a vehicle.",
        "manage_kit_assignment",
    ),
    (
        "kit-instance-locations",
        "Find and move physical kits",
        "Search every physical kit and move it to stock or another vehicle in one step.",
        "manage_kit_assignment",
    ),
    (
        "seal-audit-programs",
        "Kit and cabinet audits",
        "Set up scheduled or random seal audits, and exempt a kit or cabinet for a time.",
        "manage_kit_audit_programs",
    ),
    (
        "kit-instance-vehicles",
        "Assign physical kits",
        "Assign an existing physical kit from stock to a vehicle and compartment.",
        "manage_kit_assignment",
    ),
    (
        "checklist-templates",
        "Checklist templates",
        "create, edit, duplicate and publish checklist templates.",
        "draft_edit_template",
    ),
    (
        "position-vehicles",
        "Compartments and systems",
        "add, rename, reorder and retire a vehicle's positions.",
        "manage_vehicle_positions",
    ),
)


# The landing page's groups, in order, and each group's pages in task order (issue #194):
# people, then a vehicle's setup, then kits, then settings for the whole system.
ADMINISTRATION_GROUPS = (
    (
        "people",
        "People",
        "Who can sign in, and who can do what.",
        ("administration-accounts", "administration-roles", "maintenance-access"),
    ),
    (
        "vehicles",
        "Vehicles",
        "Vehicles, their compartments and systems, and their checklists.",
        (
            "vehicle-admin-list",
            "position-vehicles",
            "checklist-templates",
            "check-schedules",
            "item-alternate-names",
            "vehicle-files",
        ),
    ),
    (
        "kits",
        "Kits",
        "Define kit contents, create physical units, assign them to vehicles, then use the shared library.",
        (
            "kit-definitions",
            "kit-instance-inventory",
            "kit-instance-locations",
            "kit-instance-vehicles",
            "kit-library",
            "seal-audit-programs",
        ),
    ),
    (
        "system",
        "System",
        "Settings for the whole system.",
        (
            "mail-relay",
            "crew-assignment-settings",
            "inspection-session-settings",
            "expiry-warning-settings",
            "deficiency-configuration",
            "system-administrator-access",
        ),
    ),
)


def administration_link_names(user, roles):
    """The administration pages the user may open, by URL name."""
    return {
        name
        for name, _label, _description, action in ADMINISTRATION_LINKS
        # SPEC 16.0.0 TEN-7 (issue #541): no link to a module the agency does not have.
        if navigation.route_available(name)
        and (
            navigation.ADMINISTRATOR in roles
            if action is None
            else permitted(action, str(user.pk), roles)
        )
    }


def _module_administration(user):
    """The configuration pages of the modules, and whether they could not be read (issue #789)."""
    groups = []
    try:
        for _key, pages in registered_objects("ADMINISTRATION_PAGES"):
            groups.extend(pages(user))
    except (AuthorizationUnavailable, DatabaseError, ValueError) as exc:
        logger.error("module administration unavailable (%s)", type(exc).__name__)
        return [], True
    return groups, False


@never_cache
@require_GET
def administration(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    section = navigation.section_by_key("administration")
    roles = navigation.roles_for(user)
    module_groups, unavailable = _module_administration(user)
    if not section.roles & roles and not module_groups:
        return deny_section(request, user, roles, "VIEW_ADMINISTRATION")
    allowed = administration_link_names(user, roles)
    links = {
        name: {"url_name": name, "label": label, "description": description}
        for name, label, description, _action in ADMINISTRATION_LINKS
        if name in allowed
    }
    groups = [
        {
            "key": key,
            "label": label,
            "summary": summary,
            "links": [links[name] for name in names if name in links],
        }
        for key, label, summary, names in ADMINISTRATION_GROUPS
    ]
    groups = [group for group in groups if group["links"]] + module_groups
    return render(
        request,
        "shell/administration.html",
        {"title": section.label, "groups": groups, "unavailable": unavailable},
    )


@never_cache
@require_GET
def home(request):
    if request.cya_user is None:
        return sign_in_redirect(request)
    from cya.shell import home as home_screen

    crew_saved, crew_error = home_screen.crew_message(request, request.cya_user)
    return render(
        request,
        "shell/home.html",
        {
            "title": "Check Your Ambulance",
            "home": home_screen.build(request.cya_user),
            "crew_saved": crew_saved,
            "crew_error": crew_error,
        },
    )
