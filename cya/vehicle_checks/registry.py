"""What the vehicle checks module registers with core (issue #723).

Core collects these entries instead of listing vehicle checks' own: the route marks
(cya.routing.modules), the view-as and offboarding marks (cya.view_as.routes), the audit target
types (cya.core.audit_repository), the audit table classification (tools/audit_enforcement.py)
and the test registries that name vehicle checks tables. A vehicle checks feature changes this
module, not the core files. The URL patterns themselves are in cya/vehicle_checks/urls.py.

Plain data only: importing this module loads no model and needs no settings, because
tools/audit_enforcement.py imports it outside Django.
"""

from types import MappingProxyType

# Routes ---------------------------------------------------------------------------------------

# The vehicle checks module's routes (SPEC 16.0.0 TEN-7): answered only for an agency that has the
# module (cya.routing.modules.ModuleMiddleware).
ROUTES = frozenset(
    {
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
        "inspection-paper-entries",
        "status",
        "status-vehicle",
        "status-vehicle-panel",
        "vehicle-crew",
        "crew-assignment-settings",
        "inspection-session-settings",
        "deficiency-configuration",
        "api-deficiency-configuration",
        "api-deficiency-category-configuration",
        "api-deficiency-severity-configuration",
        "api-deficiency-severity-reorder",
        "item-alternate-names",
        "item-alternate-name-detail",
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
        "api-deficiency-photos",
        "api-deficiency-photo-image",
        "api-deficiency-photo-removals",
        "api-deficiency-photo-purges",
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
        "vehicle-live-updates",
    }
)

# URL names for view-as route inventory (the live-updates name is a websocket route).
URL_NAMES = ROUTES - {"vehicle-live-updates"}

# View-as (SPEC TEN-15, issue #414) and offboarding (TEN-14, issue #335) marks, collected by
# cya.view_as.routes; a URL name listed in neither set is refused there.
VIEW_AS_READABLE = frozenset(
    {
        "fleet-readiness",
        "fleet-readiness-panel",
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
        "vehicle-live-updates",
        "crew-assignment-settings",
        "inspection-session-settings",
        "deficiency-configuration",
        "item-alternate-names",
        "item-alternate-name-detail",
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
    }
)

# While offboarding, the vehicle checks pages an Administrator could read stay readable, so the
# agency can take its records.
READABLE_WHILE_OFFBOARDING = frozenset(
    {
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
        "inspection-paper-entries",
        "status",
        "status-vehicle",
        "status-vehicle-panel",
        "vehicle-crew",
        "crew-assignment-settings",
        "inspection-session-settings",
        "item-alternate-names",
        "item-alternate-name-detail",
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
        "api-deficiency-photos",
        "api-deficiency-photo-image",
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
    }
)

# Audit ----------------------------------------------------------------------------------------

# Active deficiency audit targets resolve to models owned by the deficiencies module.
AUDIT_TARGET_MODELS = MappingProxyType(
    {
        "DEFICIENCY": "cya.deficiencies.models.Deficiency",
        "DEFICIENCY_PHOTO": "cya.deficiencies.models.DeficiencyPhoto",
        "STORED_FILE": "cya.deficiencies.models.StoredFile",
    }
)

# The audit classification of vehicle checks' tables (tools/audit_enforcement.py; the A and M rows
# of docs/data-model-contracts.md). The database guards themselves stay migration-owned.
APPEND_ONLY_TABLES = frozenset(
    """
deficiency_place deficiency_requirement_map deficiency_age_rule deficiency_acknowledgement_rule
deficiency_photo deficiency_photo_event deficiency_scope_expansion
""".split()
)

MUTABLE_TABLES = frozenset()

VERSIONED_TABLES = frozenset()

# TEST_TRUNCATE_TABLES is intentionally absent: this module does not expand the shared
# cleanup inventory, which could hide leaked rows in existing tests.

# Actions --------------------------------------------------------------------------------------

