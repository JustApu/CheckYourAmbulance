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

# Every URL name cya/vehicle_checks/urls.py defines.
URL_NAMES = ROUTES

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
        "administration",
        "system-administrator-access",
        "crew-assignment-settings",
        "inspection-session-settings",
        "expiry-warning-settings",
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
    }
)

# Audit ----------------------------------------------------------------------------------------

# Audit event target types and the cya.vehicle_checks.models class each names. The audit writer
# (cya.core.audit_repository.append_audit) imports the model only for its own target type.
AUDIT_TARGET_MODELS = MappingProxyType(
    {
        "CHECK_RECORD": "CheckRecord",
        "CHECK_EVENT": "CheckEvent",
        "CHECK_OBLIGATION_LINK": "CheckObligationLink",
        "SESSION_PARTICIPANT": "SessionParticipant",
        "SESSION_EVENT": "SessionEvent",
        "SESSION_RESUME_LIMIT": "SessionResumeLimit",
        "DEFICIENCY_AFFECTED_ITEM": "DeficiencyAffectedItem",
        "DEFICIENCY_PLACE": "DeficiencyPlace",
        "DEFICIENCY_REQUIREMENT_MAP": "DeficiencyRequirementMap",
        "DEFICIENCY_EVENT": "DeficiencyEvent",
        "DEFICIENCY_EVIDENCE": "DeficiencyEvidence",
        "DEFICIENCY_LINK": "DeficiencyLink",
        "DEFICIENCY_AGE_RULE": "DeficiencyAgeRule",
        "DEFICIENCY_ACKNOWLEDGEMENT_RULE": "DeficiencyAcknowledgementRule",
        "DEFICIENCY_PHOTO": "DeficiencyPhoto",
        "DEFICIENCY_PHOTO_EVENT": "DeficiencyPhotoEvent",
        "DEFICIENCY_CATEGORY": "DeficiencyCategory",
        "DEFICIENCY_SEVERITY": "DeficiencySeverity",
        "DEFICIENCY_SCOPE_EXPANSION": "DeficiencyScopeExpansion",
        "DEFICIENCY_CLOSURE": "DeficiencyClosure",
        "DEFICIENCY_CORRECTION": "DeficiencyCorrection",
        "DEFICIENCY_DEATH": "DeficiencyDeath",
        "DEFICIENCY_EXTENSION": "DeficiencyExtension",
        "DEFICIENCY_PRIORITY": "DeficiencyPriority",
        "DEFICIENCY_STATUS": "DeficiencyStatus",
        "DEFICIENCY_VERIFICATION": "DeficiencyVerification",
        "DEFICIENCY_WORK_START": "DeficiencyWorkStart",
        "DEFICIENCY_WORK_END": "DeficiencyWorkEnd",
        "DEFICIENCY_WORKER": "DeficiencyWorker",
        "DEFICIENCY_DEPENDENCY": "DeficiencyDependency",
        "DEFICIENCY_DEPENDENCY_EXIT": "DeficiencyDependencyExit",
        "DEFICIENCY_DEPENDENCY_REVISION": "DeficiencyDependencyRevision",
        "DEFICIENCY_PROGRESS_NOTE": "DeficiencyProgressNote",
        "DEFICIENCY_SEVERITY_CHANGE": "DeficiencySeverityChange",
        "DEFICIENCY_LINK_REMOVAL": "DeficiencyLinkRemoval",
        "DEFICIENCY_PHOTO_REMOVAL": "DeficiencyPhotoRemoval",
        "DEFICIENCY_PHOTO_PURGE": "DeficiencyPhotoPurge",
        "DEFICIENCY_PHOTO_PURGE_OUTBOX": "DeficiencyPhotoPurgeOutbox",
        "DEFICIENCY_PHOTO_PURGE_DELIVERY": "DeficiencyPhotoPurgeDelivery",
        "DEFICIENCY_PHOTO_PURGE_ARCHIVE_DELETion": "DeficiencyPhotoPurgeArchiveDeletion",
        "DEFICIENCY_ADMINISTRATOR_CLOSURE": "DeficiencyAdministratorClosure",
        "DEFICIENCY_ADMINISTRATOR_REOPENING": "DeficiencyAdministratorReopening",
        "DEFICIENCY_ADMINISTRATOR_REOPENING_ENTRY": "DeficiencyAdministratorReopeningEntry",
        "DEFICIENCY_EMPTY_SCOPE_CLOSURE": "DeficiencyEmptyScopeClosure",
        "DEFICIENCY_REPORTED_IN_ERROR_BY_CORRECTION": "DeficiencyReportedInErrorByCorrection",
        "DEFICIENCY_CHECK_SUSPENSION": "DeficiencyCheckSuspension",
        "DEFICIENCY_CHECK_SUSPENSION_END": "DeficiencyCheckSuspensionEnd",
        "DEFICIENCY_ADDED_VERIFICATION": "DeficiencyAddedVerification",
    }
)

