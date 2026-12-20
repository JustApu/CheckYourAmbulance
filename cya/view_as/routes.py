"""Explicit route marks for the read-only boundaries: view as a user (SPEC TEN-15, issue #414)
and an offboarding agency's Administrators (SPEC TEN-14, issue #335)."""

from types import MappingProxyType

from cya.inventory import registry as inventory_registry
from cya.vehicle_checks import registry as vehicle_checks_registry

READABLE = "READABLE"
REFUSED = "REFUSED"

# This inventory is deliberately explicit. The required route test compares it with Django's
# URLconf, so a new URL must be reviewed and marked before it can become readable. Modules
# mark their own routes: the inventory module's are in cya/inventory/registry.py (issue #692)
# and the vehicle checks module's are in cya/vehicle_checks/registry.py (issue #723).
URL_ROUTE_NAMES = (
    frozenset(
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
            "sign-in",
            "sign-in-callback",
            "api-notifications",
            "api-notification-reads",
            "api-notification-preferences",
            "api-notification-policy",
            "api-notification-recipients",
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
    )
    | inventory_registry.URL_NAMES
    | vehicle_checks_registry.URL_NAMES
)

WEBSOCKET_ROUTE_NAMES = frozenset({"vehicle-live-updates"})

# These routes are the target user's readable application surface. URL methods other than GET
# and HEAD are refused by ViewAsMiddleware. The refused routes cover downloads, authentication
# and administration boundaries, write-only APIs, and other people's account/contact data. The
# route matrix seeds cross-linked records for object routes before exercising their page paths.
READABLE_ROUTE_CANDIDATES = (
    frozenset(
        {
            "home",
            # The in-app contact page (SPEC 15.7.0 TEN-16, issue #539) shows the target user's own
            # sender details; sending is a POST, refused under view-as by the middleware and the view.
            "contact",
            "fleet-readiness",
            "fleet-readiness-panel",
            "web-manifest",
            "brand-icon",
            "inspection",
            "inspection-search",
            "inspection-vehicle",
            "inspection-vehicle-seals",
            "inspection-vehicle-find-item",
            "inspection-kit-reference",
            "inspection-session",
            "inspection-paper-entry-new",
            "inspection-paper-entry",
            "inspection-paper-entry-seals",
            "deficiencies",
            "deficiency-queue",
            "deficiency-verification",
            "deficiency-verification-items",
            "deficiencies-detail",
            "inspection-deficiency-report",
            "inspection-check-history",
            "inspection-paper-entries",
            "status",
            "status-vehicle",
            "status-vehicle-panel",
            "administration",
            "system-administrator-access",
            "crew-assignment-settings",
            "inspection-session-settings",
            "expiry-warning-settings",
            "deficiency-configuration",
            "item-alternate-names",
            "item-alternate-name-detail",
            "inspection-item-catalog-map",
            "kit-library",
            "kit-definitions",
            "kit-definition",
            "kit-definition-content-new",
            "kit-definition-content",
            "kit-definition-duplicate",
            "kit-instance-inventory",
            "kit-instance-locations",
            "seal-audit-programs",
            "seal-audit-selection",
            "kit-instance-vehicles",
            "vehicle-kit-instances",
            "vehicle-admin-list",
            "vehicle-admin",
            "vehicle-bindings",
            "vehicle-duplicate",
            "vehicle-item-requirements",
            "position-vehicles",
            "vehicle-positions",
            "checklist-templates",
            "checklist-template",
            "checklist-template-item-new",
            "checklist-template-item",
            "checklist-template-duplicate",
            "checklist-override",
            "checklist-override-item-new",
            "checklist-override-item",
            "vehicle-files",
            "api-seal-subjects",
            "api-seal-scope",
            "api-fleet-readiness",
            "api-deficiency-severities",
            "api-deficiency-configuration",
            "api-deficiency-photos",
            "api-deficiency-suggestions",
            "api-deficiency-severity",
            "api-deficiency-assignment",
            "api-deficiency-dependency",
            "api-deficiency-progress-notes",
            "api-deficiency-deadline",
            "api-deficiency-escalation-acknowledgement",
            "api-deficiency-check-suspensions",
            "api-deficiency-acknowledgement-maximum",
            "api-deficiency-age-rule",
            "api-vehicle-status",
            "api-vehicle-checklist",
            "api-status-requests",
            "api-notifications",
            "api-notification-preferences",
            "sign-in-status",
            "vehicle-live-updates",
        }
    )
    | inventory_registry.VIEW_AS_READABLE
)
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
READABLE_WHILE_OFFBOARDING = (
    frozenset(
        {
            "home",
            "web-manifest",
            "brand-icon",
            "fleet-readiness",
            "fleet-readiness-panel",
            "inspection",
            "inspection-search",
            "inspection-vehicle",
            "inspection-vehicle-seals",
            "inspection-vehicle-find-item",
            "inspection-vehicle-print",
            "inspection-kit-reference",
            "inspection-session",
            "inspection-paper-entry-new",
            "inspection-paper-entry",
            "inspection-paper-entry-seals",
            "deficiencies",
            "deficiency-queue",
            "deficiency-verification",
            "deficiency-verification-items",
            "deficiencies-detail",
            "inspection-deficiency-report",
            "inspection-check-history",
            "api-deficiency-photos",
            "api-deficiency-photo-image",
            "inspection-paper-entries",
            "status",
            "status-vehicle",
            "status-vehicle-panel",
            "vehicle-crew",
            "administration",
            "administration-roles",
            "administration-accounts",
            "administration-role-history",
            "mail-relay",
            "system-administrator-access",
            "crew-assignment-settings",
            "inspection-session-settings",
            "expiry-warning-settings",
            "item-alternate-names",
            "item-alternate-name-detail",
            "inspection-item-catalog-map",
            "kit-library",
            "kit-library-template",
            "kit-library-export",
            "kit-definitions",
            "kit-definition",
            "kit-definition-content-new",
            "kit-definition-content",
            "kit-definition-duplicate",
            "kit-instance-inventory",
            "kit-instance-locations",
            "seal-audit-programs",
            "seal-audit-selection",
            "kit-instance-vehicles",
            "vehicle-kit-instances",
            "vehicle-admin-list",
            "vehicle-admin",
            "vehicle-bindings",
            "vehicle-duplicate",
            "vehicle-item-requirements",
            "position-vehicles",
            "vehicle-positions",
            "checklist-templates",
            "checklist-template",
            "checklist-template-item-new",
            "checklist-template-item",
            "checklist-template-duplicate",
            "checklist-override",
            "checklist-override-item-new",
            "checklist-override-item",
            "vehicle-files",
            "vehicle-file-template",
            "vehicle-file-export",
            "api-checks",
            "api-seal-command",
            "api-seal-subjects",
            "api-seal-scope",
            "api-inspection-sessions",
            "api-inspection-session-reopen",
            "api-inspection-session-end",
            "api-vehicle-checklist",
            "api-view-preferences",
            "api-obligation-unable-completions",
            "api-obligation-determination-invalidations",
            "api-check-corrections",
            "api-check-invalidations",
            "api-fleet-readiness",
            "api-deficiencies",
            "api-deficiency-severities",
            "api-deficiency-suggestions",
            "api-deficiency-links",
            "api-deficiency-link-removals",
            "api-deficiency-severity-changes",
            "api-deficiency-severity",
            "api-deficiency-assignments",
            "api-deficiency-deadlines",
            "api-deficiency-work-starts",
            "api-deficiency-corrections",
            "api-deficiency-assignment",
            "api-deficiency-dependencies",
            "api-deficiency-dependency-revisions",
            "api-deficiency-dependency-exits",
            "api-deficiency-dependency",
            "api-deficiency-progress-notes",
            "api-deficiency-extension-requests",
            "api-deficiency-extension-decisions",
            "api-deficiency-deadline",
            "api-deficiency-escalation-acknowledgements",
            "api-deficiency-escalation-acknowledgement",
            "api-deficiency-administrator-closures",
            "api-deficiency-empty-scope-closures",
            "api-deficiency-scope-expansions",
            "api-deficiency-check-suspensions",
            "api-deficiency-check-suspension-ends",
            "api-deficiency-added-verifications",
            "api-deficiency-administrator-reopenings",
            "api-deficiency-acknowledgement-maximum",
            "api-deficiency-age-rule",
            "api-vehicle-status",
            "api-ad-hoc-inspections",
            "api-vehicle-status-changes",
            "api-vehicle-status-requests",
            "api-status-requests",
            "api-status-request-decisions",
            "api-odometer-entries",
            "api-paper-entry-batches",
            "api-paper-entry-batch-invalidations",
            "api-paper-entry-performers",
            "api-reading-corrections",
            "api-reading-invalidations",
            "api-notifications",
            "api-notification-reads",
            "api-notification-preferences",
            "api-notification-policy",
            "api-notification-recipients",
            "api-notification-failures",
            "sign-in-status",
        }
    )
    | inventory_registry.READABLE_WHILE_OFFBOARDING
)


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