# §3.3a: each permission action (cya.authorization.policy.POLICY). Vehicle checks actions.
ACTIONS = frozenset(
    {
        "record_check",
        "open_join_inspection_session",
        "rejoin_inspection_session",
        "end_inspection_session",
        "set_inspection_resume_limit",
        "configure_problem_limits",
        "correct_check",
        "record_independent_check",
        "invalidate_others_check",
        "enter_own_paper_record",
        "enter_paper_record_for_others",
        "invalidate_paper_entry_batch",
        "invalidate_mistaken_normal_paper_check",
        "create_deficiency",
        "add_deficiency_photo",
        "remove_deficiency_photo",
        "purge_deficiency_photo",
        "link_unlink_deficiencies",
        "assign_deficiency_deadline",
        "update_external_dependency",
        "add_progress_note",
        "request_extension",
        "decide_extension",
        "expand_verification",
        "acknowledge_escalation",
        "complete_unable_inspect",
        "invalidate_unable_completion",
        "suspend_routine_checks",
        "close_deficiency_by_verification",
        "explicit_deficiency_close",
        "close_empty_scope_deficiency",
        "reported_in_error_by_correction",
        "request_ad_hoc_inspection",
        "set_vehicle_status",
        "draft_edit_template",
        "publish_template",
        "approve_stock_deviation",
        "approve_early_deviation_termination",
        "manage_item_alternate_names",
        "configure_schedules_thresholds_notifications",
        "export_saved_filters",
        "verify_break_reseal_kit_seal",
        "request_kit_audit",
        "manage_kit_audit_programs",
        "exempt_kit_audit",
        "manage_kit_assignment",
        "designate_sealable",
        "manage_kit_definitions",
        "import_configuration",
        "export_configuration",
        "set_configuration_keys",
        "manage_vehicle_positions",
        "manage_vehicles",
        "bind_unbind_template",
        "duplicate_configuration",
        "configure_deficiency_categories_severities",
        "regrade_deficiency_severity",
        "record_deficiency_correction",
        "assign_own_vehicle",
        "correct_vehicle_crew",
        "manage_vehicle_assignments",
        "view_current_crew",
        "view_vehicle_assignment_history",
    }
)

# Notification events --------------------------------------------------------------------------

# Shared notification endpoints are core, but each event is owned by the module that produces it.
# Unknown event types fail closed so adding a producer requires an explicit module decision.
NOTIFICATION_EVENTS = MappingProxyType(
    {
        "deficiency.assigned": "vehicle_checks",
        "deficiency.reopened_verification_added": "vehicle_checks",
        "deficiency.reopened_verification_invalidated": "vehicle_checks",
        "deficiency.reopened_by_administrator": "vehicle_checks",
        "deficiency.reopened_reported_in_error": "vehicle_checks",
        "deficiency.correction_notice": "vehicle_checks",
        "deficiency.extension_requested": "vehicle_checks",
        "deficiency.extension_decided": "vehicle_checks",
        "deficiency.deadline_overdue": "vehicle_checks",
        "deficiency.administrator_closed": "vehicle_checks",
        "check.supervisor_completion_voided": "vehicle_checks",
        "vehicle.status_changed": "vehicle_checks",
        "vehicle.status_change_requested": "vehicle_checks",
        "vehicle.status_request_decided": "vehicle_checks",
        "session.reopened": "vehicle_checks",
        "deficiency.reported": "vehicle_checks",
        "vehicle.check_due": "vehicle_checks",
        "vehicle_assignment.changed": "vehicle_checks",
        "vehicle_assignment.moved_off": "vehicle_checks",
        "vehicle.expiration_warning": "vehicle_checks",
        "seal_audit.selected": "vehicle_checks",
        "seal_audit.fulfilled": "vehicle_checks",
    }
)

# Jobs -----------------------------------------------------------------------------------------

# Recurring per-agency jobs (the commands for_agencies runs), by the work they produce.
JOBS = MappingProxyType(
    {
        "notify_check_due": "vehicle_checks",
        "notify_expiration_warnings": "vehicle_checks",
        "select_kit_audits": "vehicle_checks",
    }
)

# Command apps ---------------------------------------------------------------------------------

# Commands use an explicit owner when provided, otherwise their preparing application is marked.
APPS = frozenset(
    {
        "cya.attention",
        "cya.checklists",
        "cya.checks",
        "cya.conditions",
        "cya.deficiencies",
        "cya.inspections",
        "cya.kits",
        "cya.obligations",
        "cya.odometer",
        "cya.operations",
        "cya.paper",
        "cya.schedules",
        "cya.seals",
    }
)

# Combined marks -------------------------------------------------------------------------------

# Combined catalog mapping is owned by the inventory module registry.
COMBINED = MappingProxyType({})

# URL configurations ---------------------------------------------------------------------------

# Vehicle checks routes keep their existing root URL paths.
URLCONFS = (("", "cya.vehicle_checks.urls"),)

# Organization seeders -------------------------------------------------------------------------

# Organization-level data that the module seeds for new organizations.
ORGANIZATION_SEEDERS = ("cya.vehicle_checks.facade.seed_organization",)

# After-command hooks ---------------------------------------------------------------------------

# Called by cya.core.audit_commands after a command's domain effects and before its success audit,
# in the same transaction. A failure rolls the whole command back.
AFTER_COMMAND = ("cya.vehicle_checks.facade.after_command",)

# Home panels ----------------------------------------------------------------------------------

# The Vehicle checks readers for Home and the Problems badge (cya/shell/home.py), by the name core
# calls them. Home's panels are called only for an agency that has the module (TEN-7).
HOME_PANELS = MappingProxyType(
    {
        "in_progress": "cya.vehicle_checks.facade.home_in_progress",
        "readiness": "cya.vehicle_checks.facade.home_readiness",
        "due_today": "cya.vehicle_checks.facade.home_due_today",
        "problems": "cya.vehicle_checks.facade.home_problems",
        "expiring": "cya.vehicle_checks.facade.home_expiring",
        "open_problem_count": "cya.vehicle_checks.facade.home_open_problem_count",
        "last_check": "cya.vehicle_checks.facade.home_last_check",
        "supervisor": "cya.vehicle_checks.facade.home_supervisor",
        "mine": "cya.vehicle_checks.facade.home_mine",
        "vehicle_choices": "cya.vehicle_checks.facade.home_vehicle_choices",
        "zone_of": "cya.vehicle_checks.facade.home_zone_of",
        "message_for": "cya.vehicle_checks.facade.home_message_for",
    }
)

