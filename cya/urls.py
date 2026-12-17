"""URL configuration. Further routes are added by the feature issues."""

from django.urls import include, path

from cya.accounts import admin_views as account_admin_views
from cya.accounts import views as accounts
from cya.attention import api as attention_api
from cya.attention import readiness_views
from cya.authorization import views as authorization
from cya.checks import api as check_api
from cya.conditions import api as condition_api
from cya.contact import views as contact_views
from cya.deficiencies import api as deficiency_api
from cya.deficiencies import configuration_api as deficiency_configuration_api
from cya.deficiencies import configuration_views as deficiency_configuration_views
from cya.deficiencies import photos_api as deficiency_photos_api
from cya.inspections import api as inspection_api
from cya.inspections import paper_views as inspection_paper_views
from cya.inspections import search_views as inspection_search_views
from cya.inspections import settings_views as inspection_settings_views
from cya.inspections import views as inspection_views
from cya.inspections import workflow_views
from cya.inventory import access_views as inventory_access_views
from cya.inventory import catalog_views as inventory_catalog_views
from cya.inventory import cost_views as inventory_cost_views
from cya.inventory import count_views as inventory_count_views
from cya.inventory import discrepancy_views as inventory_discrepancy_views
from cya.inventory import disposition_views as inventory_disposition_views
from cya.inventory import property_views as inventory_property_views
from cya.inventory import receipt_type_views as inventory_receipt_type_views
from cya.inventory import receiving_views as inventory_receiving_views
from cya.inventory import recipient_views as inventory_recipient_views
from cya.inventory import return_views as inventory_return_views
from cya.inventory import scan_views as inventory_scan_views
from cya.inventory import stock_views as inventory_stock_views
from cya.inventory import supplier_views as inventory_supplier_views
from cya.inventory import transfer_views as inventory_transfer_views
from cya.inventory import withdrawal_views as inventory_withdrawal_views
from cya.kits import (
    definition_admin_views,
    inventory_views,
    item_alias_views,
    kit_instance_views,
    location_views,
    position_views,
    vehicle_views,
)
from cya.kits import views as kit_views
from cya.notifications import api as notifications_api
from cya.notifications import expiry_views, relay_views
from cya.odometer import api as odometer_api
from cya.operations import api as operations_api
from cya.operations import (
    binding_admin_views,
    crew_views,
    item_requirement_views,
    override_admin_views,
    template_admin_views,
    vehicle_admin_views,
)
from cya.operations import views as operations_views
from cya.paper import api as paper_api
from cya.routing import tickets_views, troubleshoot_agency
from cya.seals import api as seal_api
from cya.seals import audit_views as seal_audit_views
from cya.seals import views as seal_views
from cya.shell import brand_views
from cya.shell import views as shell

