"""Navigation for the application shell, filtered by the signed-in user's roles.

SECTIONS is the access table: each section page checks it on the server. TABS and MORE are
what the navigation shows (issue #194): Home and subscribed module pages, Inspect, Problems,
Vehicles and Inventory, with Administration under More for roles that may open it. "Problems" is
the on-screen word for what the SPEC, code and records call deficiencies. Vehicles brings the
vehicle status list and fleet readiness together.

Hiding a link is a convenience only: every page still enforces access on the
server (SPEC 3.2). Roles come from an injected lookup, settings.CYA_ROLE_LOOKUP
(a dotted path to a callable taking the user and returning role names), which
issue 22 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/22) provides. While it is unset, or if it fails, the user has no roles
and sees no sections (fail closed).
"""

import logging
from dataclasses import dataclass, replace

from django.conf import settings
from django.urls import reverse
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)

CREW = "CREW"
SUPERVISOR = "SUPERVISOR"
SUPPLY_OFFICER = "SUPPLY_OFFICER"
VEHICLE_OFFICER = "VEHICLE_OFFICER"
ADMINISTRATOR = "ADMINISTRATOR"
ALL_ROLES = frozenset({CREW, SUPERVISOR, SUPPLY_OFFICER, VEHICLE_OFFICER, ADMINISTRATOR})

# Deprecated backward-compatibility alias for CREW
EMT = CREW


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    url_name: str
    roles: frozenset  # a user needs at least one of these (union of roles, SPEC 3.2)


# Inspection, fleet and deficiency records are open to every built-in role (SPEC 3.3).
# The Inventory landing page is likewise available to every role in an agency with that module.
# Administration is open to
# Supervisors (issue #130 part 5b) and Supply Officers (part 5c, for kit instances): its
# landing page lists only the pages a user may open, and every page checks its own action,
# so role administration and import stay Administrator-only.
SECTIONS = (
    Section("inventory", "Inventory", "inventory-home", ALL_ROLES),
    Section("fleet", "Fleet", "fleet-readiness", ALL_ROLES),
    Section("inspection", "Inspection", "inspection", ALL_ROLES),
    Section("status", "Vehicle status", "status", ALL_ROLES),
    Section("deficiencies", "Problems", "deficiencies", ALL_ROLES),
    Section(
        "administration",
        "Administration",
        "administration",
        frozenset({SUPERVISOR, SUPPLY_OFFICER, ADMINISTRATOR}),
    ),
)


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    icon: str
    url_name: str
    paths: tuple  # URL path prefixes this tab owns, for marking the current page
    roles: frozenset
    title: str = ""  # the full name, where there is room for it


TABS = (
    Tab("home", "Home", "home", "home", ("/",), ALL_ROLES),
    Tab("inventory", "Inventory", "inventory", "inventory-home", ("/inventory/",), ALL_ROLES),
    Tab("inspect", "Inspect", "inspect", "inspection", ("/inspection/",), ALL_ROLES),
    Tab("problems", "Problems", "problems", "deficiencies", ("/problems/",), ALL_ROLES),
    Tab("vehicles", "Vehicles", "vehicles", "status", ("/status/", "/fleet/"), ALL_ROLES),
)


# The maintenance modules (SPEC 19.0.0 §11): shown to whoever may open the module's first page,
# which needs view (MAZ-4), as tabs while the bar has room and otherwise under More.
MAINTENANCE_TABS = (
    Tab(
        "vehicle_maintenance",
        "Maintenance",
        "maintenance",
        "vehicle-maintenance",
        ("/vehicle-maintenance/",),
        ALL_ROLES,
        "Vehicle maintenance",
    ),
    Tab(
        "equipment_maintenance",
        "Equipment",
        "equipment",
        "equipment-maintenance",
        ("/equipment-maintenance/",),
        ALL_ROLES,
        "Equipment maintenance",
    ),
)
MAX_TABS = 5


def maintenance_tabs(user):
    """The maintenance modules the user may open; none when that cannot be read.

    Someone who may only check equipment is led to its problems (MAZ-6, issue #836).
    """
    from cya.maintenance.access import user_groups

    try:
        tabs = []
        for tab in MAINTENANCE_TABS:
            groups = user_groups(user, tab.key) if route_available(tab.url_name) else ()
            if "view" in groups:
                tabs.append(tab)
            elif "check_equipment" in groups:
                tabs.append(replace(tab, url_name="equipment-maintenance-problems"))
        return tabs
    except Exception as exc:
        logger.error("maintenance navigation unavailable (%s)", type(exc).__name__)
        return []


def module_tabs(user):
    """The maintenance tabs, then those that modules register, that the user may open."""
    from cya.routing.registries import ordered_values, resolve

    tabs = maintenance_tabs(user)
    try:
        for tab in ordered_values("WORKSPACE_TABS"):
            if route_available(tab["url_name"]) and resolve(tab["offered"])(user):
                tabs.append(
                    Tab(
                        tab["key"],
                        tab["label"],
                        tab["icon"],
                        tab["url_name"],
                        tab["paths"],
                        ALL_ROLES,
                        tab["label"],
                    )
                )
    except Exception as exc:
        logger.error("module tabs unavailable (%s)", type(exc).__name__)
    return tabs


