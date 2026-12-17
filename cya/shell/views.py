"""Shell pages: the home page, the Administration landing page and the 403 page.

Each section is enforced on the server: a signed-out visitor is sent to
sign-in, and a signed-in user without a permitted role gets 403 (SPEC 3.2),
whatever the navigation shows.
"""

from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, get_backend
from cya.authorization.guard import AuditUnavailable, Denial, PermissionDenied, record_denial
from cya.authorization.policy import permitted
from cya.shell import navigation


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
        ("administration-accounts", "administration-roles"),
    ),
    (
        "vehicles",
        "Vehicles",
        "Vehicles, their compartments and systems, and their checklists.",
        (
            "vehicle-admin-list",
            "position-vehicles",
            "checklist-templates",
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


@never_cache
@require_GET
def administration(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    section = navigation.section_by_key("administration")
    roles = navigation.roles_for(user)
    if not section.roles & roles:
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
    groups = [group for group in groups if group["links"]]
    return render(request, "shell/administration.html", {"title": section.label, "groups": groups})


@never_cache
@require_GET
def home(request):
    if request.cya_user is None:
        return sign_in_redirect(request)
    from cya.operations.crew_views import message_for
    from cya.shell import home as home_screen

    crew_saved, crew_error = message_for(request, request.cya_user)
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


@never_cache
@require_GET
def inventory(request):
    """Inventory module landing page; feature screens are added by their own issues."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if not roles and not navigation.has_custom_inventory_role(user):
        return deny_section(request, user, roles, "VIEW_INVENTORY")
    from cya.inventory.access import current_entries, current_role_ids, resolve_access

    try:
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=user.organization_id, role_ids=inventory_roles
        )
        can_manage_access = resolve_access(
            role_ids=inventory_roles,
            permission="manage_access",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed or any(
            entry.role_id in inventory_roles
            and entry.permission == "manage_access"
            and entry.effect == "ALLOW"
            and entry.location_id is not None
            for entry in inventory_entries
        )
        can_use_catalog = resolve_access(
            role_ids=inventory_roles,
            permission="catalog",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        can_use_directory = resolve_access(
            role_ids=inventory_roles,
            permission="directory",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        from cya.inventory.cost_views import _financial_locations
        from cya.inventory.receiving import Access
        from cya.inventory.scanning import Viewer
        from cya.inventory.stock import allowed_at_root, viewable_location_ids

        can_view_stock = bool(viewable_location_ids(user)) or allowed_at_root(user, "view_stock")
        can_view_value = bool(_financial_locations(user)) or allowed_at_root(user, "financial_view")
        # Discrepancies are readable wherever stock is (IAZ-5).
        can_view_discrepancies = can_view_stock
        can_scan = Viewer(user).may_scan()
        # Receiving (#587): with manage stock or view stock somewhere, or at the agency root.
        can_receive = (
            can_view_stock
            or Access(user).anywhere("manage_stock")
            or allowed_at_root(user, "manage_stock")
        )
        # Transfers (#591): as receiving, with manage stock or view stock somewhere, or at the
        # agency root.
        can_transfer = can_receive
        # Withdrawals (#590): with withdraw or view stock somewhere, or at the agency root.
        can_withdraw = (
            can_view_stock or Access(user).anywhere("withdraw") or allowed_at_root(user, "withdraw")
        )
        # Dispositions (#594): with adjust or view stock somewhere, or at the agency root.
        can_dispose = (
            can_view_stock or Access(user).anywhere("adjust") or allowed_at_root(user, "adjust")
        )
        # Custom withdrawal destinations and disposition reasons are inventory settings (MOV-4,
        # MOV-11). Returns (#593) need manage stock or view stock somewhere.
        can_return = can_receive
        # Custom withdrawal destinations are inventory settings at the agency root (MOV-4).
        can_manage_destinations = resolve_access(
            role_ids=inventory_roles,
            permission="inventory_settings",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        # Counts (#598): with view stock somewhere. Counting needs manage stock and view stock
        # at the same location (CNT-1, IAZ-1); manage stock includes view stock (#686) unless
        # view stock is denied there.
        can_count = can_view_stock
        from cya.inventory.property import Access as PropertyAccess

        can_use_property = PropertyAccess(user).anywhere("property")
    except (DatabaseError, ValueError):
        can_manage_access = can_use_catalog = can_use_directory = False
        can_view_stock = can_view_value = can_view_discrepancies = can_scan = can_receive = False
        can_use_property = can_withdraw = can_manage_destinations = can_dispose = False
        can_use_property = can_withdraw = can_manage_destinations = can_count = False
        can_return = can_transfer = False
    return render(
        request,
        "shell/inventory.html",
        {
            "title": "Inventory",
            "can_manage_inventory_access": can_manage_access,
            "can_use_catalog": can_use_catalog,
            "can_use_directory": can_use_directory,
            "can_view_stock": can_view_stock,
            "can_view_value": can_view_value,
            "can_receive": can_receive,
            "can_withdraw": can_withdraw,
            "can_dispose": can_dispose,
            "can_transfer": can_transfer,
            "can_return": can_return,
            "can_manage_destinations": can_manage_destinations,
            "can_count": can_count,
            "can_view_discrepancies": can_view_discrepancies,
            "can_scan": can_scan,
            "can_use_property": can_use_property,
        },
    )