# The audit classification of vehicle checks' tables (tools/audit_enforcement.py; the A and M rows
# of docs/data-model-contracts.md). The database guards themselves stay migration-owned.
APPEND_ONLY_TABLES = frozenset(
    """
check_record check_event check_obligation_link session_participant session_event session_resume_limit
deficiency_affected_item deficiency_place deficiency_requirement_map deficiency_event deficiency_evidence
deficiency_link deficiency_age_rule deficiency_acknowledgement_rule deficiency_photo deficiency_photo_event
deficiency_category deficiency_severity deficiency_scope_expansion deficiency_closure deficiency_correction
deficiency_death deficiency_extension deficiency_priority deficiency_status deficiency_verification
deficiency_work_start deficiency_work_end deficiency_worker deficiency_dependency deficiency_dependency_exit
deficiency_dependency_revision deficiency_progress_note deficiency_severity_change deficiency_link_removal
deficiency_photo_removal deficiency_photo_purge deficiency_photo_purge_outbox deficiency_photo_purge_delivery
deficiency_photo_purge_archive_deletion deficiency_administrator_closure deficiency_administrator_reopening
deficiency_administrator_reopening_entry deficiency_empty_scope_closure deficiency_reported_in_error_by_correction
deficiency_check_suspension deficiency_check_suspension_end deficiency_added_verification
""".split()
)

MUTABLE_TABLES = frozenset(
    """
vehicle_status_event vehicle_activity_event vehicle_assignment_event vehicle_assignment_limit
expiry_warning_setting status_request
""".split()
)

VERSIONED_TABLES = frozenset(
    """
compartment vehicle_system schedule_rule conditional_rule na_rule shared_satisfaction_rule
stocking_deviation deficiency_category deficiency_severity
""".split()
)

# Tests ----------------------------------------------------------------------------------------