def roles_for(user):
    """The user's role names, or an empty set if unknown (fail closed)."""
    lookup = getattr(settings, "CYA_ROLE_LOOKUP", None)
    if user is None or not lookup:
        return frozenset()
    try:
        roles = frozenset(import_string(lookup)(user))
        return roles if roles <= ALL_ROLES else frozenset()
    except Exception as exc:
        # Collaborator text could hold private data; log the class only.
        logger.error("role lookup failed (%s)", type(exc).__name__)
        return frozenset()


def has_custom_inventory_role(user):
    """Whether a user has any active custom Inventory membership, never a built-in role."""
    if user is None:
        return False
    try:
        from cya.authorization.persistence import current_custom_role_ids

        return bool(current_custom_role_ids(user))
    except Exception as exc:
        logger.error("custom role lookup failed (%s)", type(exc).__name__)
        return False


def route_available(url_name):
    """Whether the selected agency has the module of the route (SPEC 16.0.0 TEN-7, #541)."""
    from cya.routing.modules import available, route_module

    module = route_module(url_name)
    return module is not None and available(module)


def sections_for(user):
    roles = roles_for(user)
    custom_inventory = has_custom_inventory_role(user)
    return [
        section
        for section in SECTIONS
        if (section.roles & roles or (section.key == "inventory" and custom_inventory))
        and route_available(section.url_name)
    ]


def section_by_key(key):
    return next(section for section in SECTIONS if section.key == key)


def _owns(paths, path):
    return any(path == prefix if prefix == "/" else path.startswith(prefix) for prefix in paths)


def module_administration_offered(user):
    """Whether a module lets the user configure it without an administration role (issue #789)."""
    from cya.routing.registries import registered_objects

    try:
        return any(offered(user) for _key, offered in registered_objects("ADMINISTRATION_OFFERED"))
    except Exception as exc:
        logger.error("module administration unavailable (%s)", type(exc).__name__)
        return False


def module_navigation(user, url_name):
    """The navigation of the module page ``url_name``, from the module that owns it, or None."""
    from cya.routing.registries import registered_objects

    if user is None or not url_name:
        return None
    try:
        for _key, build in registered_objects("WORKSPACE_NAVIGATION"):
            found = build(user, url_name)
            if found:
                return found
    except Exception as exc:
        logger.error("module navigation unavailable (%s)", type(exc).__name__)
    return None


# Keyboard shortcuts (issue #194): "G" then this letter goes to the place. Letters are unique.
SHORTCUTS = {
    "home": "h",
    "inspect": "i",
    "problems": "p",
    "vehicles": "v",
    "inventory": "m",
    "administration": "a",
}


def app_navigation(user, path, *, administering=False):
    """Tabs and More entries; custom-only roles expose Inventory navigation only.

    ``administering`` marks a module's configuration page, which belongs to Administration.
    """
    roles = roles_for(user)
    tabs = [tab for tab in TABS if tab.roles & roles and route_available(tab.url_name)]
    if has_custom_inventory_role(user) and route_available("inventory-home"):
        inventory_tab = next(tab for tab in TABS if tab.key == "inventory")
        if inventory_tab not in tabs:
            tabs.append(inventory_tab)
    modules = module_tabs(user) if user is not None else []
    room = max(0, MAX_TABS - len(tabs))
    tabs += modules[:room]
    overflow = modules[room:]
    agency_administration = bool(section_by_key("administration").roles & roles)
    offers_administration = agency_administration or module_administration_offered(user)
    if not tabs and not offers_administration:
        return None
    more = [
        {
            "key": tab.key,
            "label": tab.title,
            "shortcut": None,
            "icon": tab.icon,
            "url": reverse(tab.url_name),
            "current": not administering and _owns(tab.paths, path),
        }
        for tab in overflow
    ]
    if offers_administration:
        more.append(
            {
                "key": "administration",
                "label": "Administration",
                "shortcut": SHORTCUTS["administration"],
                "icon": "administration",
                "url": reverse("administration"),
                "current": administering or _owns(("/administration/",), path),
                "agency": agency_administration,
            }
        )
    # Issue #539 (TEN-16): every signed-in role can write to CheckYour. During view-as access the
    # page still opens, but sending is refused there.
    more.append(
        {
            "key": "contact",
            "label": "Contact CheckYour",
            "shortcut": None,
            "icon": "contact",
            "url": reverse("contact"),
            "current": _owns(("/contact/",), path),
        }
    )
    return {
        "tabs": [
            {
                "key": tab.key,
                "label": tab.label,
                "shortcut": SHORTCUTS.get(tab.key),
                "icon": tab.icon,
                "url": reverse(tab.url_name),
                "current": not administering and _owns(tab.paths, path),
            }
            for tab in tabs
        ],
        "more": more,
        "more_current": any(item["current"] for item in more),
    }


def menu(user, current_key=None):
    """Template-ready navigation entries for the user."""
    return [
        {
            "key": section.key,
            "label": section.label,
            "url": reverse(section.url_name),
            "current": section.key == current_key,
        }
        for section in sections_for(user)
    ]
