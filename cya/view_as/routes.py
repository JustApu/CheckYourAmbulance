"""Explicit route marks for the read-only boundaries: view as a user (SPEC TEN-15, issue #414)
and an offboarding agency's Administrators (SPEC TEN-14, issue #335)."""

from types import MappingProxyType

from cya.routing import registries

READABLE = "READABLE"
REFUSED = "REFUSED"

# This inventory is deliberately explicit. The required route test compares it with Django's
# URLconf, so a new URL must be reviewed and marked before it can become readable. Modules
# mark their own routes: the inventory module's are in cya/inventory/registry.py (issue #692).
URL_ROUTE_NAMES = frozenset(
    {
        "home",
        "contact",
        "web-manifest",
        "brand-icon",
        "administration",
        "administration-roles",
        "administration-accounts",
        "administration-role-history",
        "mail-relay",
        "system-administrator-access",
        "expiry-warning-settings",
        "maintenance-access",
        "my-notifications",
        "inspection-item-catalog-map",
        "sign-in",
        "sign-in-callback",
        "api-notifications",
        "api-notification-reads",
        "api-notification-preferences",
        "api-notification-policy",
        "api-notification-recipients",
        "api-notification-recipient-targets",
        "api-notification-failures",
        "sign-in-status",
        "sign-out",
        "system-admin-home",
        "system-admin-sign-in",
        "system-admin-callback",
        "system-admin-sign-out",
        "system-admin-add",
        "system-admin-deactivate",
        "system-admin-agencies",
        "system-admin-agency",
        "system-admin-server-mail",
        "system-admin-server-mail-save",
        "system-admin-server-mail-test",
        "system-admin-domain-add",
        "system-admin-domain-verify",
        "system-admin-domain-remove",
        "system-admin-agency-modules",
        "system-admin-agency-recover-administrator",
        "system-admin-offboarding-start",
        "system-admin-offboarding-cancel",
        # Provisioning requests (SPEC 15.0.0 TEN-10, issue #478): never readable under view-as;
        # their views also refuse a view-as request themselves.
        "system-admin-provisioning",
        "system-admin-provisioning-submit",
        "system-admin-provisioning-cancel",
        "system-admin-provisioning-retry",
        "system-admin-troubleshoot",
        "system-admin-troubleshoot-open",
        "system-admin-troubleshoot-end",
        "system-admin-troubleshoot-access",
        "system-admin-troubleshoot-configuration",
        "system-admin-troubleshoot-vehicle",
        "system-admin-troubleshoot-user",
        # Contact tickets (TEN-16, issue #425): the intake and the console are never readable
        # under view-as; their views also refuse a view-as request themselves.
        "contact-intake",
        "system-admin-tickets",
        "system-admin-ticket",
        "system-admin-ticket-retention",
        "system-admin-ticket-classify",
        "system-admin-ticket-reply",
        "system-admin-ticket-reply-received",
        "system-admin-ticket-note",
        "system-admin-ticket-close",
        "system-admin-ticket-reopen",
        "system-admin-ticket-delete",
    }
) | frozenset(registries.merged_set("URL_NAMES"))

WEBSOCKET_ROUTE_NAMES = frozenset({"vehicle-live-updates", "asset-live-updates"})

# These routes are the target user's readable application surface. URL methods other than GET
# and HEAD are refused by ViewAsMiddleware. The refused routes cover downloads, authentication
# and administration boundaries, write-only APIs, and other people's account/contact data. The
# route matrix seeds cross-linked records for object routes before exercising their page paths.
READABLE_ROUTE_CANDIDATES = frozenset(
    {
        "home",
        # The in-app contact page (SPEC 15.7.0 TEN-16, issue #539) shows the target user's own
        # sender details; sending is a POST, refused under view-as by the middleware and the view.
        "contact",
        "web-manifest",
        "brand-icon",
        "administration",
        "system-administrator-access",
        "expiry-warning-settings",
        "maintenance-access",
        "my-notifications",
        "inspection-item-catalog-map",
        "api-notifications",
        "api-notification-preferences",
        "sign-in-status",
    }
) | frozenset(registries.merged_set("VIEW_AS_READABLE"))
READABLE_ROUTE_NAMES = READABLE_ROUTE_CANDIDATES

_ROUTE_MARKS = {name: READABLE for name in READABLE_ROUTE_NAMES}
for name in sorted((URL_ROUTE_NAMES | WEBSOCKET_ROUTE_NAMES) - READABLE_ROUTE_NAMES):
    _ROUTE_MARKS[name] = REFUSED
ROUTE_MARKS = MappingProxyType(_ROUTE_MARKS)


def route_is_readable(route_name):
    """Only an explicitly marked route is readable; unknown names fail closed."""
    return ROUTE_MARKS.get(route_name) == READABLE


# Offboarding (TEN-14, issue #335 part B): every agency route an Administrator could read before
# stays readable, exports and downloads included, so the agency can take its records. Requests are
# still GET or HEAD only, the agency connection is read-only and screens each statement, and the
# effect guards apply. Refused: the system-administration console and contact intake (not agency
# routes), sign-in (agency-free, never selected) and sign-out (its own writable path), and live
# updates (an offboarding agency has none, cya.live_updates.auth). Explicit, like the view-as
# marks: a new route is refused while offboarding until it is reviewed and listed here.
READABLE_WHILE_OFFBOARDING = frozenset(
    {
        "home",
        "web-manifest",
        "brand-icon",
        "administration",
        "administration-roles",
        "administration-accounts",
        "administration-role-history",
        "mail-relay",
        "system-administrator-access",
        "expiry-warning-settings",
        "maintenance-access",
        "my-notifications",
        "inspection-item-catalog-map",
        "api-notifications",
        "api-notification-reads",
        "api-notification-preferences",
        "api-notification-policy",
        "api-notification-recipients",
        "api-notification-recipient-targets",
        "api-notification-failures",
        "sign-in-status",
    }
) | frozenset(registries.merged_set("READABLE_WHILE_OFFBOARDING"))


def route_is_readable_while_offboarding(route_name):
    """Only a route listed as readable while offboarding is; unknown names fail closed."""
    return route_name in READABLE_WHILE_OFFBOARDING


def mark_websocket_route(route_name, application):
    """Attach the resolved name and reject a refused route before its consumer runs."""

    async def marked_application(scope, receive, send):
        scope["cya_view_as_route_name"] = route_name
        if scope.get("cya_view_as_context") is not None and not route_is_readable(route_name):
            from cya.view_as.context import refuse

            refuse("ROUTE_NOT_READABLE")
        await application(scope, receive, send)

    marked_application.cya_view_as_route_name = route_name
    return marked_application