# Troubleshooting sections ----------------------------------------------------------------------

# Core's system-administrator troubleshooting reads call these for the Ambulance checks data.
TROUBLESHOOT_SECTIONS = MappingProxyType(
    {
        "configuration": "cya.vehicle_checks.facade.troubleshoot_configuration",
        "vehicle": "cya.vehicle_checks.facade.troubleshoot_vehicle",
        "vehicle_ids_by_name": "cya.vehicle_checks.facade.troubleshoot_vehicle_ids_by_name",
    }
)

# Live updates and crew recipients -----------------------------------------------------------

# Core's live-update sockets ask these whether a user may read a vehicle and a session, and the
# notification recipients ask for a vehicle's crew. A missing authorizer refuses the socket.
LIVE_UPDATE_AUTHORIZERS = MappingProxyType(
    {
        "vehicle": "cya.vehicle_checks.facade.live_vehicle",
        "session_participant": "cya.vehicle_checks.facade.live_session_participant",
    }
)
NOTIFICATION_RECIPIENTS = MappingProxyType(
    {"VEHICLE_CREW": "cya.vehicle_checks.facade.vehicle_crew"}
)

# Agency time-zone change --------------------------------------------------------------------

# Core's zone change (the fence, the lock, the job and the receipts) reaches the Ambulance checks
# schedules through these. A missing hook raises: it never reads as "no receipt".
ZONE_CHANGE = MappingProxyType(
    {
        "ZoneChange": "cya.vehicle_checks.facade.zone_change_spec",
        "plan_zone_change": "cya.vehicle_checks.facade.zone_plan_zone_change",
        "apply_zone_change": "cya.vehicle_checks.facade.zone_apply_zone_change",
        "receipt_exists": "cya.vehicle_checks.facade.zone_receipt_exists",
        "current_revisions": "cya.vehicle_checks.facade.zone_current_revisions",
        "later_revisions": "cya.vehicle_checks.facade.zone_later_revisions",
    }
)

# Vehicles and readings for core's maintenance records (SPEC 19.0.0 MNT-9, issue #807).
VEHICLE_RECORDS = MappingProxyType(
    {
        "vehicles": "cya.vehicle_checks.facade.vehicle_records",
        "current_readings": "cya.vehicle_checks.facade.vehicle_current_readings",
        "latest_readings": "cya.vehicle_checks.facade.vehicle_latest_readings",
        "plan_correction": "cya.vehicle_checks.facade.vehicle_plan_correction",
        "plan_invalidation": "cya.vehicle_checks.facade.vehicle_plan_invalidation",
        "plan_readings": "cya.vehicle_checks.facade.vehicle_plan_readings",
        "problems": "cya.vehicle_checks.facade.vehicle_problems",
        "readings_history": "cya.vehicle_checks.facade.vehicle_readings_history",
        "reading_changes_after": "cya.vehicle_checks.facade.vehicle_reading_changes_after",
    }
)

# Route fixtures -------------------------------------------------------------------------------

# This module has no route fixtures yet.
ROUTE_FIXTURES = ()

# Schema links ---------------------------------------------------------------------------------

# Schema links for the module.
SCHEMA_LINKS = (
    # cya.module_links holds the keys and trigger rules between Inventory and Ambulance checks.
    {"from": "full", "target": "cya_checklists", "spec": "SPEC 10.13 accountable property"},
    {"from": "full", "target": "cya_checks", "spec": "SPEC 11.12 checks of assets"},
    {"from": "full", "target": "cya_conditions", "spec": "SPEC 11.12 determinations about assets"},
    {"from": "full", "target": "cya_deficiencies", "spec": "SPEC 8 deficiency lifecycle"},
    {"from": "full", "target": "cya_inspections", "spec": "SPEC 11.12 sessions about assets"},
    {"from": "full", "target": "cya_obligations", "spec": "SPEC 11.12 obligations of assets"},
    {"from": "full", "target": "cya_odometer", "spec": "SPEC 11.5 readings of work done"},
)

# Role guards ----------------------------------------------------------------------------------

# Role guards for the module.
ROLE_GUARDS = MappingProxyType({})

# Role bootstrap -------------------------------------------------------------------------------

# Role bootstrap hooks for the module.
ROLE_BOOTSTRAP = MappingProxyType({})

# Navigation -----------------------------------------------------------------------------------

# The shell itself lists this module's pages.
WORKSPACE_NAVIGATION = ()
ADMINISTRATION_OFFERED = ()
ADMINISTRATION_PAGES = ()
