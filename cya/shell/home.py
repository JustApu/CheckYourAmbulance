"""The signed-in Home screen (issue #194 items 3 and 11): what to do next, at a glance.

Everything here only reads. Each section is computed on its own, and a section whose reader
fails shows a short "unavailable" note instead of breaking the page; Home must always render,
because other pages and tests rely on it.

Home always covers every vehicle (owner decision, 2026-11-17); there is no per-person vehicle list.

Progress is about task completion only: no scores, rankings or comparisons between people.
"""

import logging

from django.db import DatabaseError
from django.utils import timezone

from cya.authorization.backend import AuthorizationUnavailable
from cya.routing.registries import registered_hooks
from cya.shell import navigation

logger = logging.getLogger(__name__)

MAX_IN_PROGRESS = 3
MAX_PROBLEMS = 5
MAX_REQUESTS = 5
MAX_EXPIRING = 10
SUPERVISING = frozenset({navigation.SUPERVISOR, navigation.ADMINISTRATOR})


class Unavailable:
    """Marks a section whose data could not be read."""

    unavailable = True


def panel(name):
    """The registered module Home reader called *name* (HOME_PANELS, issue #739).

    Resolved at each call, inside the guarded section that uses it, so a reader that cannot be
    loaded or that fails takes down only its own section.
    """
    return registered_hooks("HOME_PANELS")[name]


def maintenance_attention(user, now, tabs):
    """Read the independent maintenance attention panels for modules visible to this user."""
    hooks = registered_hooks("HOME_PANELS")
    result = []
    for tab in tabs:
        # What is due by the maintenance rules, and what is due a check, are each read alone.
        for kind, key, title in (
            ("attention", tab.key, tab.title),
            ("checks", f"{tab.key}_checks", f"{tab.title} checks"),
        ):
            reader_name = f"{tab.key}_{kind}"
            if reader_name not in hooks:
                continue
            section = _guarded(
                f"{title} attention" if kind == "attention" else title,
                lambda reader_name=reader_name: panel(reader_name)(user, now),
            )
            if isinstance(section, Unavailable):
                section.key = key
                section.title = title
            result.append(section)
    return result


def crew_message(request, user):
    """Vehicle checks' saved and error messages for Home; none in a test install without it
    (cya.testing.scoped_settings, issue #720)."""
    if "message_for" not in registered_hooks("HOME_PANELS"):
        return None, None
    return panel("message_for")(request, user)


def _guarded(name, read):
    try:
        return read()
    except (AuthorizationUnavailable, DatabaseError, ValueError) as error:
        logger.error("home section %s unavailable (%s)", name, type(error).__name__)
        return Unavailable()


def first_name(user):
    name = (getattr(user, "display_name", "") or "").strip()
    return name.split()[0] if name else ""


def greeting(user, now):
    local = timezone.localtime(now)  # the station zone is active for signed-in requests
    hour = local.hour
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening"
    name = first_name(user)
    return {"text": f"Good {part}, {name}" if name else f"Good {part}", "now": now}


def in_progress(user, now):
    """The user's open sessions, most recently active first, with checked counts."""
    return panel("in_progress")(user, now)


def _readiness(user, now):
    return panel("readiness")(user, now)


def due_today(picture):
    """Per vehicle: overdue, due now, due soon and done, from the readiness picture."""
    return panel("due_today")(picture)


def problems(user):
    return panel("problems")(user)


def expiring(user, now):
    """Seals and items expiring soon (SPEC 18.0.0 AEX-4): the warnings, soonest first."""
    return panel("expiring")(user, now)


def open_problem_count(user):
    """Active problems in the user's organization: the Problems tab badge (issue #194).

    The same count as Home's open problems. None when it cannot be read, so the badge is left off
    rather than the page failing.
    """
    try:
        return panel("open_problem_count")(user)
    except DatabaseError as error:
        logger.error("problems badge unavailable (%s)", type(error).__name__)
        return None


def last_check(user):
    return panel("last_check")(user)


def supervisor(user, picture):
    """Tiles, the vehicles table and the Needs-you list for Supervisors and Administrators."""
    return panel("supervisor")(user, picture)


def build(user, now=None):
    """Context for the Home template; None for a user with no role (no sections)."""
    roles = navigation.roles_for(user)
    custom_inventory = navigation.has_custom_inventory_role(user)
    maintenance = navigation.maintenance_tabs(user)
    if not roles and not custom_inventory and not maintenance:
        return None
    now = now or timezone.now()
    from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, module_is_subscribed

    inventory = module_is_subscribed(INVENTORY)

    # A custom Inventory role does not confer any §3.3 Ambulance-check rights.
    if not roles:
        return {
            "greeting": greeting(user, now),
            "vehicle_checks": False,
            "inventory": inventory,
            "maintenance": maintenance,
            "maintenance_attention": maintenance_attention(user, now, maintenance),
        }

    # Vehicle-check data stays out of the home context for Inventory-only agencies (TEN-7).
    if not module_is_subscribed(VEHICLE_CHECKS):
        return {
            "greeting": greeting(user, now),
            "vehicle_checks": False,
            "inventory": inventory,
            "maintenance": maintenance,
            "maintenance_attention": maintenance_attention(user, now, maintenance),
        }
    picture = _guarded("readiness", lambda: _readiness(user, now))
    context = {
        "greeting": greeting(user, now),
        "in_progress": _guarded("in progress", lambda: in_progress(user, now)),
        "due": picture if isinstance(picture, Unavailable) else due_today(picture),
        "problems": _guarded("problems", lambda: problems(user)),
        "expiring": _guarded("expiring", lambda: expiring(user, now)),
        "last_check": _guarded("last check", lambda: last_check(user)),
        "supervisor": None,
        "vehicle_checks": True,
        "inventory": inventory,
        "maintenance": maintenance,
        "maintenance_attention": maintenance_attention(user, now, maintenance),
    }
    if roles & SUPERVISING:
        context["supervisor"] = (
            picture
            if isinstance(picture, Unavailable)
            else _guarded("supervisor", lambda: supervisor(user, picture))
        )
    # SPEC 15.4 ASG-7 (issue #202): your truck first, with Extend near its end.
    truck = _guarded("your truck", lambda: panel("mine")(user, now))
    context["truck"] = truck
    if truck is None:
        context["truck_choices"] = _guarded("vehicles", lambda: panel("vehicle_choices")(user))
        context["truck_operation_id"] = admin_pages_operation_id()
        context["truck_today"] = now.astimezone(panel("zone_of")(user)).date().isoformat()
    elif not isinstance(truck, Unavailable):
        mine_first(context["due"], truck["vehicle_id"])
        expiring_section = context["expiring"]
        mine_first(expiring_section, truck["vehicle_id"], key="all_rows")
        if expiring_section and not isinstance(expiring_section, Unavailable):
            expiring_section["rows"] = expiring_section["all_rows"][:MAX_EXPIRING]
        if context["supervisor"] and not isinstance(context["supervisor"], Unavailable):
            mine_first(context["supervisor"], truck["vehicle_id"], key="vehicles")
    return context


def admin_pages_operation_id():
    from cya.core import admin_pages

    return admin_pages.new_operation_id()


def mine_first(section, vehicle_id, key="rows"):
    """Move the assigned vehicle to the top of a section's list (ASG-7); order is otherwise kept."""
    if isinstance(section, Unavailable) or not section or key not in section:
        return
    rows = section[key]
    section[key] = sorted(rows, key=lambda row: row.get("vehicle_id") != vehicle_id)