# Vehicle checks tables the suite empties before flush so append-only database guards stay intact.
TEST_TRUNCATE_TABLES = (
    "verification_scope_row",
    "vehicle_system",
    "vehicle_status_event",
    "vehicle_position_key",
    "vehicle_override_version",
    "vehicle_override_item",
    "vehicle_kit_requirement",
    "vehicle_kit_list_version",
    "vehicle_kit_list_publication",
    "vehicle_item_requirement_version",
    "vehicle_item_requirement",
    "vehicle_assignment_limit",
    "vehicle_assignment_event",
    "vehicle_activity_event",
    "vehicle",
    "user_preference",
    "stored_file_event",
    "stored_file",
    "stocking_deviation",
    "status_request",
    "shared_satisfaction_rule_member",
    "shared_satisfaction_rule",
    "session_roster_correction",
    "session_resume_limit",
    "session_projection",
    "session_participant",
    "session_event",
    "seal_substitution_obligation",
    "seal_substitution",
    "seal_inspection_obligation",
    "seal_inspection_kit_verification",
    "seal_inspection_kit_presence",
    "seal_inspection_kit_instance",
    "seal_inspection_kit_count",
    "seal_inspection_item",
    "seal_inspection",
    "seal_event",
    "schedule_rule",
    "roster_snapshot",
    "roster_member",
    "requirement_version",
    "requirement_binding",
    "reading_event",
    "position_key",
    "photo_purge_outbox",
    "photo_purge_delivery",
    "odometer_threshold",
    "odometer_obligation_link",
    "odometer_obligation",
    "odometer_entry",
    "obligation_selection",
    "obligation_projection",
    "obligation_determination",
    "obligation",
    "legacy_version_map",
    "legacy_position_map",
    "legacy_item_def_map",
    "legacy_checklist_map",
    "kit_seal_designation",
    "kit_movement",
    "kit_instance_definition",
    "kit_instance",
    "kit_definition_version",
    "kit_definition_publication",
    "kit_definition_item",
    "kit_definition",
    "kit_audit_selection",
    "kit_audit_program",
    "kit_audit_exemption",
    "kit_assignment_event",
    "item_requirement_map",
    "item_requirement_cutover",
    "item_lock",
    "item_alias",
    "item",
    "inspection_session",
    "engine_hours_entry",
    "determination_check",
    "deficiency_severity",
    "deficiency_scope_expansion",
    "deficiency_requirement_map",
    "deficiency_projection",
    "deficiency_place",
    "deficiency_photo_event",
    "deficiency_photo",
    "deficiency_lock",
    "deficiency_link",
    "deficiency_evidence",
    "deficiency_event",
    "deficiency_category",
    "deficiency_age_rule",
    "deficiency_affected_item",
    "deficiency_acknowledgement_rule",
    "deficiency",
    "conditional_rule",
    "compartment",
    "checklist_version",
    "checklist_template",
    "checklist_publication",
    "checklist_kit_placement",
    "checklist_item_def",
    "checklist_cutover",
    "check_suspension",
    "check_record",
    "check_obligation_link",
    "check_event",
)

# Actions --------------------------------------------------------------------------------------

# §3.3a: each permission action (cya.authorization.policy.POLICY). Vehicle checks actions.
ACTIONS = frozenset(
    {
        "record_check",
        "open_join_inspection_session",
        "rejoin_inspection_session",
        "end_inspection_session",
        "set_inspection_resume_limit",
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
        "generate_obligations": "vehicle_checks",
        "close_inactive_sessions": "vehicle_checks",
        "notify_check_due": "vehicle_checks",
        "notify_expiration_warnings": "vehicle_checks",
        "notify_overdue": "vehicle_checks",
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

# SPEC §10.16 INT-1, INT-2 (issue #610): only while the agency has both modules.
COMBINED = MappingProxyType(
    {
        "vehicle_checks+inventory": {
            "routes": frozenset({"inspection-item-catalog-map"}),
            "actions": frozenset({"map_inspection_item_catalog_items"}),
        }
    }
)

# URL configurations ---------------------------------------------------------------------------

# Vehicle checks routes keep their existing root URL paths.
URLCONFS = (("", "cya.vehicle_checks.urls"),)

# Organization seeders -------------------------------------------------------------------------

# Organization-level data that the module seeds for new organizations.
ORGANIZATION_SEEDERS = MappingProxyType({})

# Route fixtures -------------------------------------------------------------------------------

# This module has no route fixtures yet.
ROUTE_FIXTURES = ()

# Schema links ---------------------------------------------------------------------------------

# Schema links for the module.
SCHEMA_LINKS = MappingProxyType({})

# Role guards ----------------------------------------------------------------------------------

# Role guards for the module.
ROLE_GUARDS = MappingProxyType({})

# Role bootstrap -------------------------------------------------------------------------------

# Role bootstrap hooks for the module.
ROLE_BOOTSTRAP = MappingProxyType({})

# Navigation access ----------------------------------------------------------------------------

# Navigation access for the module.
NAVIGATION_ACCESS = MappingProxyType({})
