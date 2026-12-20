"""Route fixtures for the vehicle checks module (issue #723).

This module provides test fixtures for vehicle checks routes, similar to how
cya.inventory.route_fixtures provides fixtures for inventory routes.
"""

from cya.testing.fixtures import Fixture

# Route fixtures for vehicle checks routes
# These are used to seed test databases with the expected routes

ROUTE_FIXTURES = [
    # Fleet readiness routes
    Fixture("fleet/readiness/", "fleet-readiness"),
    Fixture("fleet/readiness/panel/", "fleet-readiness-panel"),
    # Inspection routes
    Fixture("inspection/", "inspection"),
    Fixture("inspection/search/", "inspection-search"),
    Fixture("inspection/vehicles/<vehicle_id>/", "inspection-vehicle"),
    Fixture("inspection/vehicles/<vehicle_id>/seals/", "inspection-vehicle-seals"),
    Fixture("inspection/vehicles/<vehicle_id>/find-item/", "inspection-vehicle-find-item"),
    Fixture("inspection/vehicles/<vehicle_id>/print/", "inspection-vehicle-print"),
    Fixture("inspection/kit-reference/", "inspection-kit-reference"),
    Fixture("inspection/sessions/<session_id>/", "inspection-session"),
    Fixture("inspection/vehicles/<vehicle_id>/paper-entry/", "inspection-paper-entry-new"),
    Fixture("inspection/paper-entry/<batch_id>/", "inspection-paper-entry"),
    Fixture("inspection/paper-entry/<batch_id>/seals/", "inspection-paper-entry-seals"),
    # Deficiency routes
    Fixture("problems/", "deficiencies"),
    Fixture("problems/queue/", "deficiency-queue"),
    Fixture("problems/<deficiency_id>/verification/", "deficiency-verification"),
    Fixture("problems/<deficiency_id>/verification-items/", "deficiency-verification-items"),
    Fixture("problems/<deficiency_id>/", "deficiencies-detail"),
    Fixture("inspection/vehicles/<vehicle_id>/problems/new/", "inspection-deficiency-report"),
    Fixture("inspection/vehicles/<vehicle_id>/check-history/", "inspection-check-history"),
    Fixture("inspection/vehicles/<vehicle_id>/paper-entries/", "inspection-paper-entries"),
    # Status routes
    Fixture("status/", "status"),
    Fixture("status/crew/", "vehicle-crew"),
    Fixture("status/vehicles/<vehicle_id>/", "status-vehicle"),
    Fixture("status/vehicles/<vehicle_id>/panel/", "status-vehicle-panel"),
    # Settings routes
    Fixture("administration/crew-assignments/", "crew-assignment-settings"),
    Fixture("administration/inspection-sessions/", "inspection-session-settings"),
    Fixture("administration/deficiency-configuration/", "deficiency-configuration"),
    Fixture("administration/item-names/", "item-alternate-names"),
    Fixture("administration/item-names/<item_id>/", "item-alternate-name-detail"),
    # Kit routes
    Fixture("administration/kits/", "kit-library"),
    Fixture("administration/kits/template.<fmt>", "kit-library-template"),
    Fixture("administration/kits/export.<fmt>", "kit-library-export"),
    Fixture("administration/kit-definitions/", "kit-definitions"),
    Fixture("administration/kit-definitions/<definition_id>/", "kit-definition"),
    Fixture(
        "administration/kit-definitions/<definition_id>/items/new/", "kit-definition-content-new"
    ),
    Fixture(
        "administration/kit-definitions/<definition_id>/items/<item_id>/", "kit-definition-content"
    ),
    Fixture(
        "administration/kit-definitions/<definition_id>/duplicate/", "kit-definition-duplicate"
    ),
    Fixture("administration/kit-inventory/", "kit-instance-inventory"),
    Fixture("administration/kit-inventory/locations/", "kit-instance-locations"),
    Fixture("administration/kit-inventory/vehicles/", "kit-instance-vehicles"),
    Fixture("administration/kit-inventory/<vehicle_id>/", "vehicle-kit-instances"),
    Fixture("administration/seal-audits/", "seal-audit-programs"),
    Fixture("administration/seal-audits/selections/<selection_id>/", "seal-audit-selection"),
    # Vehicle administration routes
    Fixture("administration/vehicles/", "vehicle-admin-list"),
    Fixture("administration/vehicles/<vehicle_id>/", "vehicle-admin"),
    Fixture("administration/vehicles/<vehicle_id>/bindings/", "vehicle-bindings"),
    Fixture("administration/vehicles/<vehicle_id>/duplicate/", "vehicle-duplicate"),
    Fixture("administration/vehicles/<vehicle_id>/item-requirements/", "vehicle-item-requirements"),
    Fixture("administration/positions/", "position-vehicles"),
    Fixture("administration/positions/<vehicle_id>/", "vehicle-positions"),
    # Checklist routes
    Fixture("administration/checklists/", "checklist-templates"),
    Fixture("administration/checklists/<template_id>/", "checklist-template"),
    Fixture("administration/checklists/<template_id>/items/new/", "checklist-template-item-new"),
    Fixture("administration/checklists/<template_id>/items/<item_id>/", "checklist-template-item"),
    Fixture("administration/checklists/<template_id>/duplicate/", "checklist-template-duplicate"),
    Fixture("administration/checklists/<template_id>/vehicles/<vehicle_id>/", "checklist-override"),
    Fixture(
        "administration/checklists/<template_id>/vehicles/<vehicle_id>/items/new/",
        "checklist-override-item-new",
    ),
    Fixture(
        "administration/checklists/<template_id>/vehicles/<vehicle_id>/items/<item_id>/",
        "checklist-override-item",
    ),
    # Vehicle files routes
    Fixture("administration/vehicle-files/", "vehicle-files"),
    Fixture("administration/vehicle-files/template.<fmt>", "vehicle-file-template"),
    Fixture("administration/vehicle-files/<vehicle_id>/export.<fmt>", "vehicle-file-export"),
    # API routes
    Fixture("api/v1/checks", "api-checks"),
    Fixture("api/v1/seals/<action>", "api-seal-command"),
    Fixture("api/v1/vehicles/<vehicle_id>/seals", "api-seal-subjects"),
    Fixture("api/v1/vehicles/<vehicle_id>/seals/<kind>/<subject_id>", "api-seal-scope"),
    Fixture("api/v1/inspection-sessions", "api-inspection-sessions"),
    Fixture("api/v1/inspection-sessions/<session_id>/reopen", "api-inspection-session-reopen"),
    Fixture("api/v1/inspection-sessions/<session_id>/end", "api-inspection-session-end"),
    Fixture("api/v1/vehicles/<vehicle_id>/checklist", "api-vehicle-checklist"),
    Fixture("api/v1/me/view-preferences", "api-view-preferences"),
    Fixture(
        "api/v1/obligations/<obligation_id>/unable-completions", "api-obligation-unable-completions"
    ),
    Fixture(
        "api/v1/obligation-determinations/<determination_id>/invalidations",
        "api-obligation-determination-invalidations",
    ),
    Fixture("api/v1/checks/<check_id>/corrections", "api-check-corrections"),
    Fixture("api/v1/checks/<check_id>/invalidations", "api-check-invalidations"),
    Fixture("api/v1/fleet-readiness", "api-fleet-readiness"),
    Fixture("api/v1/deficiencies", "api-deficiencies"),
    Fixture("api/v1/deficiencies/<deficiency_id>/photos", "api-deficiency-photos"),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/photos/<photo_id>/image", "api-deficiency-photo-image"
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/photos/<photo_id>/removals",
        "api-deficiency-photo-removals",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/photos/<photo_id>/purges",
        "api-deficiency-photo-purges",
    ),
    Fixture("api/v1/deficiency-configuration", "api-deficiency-configuration"),
    Fixture("api/v1/deficiency-configuration/categories", "api-deficiency-category-configuration"),
    Fixture("api/v1/deficiency-configuration/severities", "api-deficiency-severity-configuration"),
    Fixture(
        "api/v1/deficiency-configuration/severities/reorder", "api-deficiency-severity-reorder"
    ),
    Fixture("api/v1/deficiency-severities", "api-deficiency-severities"),
    Fixture("api/v1/deficiencies/suggestions", "api-deficiency-suggestions"),
    Fixture("api/v1/deficiencies/<deficiency_id>/links", "api-deficiency-links"),
    Fixture("api/v1/deficiencies/<deficiency_id>/link-removals", "api-deficiency-link-removals"),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/severity-changes", "api-deficiency-severity-changes"
    ),
    Fixture("api/v1/deficiencies/<deficiency_id>/severity", "api-deficiency-severity"),
    Fixture("api/v1/deficiencies/<deficiency_id>/assignments", "api-deficiency-assignments"),
    Fixture("api/v1/deficiencies/<deficiency_id>/deadlines", "api-deficiency-deadlines"),
    Fixture("api/v1/deficiencies/<deficiency_id>/work-starts", "api-deficiency-work-starts"),
    Fixture("api/v1/deficiencies/<deficiency_id>/corrections", "api-deficiency-corrections"),
    Fixture("api/v1/deficiencies/<deficiency_id>/assignment", "api-deficiency-assignment"),
    Fixture("api/v1/deficiencies/<deficiency_id>/dependencies", "api-deficiency-dependencies"),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/dependency-revisions",
        "api-deficiency-dependency-revisions",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/dependency-exits", "api-deficiency-dependency-exits"
    ),
    Fixture("api/v1/deficiencies/<deficiency_id>/dependency", "api-deficiency-dependency"),
    Fixture("api/v1/deficiencies/<deficiency_id>/progress-notes", "api-deficiency-progress-notes"),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/extension-requests",
        "api-deficiency-extension-requests",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/extension-decisions",
        "api-deficiency-extension-decisions",
    ),
    Fixture("api/v1/deficiencies/<deficiency_id>/deadline", "api-deficiency-deadline"),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/escalation-acknowledgements",
        "api-deficiency-escalation-acknowledgements",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/escalation-acknowledgement",
        "api-deficiency-escalation-acknowledgement",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/administrator-closures",
        "api-deficiency-administrator-closures",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/empty-scope-closures",
        "api-deficiency-empty-scope-closures",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/scope-expansions", "api-deficiency-scope-expansions"
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/check-suspensions", "api-deficiency-check-suspensions"
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/check-suspension-ends",
        "api-deficiency-check-suspension-ends",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/added-verifications",
        "api-deficiency-added-verifications",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/administrator-reopenings",
        "api-deficiency-administrator-reopenings",
    ),
    Fixture(
        "api/v1/deficiencies/<deficiency_id>/acknowledgement-maximum",
        "api-deficiency-acknowledgement-maximum",
    ),
    Fixture("api/v1/deficiencies/<deficiency_id>/age-rule", "api-deficiency-age-rule"),
    Fixture("api/v1/vehicles/<vehicle_id>/status", "api-vehicle-status"),
    Fixture("api/v1/vehicles/<vehicle_id>/ad-hoc-inspections", "api-ad-hoc-inspections"),
    Fixture("api/v1/vehicles/<vehicle_id>/status-changes", "api-vehicle-status-changes"),
    Fixture("api/v1/vehicles/<vehicle_id>/status-requests", "api-vehicle-status-requests"),
    Fixture("api/v1/status-requests", "api-status-requests"),
    Fixture("api/v1/status-requests/<request_id>/decisions", "api-status-request-decisions"),
    Fixture("api/v1/odometer-entries", "api-odometer-entries"),
    Fixture("api/v1/paper-entry-batches", "api-paper-entry-batches"),
    Fixture(
        "api/v1/paper-entry-batches/<batch_id>/invalidations", "api-paper-entry-batch-invalidations"
    ),
    Fixture("api/v1/paper-entry-performers", "api-paper-entry-performers"),
    Fixture("api/v1/readings/<kind>/<reading_id>/corrections", "api-reading-corrections"),
    Fixture("api/v1/readings/<kind>/<reading_id>/invalidations", "api-reading-invalidations"),
    # WebSocket route
    Fixture("vehicle/live-updates", "vehicle-live-updates"),
]
