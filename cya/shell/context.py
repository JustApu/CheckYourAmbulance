from django.conf import settings

from cya.shell import navigation
from cya.shell.zone_rules import page_zone_rules


def shell(request):
    """Template context for the shell: the signed-in user and their navigation."""
    user = getattr(request, "cya_user", None)
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else None
    # A section also owns its sub-pages, named "<section>-<page>".
    current = next(
        (
            s.key
            for s in navigation.SECTIONS
            if name and (name == s.url_name or name.startswith(s.url_name + "-"))
        ),
        None,
    )
    module_nav = navigation.module_navigation(user, name)
    administering = bool(module_nav and module_nav.get("administration"))
    nav = (
        navigation.app_navigation(user, request.path, administering=administering)
        if user is not None
        else None
    )
    if nav:
        _problems_badge(user, nav)
    more = nav["more"] if nav else ()
    return {
        "cya_view_as": view_as_banner(request, user),
        "cya_user": user,
        "cya_menu": navigation.menu(user, current),
        "cya_nav": nav,
        "cya_module_nav": module_nav if nav and not administering else None,
        # A module's configuration page leads back to Administration (issue #789).
        "cya_administration_back": administering
        and any(item["key"] == "administration" for item in more),
        # Empty lists point people who can set things up to Administration (issue #194).
        # Development pages mark <html data-cya-debug>: shared scripts fail loudly there (issue #314).
        "cya_debug": settings.DEBUG,
        "cya_admin_url": next((m["url"] for m in more if m.get("agency")), None),
        # The agency zone's offsets under the server's rules, for page scripts (TIME-6, #482).
        "cya_zone_rules": page_zone_rules(_station_zone(user)),
    }


def _station_zone(user):
    """The signed-in agency user's zone, or "" off agency pages."""
    organization = getattr(user, "organization", None) if user is not None else None
    return getattr(organization, "station_zone", "") or ""


def view_as_banner(request, user):
    """What the view-as banner shows (TEN-15), or None outside view-as.

    The target user, the agency and the system administrator, the instant the access ends and
    the access id the End button posts to. Read from routing for the access the request is bound to.
    """
    from cya.view_as.context import current

    context = current()
    if context is None:
        return None
    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import Agency, SystemAdministrator, TroubleshootAccess

    access = getattr(request, "cya_view_as_access", None)
    if access is None or str(access.pk) != context.access_id:
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get(pk=context.access_id)
    agency = Agency.objects.using(ROUTING_ALIAS).only("name").get(pk=context.agency_id)
    administrator = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .only("email")
        .get(pk=context.administrator_id)
    )
    return {
        "access_id": context.access_id,
        "target": (user.display_name or user.email) if user is not None else "",
        "agency": agency.name,
        "administrator": administrator.email,
        "ends_at": access.expires_at,
    }


def _problems_badge(user, nav):
    """Put the open-problem count on the Problems tab; nothing when there are none."""
    from cya.shell.home import open_problem_count

    tab = next((tab for tab in nav["tabs"] if tab["key"] == "problems"), None)
    if tab is None:
        return
    count = open_problem_count(user)
    if count:
        tab["badge"] = count
        tab["badge_text"] = "99+" if count > 99 else str(count)
