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
        "add or find a vehicle, then set up its compartments, kits, checklists and files.",
        "manage_vehicles",
    ),
    (
        "kit-library",
        "Kit definition files",
        "export or import kit definitions, and download blank templates.",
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
        "kit-definitions",
        "Kit definitions",
        "define what each kit type contains, for every kit of that type.",
        "manage_kit_definitions",
    ),
    (
        "kit-instance-locations",
        "Physical kits",
        "create kits, find any kit, and place it on a vehicle or in stock.",
        "manage_kit_assignment",
    ),
    (
        "seal-audit-programs",
        "Kit and cabinet audits",
        "Set up scheduled or random seal audits, and exempt a kit or cabinet for a time.",
        "manage_kit_audit_programs",
    ),
    (
        "checklist-templates",
        "Checklists",
        "find, create, edit and publish checklists across all vehicles.",
        "draft_edit_template",
    ),
)


# The landing page's groups in the order an agency sets itself up (issue #894): its people, its
# vehicles and kits, the definitions they share, the rules for checking them, then the system.
# One vehicle's own settings are on that vehicle's page, and only there.
ADMINISTRATION_GROUPS = (
    (
        "people",
        "People",
        "Who can sign in, and who can do what.",
        ("administration-accounts", "administration-roles", "maintenance-access"),
    ),
    (
        "vehicles",
        "Vehicles and physical kits",
        "The actual vehicles and kits. Open a vehicle for its own compartments, kits and checklists.",
        ("vehicle-admin-list", "kit-instance-locations"),
    ),
    (
        "definitions",
        "Shared definitions",
        "What kits, checklists and problem reports contain, for every vehicle.",
        (
            "kit-definitions",
            "kit-library",
            "checklist-templates",
            "item-alternate-names",
            "deficiency-configuration",
        ),
    ),
    (
        "rules",
        "Schedules and rules",
        "When checks are due, and the limits that apply to every vehicle.",
        (
            "check-schedules",
            "seal-audit-programs",
            "expiry-warning-settings",
            "inspection-session-settings",
            "crew-assignment-settings",
        ),
    ),
    (
        "system",
        "System",
        "Email, and access by the system's administrators.",
        ("mail-relay", "system-administrator-access"),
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