urlpatterns = [
    path("", shell.home, name="home"),
    path("inventory/", shell.inventory, name="inventory-home"),
    path("inventory/access/", inventory_access_views.access, name="inventory-access"),
    path("inventory/stock/", inventory_stock_views.stock_list, name="inventory-stock"),
    path("inventory/value/", inventory_cost_views.stock_value, name="inventory-value"),
    path("inventory/receipts/", inventory_receiving_views.receipt_list, name="inventory-receipts"),
    path(
        "inventory/receipts/new/",
        inventory_receiving_views.receipt_new,
        name="inventory-receipt-new",
    ),
    path(
        "inventory/receipts/<str:receipt_id>/",
        inventory_receiving_views.receipt_detail,
        name="inventory-receipt",
    ),
    path("inventory/counts/", inventory_count_views.count_list, name="inventory-counts"),
    path(
        "inventory/counts/new/",
        inventory_count_views.count_new,
        name="inventory-count-new",
    ),
    # Before the count route, which would otherwise take ``spot`` as a count id.
    path(
        "inventory/counts/spot/",
        inventory_count_views.spot_new,
        name="inventory-count-spot",
    ),
    path(
        "inventory/counts/<str:count_id>/",
        inventory_count_views.count_detail,
        name="inventory-count",
    ),
    path(
        "inventory/withdrawals/",
        inventory_withdrawal_views.withdrawal_list,
        name="inventory-withdrawals",
    ),
    path(
        "inventory/withdrawals/new/",
        inventory_withdrawal_views.withdrawal_new,
        name="inventory-withdrawal-new",
    ),
    path(
        "inventory/withdrawals/<str:withdrawal_id>/",
        inventory_withdrawal_views.withdrawal_detail,
        name="inventory-withdrawal",
    ),
    path(
        "inventory/returns/",
        inventory_return_views.return_list,
        name="inventory-returns",
    ),
    path(
        "inventory/returns/new/",
        inventory_return_views.return_new,
        name="inventory-return-new",
    ),
    path(
        "inventory/returns/<str:return_id>/",
        inventory_return_views.return_detail,
        name="inventory-return",
    ),
    path(
        "inventory/destinations/",
        inventory_withdrawal_views.destination_list,
        name="inventory-destinations",
    ),
    path(
        "inventory/dispositions/",
        inventory_disposition_views.disposition_list,
        name="inventory-dispositions",
    ),
    path(
        "inventory/dispositions/new/",
        inventory_disposition_views.disposition_new,
        name="inventory-disposition-new",
    ),
    path(
        "inventory/dispositions/<str:disposition_id>/",
        inventory_disposition_views.disposition_detail,
        name="inventory-disposition",
    ),
    path(
        "inventory/disposition-reasons/",
        inventory_disposition_views.disposition_reason_list,
        name="inventory-disposition-reasons",
    ),
    path(
        "inventory/transfers/",
        inventory_transfer_views.transfer_list,
        name="inventory-transfers",
    ),
    path(
        "inventory/transfers/new/",
        inventory_transfer_views.transfer_new,
        name="inventory-transfer-new",
    ),
    path(
        "inventory/transfers/<str:transfer_id>/",
        inventory_transfer_views.transfer_detail,
        name="inventory-transfer",
    ),
    path(
        "inventory/transfers/<str:transfer_id>/receive/",
        inventory_transfer_views.transfer_receive,
        name="inventory-transfer-receive",
    ),
    path(
        "inventory/discrepancies/",
        inventory_discrepancy_views.discrepancy_list,
        name="inventory-discrepancies",
    ),
    path(
        "inventory/discrepancies/<str:discrepancy_id>/",
        inventory_discrepancy_views.discrepancy_detail,
        name="inventory-discrepancy",
    ),
    path("inventory/catalog/", inventory_catalog_views.catalog_list, name="inventory-catalog"),
    path(
        "inventory/catalog/<str:item_id>/",
        inventory_catalog_views.catalog_item,
        name="inventory-catalog-item",
    ),
    path(
        "inventory/suppliers/", inventory_supplier_views.supplier_list, name="inventory-suppliers"
    ),
    path(
        "inventory/suppliers/<str:supplier_id>/",
        inventory_supplier_views.supplier_detail,
        name="inventory-supplier",
    ),
    path(
        "inventory/receipt-types/",
        inventory_receipt_type_views.receipt_type_list,
        name="inventory-receipt-types",
    ),
    path(
        "inventory/recipients/",
        inventory_recipient_views.recipient_list,
        name="inventory-recipients",
    ),
    path(
        "inventory/recipients/<str:recipient_id>/",
        inventory_recipient_views.recipient_detail,
        name="inventory-recipient",
    ),
    path("inventory/property/", inventory_property_views.property_list, name="inventory-property"),
    path(
        "inventory/property/<str:asset_id>/",
        inventory_property_views.property_detail,
        name="inventory-property-asset",
    ),
    path("inventory/scan/", inventory_scan_views.scan, name="inventory-scan"),
    path("inventory/labels/", inventory_scan_views.labels, name="inventory-labels"),
    path("manifest.webmanifest", brand_views.manifest, name="web-manifest"),
    path("icons/<str:name>", brand_views.icon, name="brand-icon"),
    path("fleet/readiness/", readiness_views.screen, name="fleet-readiness"),
    path("fleet/readiness/panel/", readiness_views.panel, name="fleet-readiness-panel"),
    path("inspection/", inspection_views.vehicles, name="inspection"),
    # RPT-1 (issue #485): search the agency's inspections and paper entries.
    path("inspection/search/", inspection_search_views.search, name="inspection-search"),
    path(
        "inspection/vehicles/<str:vehicle_id>/",
        inspection_views.vehicle,
        name="inspection-vehicle",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/seals/",
        seal_views.vehicle_seals,
        name="inspection-vehicle-seals",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/find-item/",
        inspection_views.vehicle_find_item,
        name="inspection-vehicle-find-item",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/print/",
        inspection_views.vehicle_print,
        name="inspection-vehicle-print",
    ),
    path(
        "inspection/kit-reference/",
        inspection_views.kit_reference,
        name="inspection-kit-reference",
    ),
    path(
        "inspection/sessions/<str:session_id>/",
        inspection_views.session,
        name="inspection-session",
    ),
    # SPEC 8.0.0 REC-5, 7.9 (issue #9 Part B6): Paper entry setup and the paper checklist screen.
    path(
        "inspection/vehicles/<str:vehicle_id>/paper-entry/",
        inspection_paper_views.paper_entry_new,
        name="inspection-paper-entry-new",
    ),
    path(
        "inspection/paper-entry/<str:batch_id>/",
        inspection_paper_views.paper_entry,
        name="inspection-paper-entry",
    ),
    # SPEC 8.5.0 LATE-7 (issue #9 Part B6c): the sheet's seal records.
    path(
        "inspection/paper-entry/<str:batch_id>/seals/",
        seal_views.paper_seals,
        name="inspection-paper-entry-seals",
    ),
    path("problems/", workflow_views.deficiencies, name="deficiencies"),
    path("problems/queue/", workflow_views.queue, name="deficiency-queue"),
    path(
        "problems/<str:deficiency_id>/verification/",
        workflow_views.verification,
        name="deficiency-verification",
    ),
    path(
        "problems/<str:deficiency_id>/verification-items/",
        workflow_views.verification_items,
        name="deficiency-verification-items",
    ),
    path("problems/<str:deficiency_id>/", workflow_views.deficiency, name="deficiencies-detail"),
    path(
        "inspection/vehicles/<str:vehicle_id>/problems/new/",
        workflow_views.report,
        name="inspection-deficiency-report",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/check-history/",
        workflow_views.checks,
        name="inspection-check-history",
    ),
    path(
        "inspection/vehicles/<str:vehicle_id>/paper-entries/",
        workflow_views.paper_entries,
        name="inspection-paper-entries",
    ),
    path("status/", operations_views.vehicles, name="status"),
    path("status/crew/", crew_views.crew, name="vehicle-crew"),
    path(
        "status/vehicles/<str:vehicle_id>/",
        operations_views.vehicle,
        name="status-vehicle",
    ),
    path(
        "status/vehicles/<str:vehicle_id>/panel/",
        operations_views.panel,
        name="status-vehicle-panel",
    ),
    path("administration/", shell.administration, name="administration"),
    path(
        "administration/deficiency-configuration/",
        deficiency_configuration_views.configuration_page,
        name="deficiency-configuration",
    ),
    path("administration/roles/", authorization.roles, name="administration-roles"),
    path(
        "administration/accounts/",
        account_admin_views.accounts,
        name="administration-accounts",
    ),
    path(
        "administration/roles/<uuid:target_id>/history/",
        authorization.role_history,
        name="administration-role-history",
    ),
    path("administration/mail-relay/", relay_views.mail_relay, name="mail-relay"),
    path(
        "administration/system-administrator-access/",
        troubleshoot_agency.system_administrator_access,
        name="system-administrator-access",
    ),
    path(
        "administration/crew-assignments/",
        crew_views.limit_settings,
        name="crew-assignment-settings",
    ),
    path(
        "administration/item-names/",
        item_alias_views.item_list,
        name="item-alternate-names",
    ),
    path(
        "administration/item-names/<str:item_id>/",
        item_alias_views.item_names,
        name="item-alternate-name-detail",
    ),
    path(
        "administration/inspection-sessions/",
        inspection_settings_views.resume_limit_settings,
        name="inspection-session-settings",
    ),
    path(
        "administration/expiration-warnings/",
        expiry_views.expiry_warning_settings,
        name="expiry-warning-settings",
    ),
    path("administration/kits/", kit_views.library, name="kit-library"),
    path(
        "administration/kits/template.<str:fmt>",
        kit_views.template,
        name="kit-library-template",
    ),
    path("administration/kits/export.<str:fmt>", kit_views.export, name="kit-library-export"),
    path(
        "administration/kit-definitions/",
        definition_admin_views.definitions,
        name="kit-definitions",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/",
        definition_admin_views.definition,
        name="kit-definition",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/items/new/",
        definition_admin_views.definition_content,
        name="kit-definition-content-new",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/items/<uuid:item_id>/",
        definition_admin_views.definition_content,
        name="kit-definition-content",
    ),
    path(
        "administration/kit-definitions/<uuid:definition_id>/duplicate/",
        definition_admin_views.duplicate,
        name="kit-definition-duplicate",
    ),
    path(
        "administration/kit-instances/",
        inventory_views.inventory,
        name="kit-instance-inventory",
    ),
    path(
        "administration/kit-instances/locations/",
        location_views.kit_locations,
        name="kit-instance-locations",
    ),
    path(
        "administration/seal-audits/",
        seal_audit_views.audit_programs,
        name="seal-audit-programs",
    ),
    path(
        "administration/seal-audits/selections/<uuid:selection_id>/",
        seal_audit_views.selection_detail,
        name="seal-audit-selection",
    ),
    path(
        "administration/kit-instances/vehicles/",
        kit_instance_views.vehicles,
        name="kit-instance-vehicles",
    ),
    path(
        "administration/kit-instances/<uuid:vehicle_id>/",
        kit_instance_views.vehicle_kit_instances,
        name="vehicle-kit-instances",
    ),
    path("administration/vehicles/", vehicle_admin_views.vehicles, name="vehicle-admin-list"),
    path(
        "administration/vehicles/<uuid:vehicle_id>/",
        vehicle_admin_views.vehicle,
        name="vehicle-admin",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/bindings/",
        binding_admin_views.bindings,
        name="vehicle-bindings",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/duplicate/",
        vehicle_admin_views.duplicate,
        name="vehicle-duplicate",
    ),
    path(
        "administration/vehicles/<uuid:vehicle_id>/item-requirements/",
        item_requirement_views.item_requirements,
        name="vehicle-item-requirements",
    ),
    path("administration/positions/", position_views.vehicles, name="position-vehicles"),
    path(
        "administration/positions/<uuid:vehicle_id>/",
        position_views.vehicle_positions,
        name="vehicle-positions",
    ),
    path(
        "administration/checklists/",
        template_admin_views.templates,
        name="checklist-templates",
    ),
    path(
        "administration/checklists/<uuid:template_id>/",
        template_admin_views.template,
        name="checklist-template",
    ),
    path(
        "administration/checklists/<uuid:template_id>/items/new/",
        template_admin_views.template_item,
        name="checklist-template-item-new",
    ),
    path(
        "administration/checklists/<uuid:template_id>/items/<uuid:item_id>/",
        template_admin_views.template_item,
        name="checklist-template-item",
    ),
    path(
        "administration/checklists/<uuid:template_id>/duplicate/",
        template_admin_views.duplicate,
        name="checklist-template-duplicate",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/",
        override_admin_views.override,
        name="checklist-override",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/items/new/",
        override_admin_views.override_item,
        name="checklist-override-item-new",
    ),
    path(
        "administration/checklists/<uuid:template_id>/vehicles/<uuid:vehicle_id>/items/"
        "<uuid:item_id>/",
        override_admin_views.override_item,
        name="checklist-override-item",
    ),
    path(
        "administration/vehicle-files/",
        vehicle_views.vehicle_files_page,
        name="vehicle-files",
    ),
    path(
        "administration/vehicle-files/template.<str:fmt>",
        vehicle_views.template,
        name="vehicle-file-template",
    ),
    path(
        "administration/vehicle-files/<uuid:vehicle_id>/export.<str:fmt>",
        vehicle_views.export,
        name="vehicle-file-export",
    ),
    path("api/v1/checks", check_api.checks, name="api-checks"),
    path("api/v1/seals/<str:action>", seal_api.command, name="api-seal-command"),
    path(
        "api/v1/vehicles/<str:vehicle_id>/seals",
        seal_api.vehicle_subjects,
        name="api-seal-subjects",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/seals/<str:kind>/<str:subject_id>",
        seal_api.inspection_scope,
        name="api-seal-scope",
    ),
    path("api/v1/inspection-sessions", inspection_api.sessions, name="api-inspection-sessions"),
    path(
        "api/v1/inspection-sessions/<str:session_id>/reopen",
        inspection_api.reopen,
        name="api-inspection-session-reopen",
    ),
    path(
        "api/v1/inspection-sessions/<str:session_id>/end",
        inspection_api.end,
        name="api-inspection-session-end",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/checklist",
        attention_api.checklist,
        name="api-vehicle-checklist",
    ),
    path(
        "api/v1/me/view-preferences",
        attention_api.view_preferences,
        name="api-view-preferences",
    ),
    path(
        "api/v1/obligations/<str:obligation_id>/unable-completions",
        condition_api.complete_unable,
        name="api-obligation-unable-completions",
    ),
    path(
        "api/v1/obligation-determinations/<str:determination_id>/invalidations",
        condition_api.invalidate_completion,
        name="api-obligation-determination-invalidations",
    ),
    path(
        "api/v1/checks/<str:check_id>/corrections",
        check_api.corrections,
        name="api-check-corrections",
    ),
    path(
        "api/v1/checks/<str:check_id>/invalidations",
        check_api.invalidations,
        name="api-check-invalidations",
    ),
    path("api/v1/fleet-readiness", readiness_views.api, name="api-fleet-readiness"),
    path("api/v1/deficiencies", deficiency_api.deficiencies, name="api-deficiencies"),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/photos",
        deficiency_photos_api.photos,
        name="api-deficiency-photos",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/photos/<str:photo_id>/image",
        deficiency_photos_api.photo_image,
        name="api-deficiency-photo-image",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/photos/<str:photo_id>/removals",
        deficiency_photos_api.photo_removals,
        name="api-deficiency-photo-removals",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/photos/<str:photo_id>/purges",
        deficiency_photos_api.photo_purges,
        name="api-deficiency-photo-purges",
    ),
    path(
        "api/v1/deficiency-configuration",
        deficiency_configuration_api.configuration_history,
        name="api-deficiency-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/categories",
        deficiency_configuration_api.categories,
        name="api-deficiency-category-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/severities",
        deficiency_configuration_api.severities,
        name="api-deficiency-severity-configuration",
    ),
    path(
        "api/v1/deficiency-configuration/severities/reorder",
        deficiency_configuration_api.reorder_severities,
        name="api-deficiency-severity-reorder",
    ),
    path(
        "api/v1/deficiency-severities",
        deficiency_api.severities,
        name="api-deficiency-severities",
    ),
    path(
        "api/v1/deficiencies/suggestions",
        deficiency_api.suggestions,
        name="api-deficiency-suggestions",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/links",
        deficiency_api.links,
        name="api-deficiency-links",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/link-removals",
        deficiency_api.link_removals,
        name="api-deficiency-link-removals",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/severity-changes",
        deficiency_api.severity_changes,
        name="api-deficiency-severity-changes",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/severity",
        deficiency_api.severity,
        name="api-deficiency-severity",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/assignments",
        deficiency_api.assignments,
        name="api-deficiency-assignments",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/deadlines",
        deficiency_api.deadlines,
        name="api-deficiency-deadlines",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/work-starts",
        deficiency_api.work_starts,
        name="api-deficiency-work-starts",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/corrections",
        deficiency_api.corrections,
        name="api-deficiency-corrections",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/assignment",
        deficiency_api.assignment,
        name="api-deficiency-assignment",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/dependencies",
        deficiency_api.dependencies,
        name="api-deficiency-dependencies",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/dependency-revisions",
        deficiency_api.dependency_revisions,
        name="api-deficiency-dependency-revisions",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/dependency-exits",
        deficiency_api.dependency_exits,
        name="api-deficiency-dependency-exits",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/dependency",
        deficiency_api.dependency_record,
        name="api-deficiency-dependency",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/progress-notes",
        deficiency_api.progress_notes,
        name="api-deficiency-progress-notes",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/extension-requests",
        deficiency_api.extension_requests,
        name="api-deficiency-extension-requests",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/extension-decisions",
        deficiency_api.extension_decisions,
        name="api-deficiency-extension-decisions",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/deadline",
        deficiency_api.deadline_record,
        name="api-deficiency-deadline",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/escalation-acknowledgements",
        deficiency_api.escalation_acknowledgements,
        name="api-deficiency-escalation-acknowledgements",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/escalation-acknowledgement",
        deficiency_api.escalation_acknowledgement,
        name="api-deficiency-escalation-acknowledgement",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/administrator-closures",
        deficiency_api.administrator_closures,
        name="api-deficiency-administrator-closures",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/empty-scope-closures",
        deficiency_api.empty_scope_closures,
        name="api-deficiency-empty-scope-closures",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/scope-expansions",
        deficiency_api.scope_expansions,
        name="api-deficiency-scope-expansions",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/check-suspensions",
        deficiency_api.check_suspensions,
        name="api-deficiency-check-suspensions",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/check-suspension-ends",
        deficiency_api.check_suspension_ends,
        name="api-deficiency-check-suspension-ends",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/added-verifications",
        deficiency_api.added_verifications,
        name="api-deficiency-added-verifications",
    ),
    path(
        "api/v1/deficiencies/<str:deficiency_id>/administrator-reopenings",
        deficiency_api.administrator_reopenings,
        name="api-deficiency-administrator-reopenings",
    ),
    path(
        "api/v1/deficiency-acknowledgement-maximum",
        deficiency_api.acknowledgement_maximum,
        name="api-deficiency-acknowledgement-maximum",
    ),
    path(
        "api/v1/deficiency-age-rule",
        deficiency_api.age_rule,
        name="api-deficiency-age-rule",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/status",
        operations_api.vehicle_status,
        name="api-vehicle-status",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/ad-hoc-inspections",
        operations_api.ad_hoc_inspections,
        name="api-ad-hoc-inspections",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/status-changes",
        operations_api.status_changes,
        name="api-vehicle-status-changes",
    ),
    path(
        "api/v1/vehicles/<str:vehicle_id>/status-requests",
        operations_api.status_requests,
        name="api-vehicle-status-requests",
    ),
    path(
        "api/v1/status-requests",
        operations_api.pending_status_requests,
        name="api-status-requests",
    ),
    path(
        "api/v1/status-requests/<str:request_id>/decisions",
        operations_api.decisions,
        name="api-status-request-decisions",
    ),
    path("api/v1/odometer-entries", odometer_api.odometer_entries, name="api-odometer-entries"),
    # SPEC 8.0.0 7.9 (issue #9 Part B): paper entry of outage records.
    path("api/v1/paper-entry-batches", paper_api.batches, name="api-paper-entry-batches"),
    path(
        "api/v1/paper-entry-batches/<str:batch_id>/invalidations",
        paper_api.invalidations,
        name="api-paper-entry-batch-invalidations",
    ),
    path("api/v1/paper-entry-performers", paper_api.performers, name="api-paper-entry-performers"),
    path(
        "api/v1/readings/<str:kind>/<str:reading_id>/corrections",
        odometer_api.reading_corrections,
        name="api-reading-corrections",
    ),
    path(
        "api/v1/readings/<str:kind>/<str:reading_id>/invalidations",
        odometer_api.reading_invalidations,
        name="api-reading-invalidations",
    ),
    path("auth/login/", accounts.sign_in, name="sign-in"),
    path("auth/callback/", accounts.callback, name="sign-in-callback"),
    path("system-admin/", include("cya.routing.admin_urls")),
    # SPEC 12.1.0 TEN-16 (issue #425): the website's contact handler posts each message here.
    path("intake/contact/", tickets_views.contact_intake, name="contact-intake"),
    path("contact/", contact_views.contact, name="contact"),
    path("api/v1/notifications", notifications_api.notifications, name="api-notifications"),
    path(
        "api/v1/notifications/<str:notification_id>/reads",
        notifications_api.reads,
        name="api-notification-reads",
    ),
    path(
        "api/v1/notification-preferences",
        notifications_api.preferences,
        name="api-notification-preferences",
    ),
    path("api/v1/notification-policy", notifications_api.policy, name="api-notification-policy"),
    path(
        "api/v1/notification-recipients",
        notifications_api.recipient_rules,
        name="api-notification-recipients",
    ),
    path(
        "api/v1/notification-failures", notifications_api.failures, name="api-notification-failures"
    ),
    path("auth/status/", accounts.status, name="sign-in-status"),
    path("auth/logout/", accounts.sign_out, name="sign-out"),
]
