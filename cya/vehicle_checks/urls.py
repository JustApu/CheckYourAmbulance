"""The vehicle checks module's URLs (issue #723).

Every name here is marked in cya/vehicle_checks/registry.py (URL_NAMES).
"""

from django.urls import path

# Import views - these will be added as the implementation progresses
# For now, we include the routes that will be handled by other modules

urlpatterns = [
    # Fleet readiness
    path("fleet/readiness/", "cya.attention.readiness_views.screen", name="fleet-readiness"),
    path(
        "fleet/readiness/panel/",
        "cya.attention.readiness_views.panel",
        name="fleet-readiness-panel",
    ),
    # Inspection
    path("inspection/", "cya.inspections.views.vehicles", name="inspection"),
    path("inspection/search/", "cya.inspections.search_views.search", name="inspection-search"),
    path(
        "inspection/vehicles/<str:vehicle_id>/",
        "cya.inspections.views.vehicle",
        name="inspection-vehicle",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/seals/",
        "cya.seals.views.vehicle_seals",
        name="inspection-vehicle-seals",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/find-item/",
        "cya.inspections.views.vehicle_find_item",
        name="inspection-vehicle-find-item",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/print/",
        "cya.inspections.views.vehicle_print",
        name="inspection-vehicle-print",
    ),
    path(
        "inspection/kit-reference/",
        "cya.inspections.views.kit_reference",
        name="inspection-kit-reference",
    ),
    path(
        "inspection/sessions/<str:session_id>/",
        "cya.inspections.views.session",
        name="inspection-session",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/paper-entry/",
        "cya.inspections.paper_views.paper_entry_new",
        name="inspection-paper-entry-new",
    ),
    path(
        "inspection/paper-entry/<str:batch_id>/",
        "cya.inspections.paper_views.paper_entry",
        name="inspection-paper-entry",
    ),
    path(
        "inspection/paper-entry/<str:batch_id>/seals/",
        "cya.seals.views.paper_seals",
        name="inspection-paper-entry-seals",
    ),
    # Deficiencies
    path("problems/", "cya.deficiencies.workflow_views.deficiencies", name="deficiencies"),
    path("problems/queue/", "cya.deficiencies.workflow_views.queue", name="deficiency-queue"),
    path(
        "problems/<str:deficiency_id>/verification/",
        "cya.deficiencies.workflow_views.verification",
        name="deficiency-verification",
    ),
    path(
        "problems/<str:deficiency_id>/verification-items/",
        "cya.deficiencies.workflow_views.verification_items",
        name="deficiency-verification-items",
    ),
    path(
        "problems/<str:deficiency_id>/",
        "cya.deficiencies.workflow_views.deficiency",
        name="deficiencies-detail",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/problems/new/",
        "cya.deficiencies.workflow_views.report",
        name="inspection-deficiency-report",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/check-history/",
        "cya.deficiencies.workflow_views.checks",
        name="inspection-check-history",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/paper-entries/",
        "cya.deficiencies.workflow_views.paper_entries",
        name="inspection-paper-entries",
    ),
    # Status
    path("status/", "cya.operations.views.vehicles", name="status"),
    path("status/crew/", "cya.operations.crew_views.crew", name="vehicle-crew"),
    path(
        "status/vehicles/<str:vehicle_id>/", "cya.operations.views.vehicle", name="status-vehicle"
    ),
    path(
        "status/vehicles/<str:vehicle_id>/panel/",
        "cya.operations.views.panel",
        name="status-vehicle-panel",
    ),
    # Crew assignment settings
    path(
        "administration/crew-assignments/",
        "cya.operations.crew_views.limit_settings",
        name="crew-assignment-settings",
    ),
    # Inspection session settings
    path(
        "administration/inspection-sessions/",
        "cya.inspections.settings_views.resume_limit_settings",
        name="inspection-session-settings",
    ),
    # Deficiency configuration
    path(
        "administration/deficiency-configuration/",
        "cya.deficiencies.configuration_views.configuration_page",
        name="deficiency-configuration",
    ),
    path(
        "api/v1/deficiency-configuration",
        "cya.deficiencies.configuration_api.configuration_history",
        name="api-deficiency-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/categories",
        "cya.deficiencies.configuration_api.categories",
        name="api-deficiency-category-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/severities",
        "cya.deficiencies.configuration_api.severities",
        name="api-deficiency-severity-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/severities/reorder",
        "cya.deficiencies.configuration_api.reorder_severities",
        name="api-deficiency-severity-reorder",
    ),
    # Item alternate names
    path(
        "administration/item-names/",
        "cya.operations.item_alias_views.item_list",
        name="item-alternate-names",
    ),
    path(
        "administration/item-names/<str:item_id>/",
        "cya.operations.item_alias_views.item_names",
        name="item-alternate-name-detail",
    ),
    # Kit library
    path("administration/kits/", "cya.kits.views.library", name="kit-library"),
    path(
        "administration/kits/template.<str:fmt>",
        "cya.kits.views.template",
        name="kit-library-template",
    ),
    path(
        "administration/kits/export.<str:fmt>", "cya.kits.views.export", name="kit-library-export"
    ),
    # Kit definitions
    path(
        "administration/kit-definitions/",
        "cya.kits.definition_admin_views.definitions",
        name="kit-definitions",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/",
        "cya.kits.definition_admin_views.definition",
        name="kit-definition",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/items/new/",
        "cya.kits.definition_admin_views.definition_content",
        name="kit-definition-content-new",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/items/<uuid:item_id>/",
        "cya.kits.definition_admin_views.definition_content",
        name="kit-definition-content",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/duplicate/",
        "cya.kits.definition_admin_views.duplicate",
        name="kit-definition-duplicate",
    ),
    # Kit instances
    path(
        "administration/kit-inventory/",
        "cya.kits.inventory_views.inventory",
        name="kit-instance-inventory",
    ),
    path(
        "administration/kit-inventory/locations/",
        "cya.kits.location_views.kit_locations",
        name="kit-instance-locations",
    ),
    path(
        "administration/kit-inventory/vehicles/",
        "cya.kits.kit_instance_views.vehicles",
        name="kit-instance-vehicles",
    ),
    path(
        "administration/kit-inventory/<uuid:vehicle_id>/",
        "cya.kits.kit_instance_views.vehicle_kit_instances",
        name="vehicle-kit-instances",
    ),
    # Seal audits
    path(
        "administration/seal-audits/",
        "cya.seals.audit_views.audit_programs",
        name="seal-audit-programs",
    ),
    path(
        "administration/seal-audits/selections/<uuid:selection_id>/",
        "cya.seals.audit_views.selection_detail",
        name="seal-audit-selection",
    ),
    # Vehicle administration
    path(
        "administration/vehicles/",
        "cya.operations.vehicle_admin_views.vehicles",
        name="vehicle-admin-list",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/",
        "cya.operations.vehicle_admin_views.vehicle",
        name="vehicle-admin",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/bindings/",
        "cya.operations.binding_admin_views.bindings",
        name="vehicle-bindings",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/duplicate/",
        "cya.operations.vehicle_admin_views.duplicate",
        name="vehicle-duplicate",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/item-requirements/",
        "cya.operations.item_requirement_views.item_requirements",
        name="vehicle-item-requirements",
    ),
    # Positions
    path(
        "administration/positions/",
        "cya.operations.position_views.vehicles",
        name="position-vehicles",
    ),
    path(
        "administration/positions/<uuid:vehicle_id>/",
        "cya.operations.position_views.vehicle_positions",
        name="vehicle-positions",
    ),
    # Checklist templates
    path(
        "administration/checklists/",
        "cya.checklists.template_admin_views.templates",
        name="checklist-templates",
    ),
    path(
        "administration/checklists/<uuid:template_id>/",
        "cya.checklists.template_admin_views.template",
        name="checklist-template",
    ),
    path(
        "administration/checklists/<uuid:template_id>/items/new/",
        "cya.checklists.template_admin_views.template_item",
        name="checklist-template-item-new",
    ),
    path(
        "administration/checklists/<uuid:template_id>/items/<uuid:item_id>/",
        "cya.checklists.template_admin_views.template_item",
        name="checklist-template-item",
    ),
    path(
        "administration/checklists/<uuid:template_id>/duplicate/",
        "cya.checklists.template_admin_views.duplicate",
        name="checklist-template-duplicate",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/",
        "cya.checklists.override_admin_views.override",
        name="checklist-override",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/items/new/",
        "cya.checklists.override_admin_views.override_item",
        name="checklist-override-item-new",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/items/<uuid:item_id>/",
        "cya.checklists.override_admin_views.override_item",
        name="checklist-override-item",
    ),
    # Vehicle files
    path(
        "administration/vehicle-files/",
        "cya.operations.vehicle_views.vehicle_files_page",
        name="vehicle-files",
    ),
    path(
        "administration/vehicle-files/template.<str:fmt>",
        "cya.operations.vehicle_views.template",
        name="vehicle-file-template",
    ),
    path(
        "administration/vehicle-files/<uuid:vehicle_id>/export.<str:fmt>",
        "cya.operations.vehicle_views.export",
        name="vehicle-file-export",
    ),
]
