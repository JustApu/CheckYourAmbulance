"""What the Equipment maintenance module registers with core (SPEC 19.0.0 §11, issue #806).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

# A file's content is never served while viewing as someone else (PHO-6).
FILE = frozenset(
    {
        "equipment-maintenance-contract-file",
        "equipment-maintenance-file",
        "equipment-maintenance-problem-photo-image",
    }
)
# Forms with no page of their own.
POSTED = frozenset(
    {
        "equipment-check-schedule-end",
        "equipment-check-schedule-set",
        "equipment-checklist-draft-discard",
        "equipment-checklist-draft-publish",
        "equipment-checklist-draft-save",
        "equipment-checklist-end",
        "equipment-maintenance-draft-files",
        "equipment-maintenance-contract-change",
        "equipment-maintenance-contract-file-add",
        "equipment-maintenance-contract-file-change",
        "equipment-maintenance-file-change",
        "equipment-maintenance-problem-photo-purges",
        "equipment-maintenance-problem-photo-removals",
        "equipment-maintenance-work-files",
    }
)
PAGES = frozenset(
    {
        "equipment-asset",
        "equipment-asset-check",
        "equipment-asset-new",
        "equipment-assets",
        "equipment-check-schedule",
        "equipment-checklist",
        "equipment-checklist-copy",
        "equipment-maintenance",
        "equipment-maintenance-apply",
        "equipment-maintenance-asset",
        "equipment-maintenance-check-report-export",
        "equipment-maintenance-check-reports",
        "equipment-maintenance-checklist-template",
        "equipment-maintenance-checklist-template-apply",
        "equipment-maintenance-checklist-template-new",
        "equipment-maintenance-checklist-templates",
        "equipment-maintenance-contract-history",
        "equipment-maintenance-contract-new",
        "equipment-maintenance-contract",
        "equipment-maintenance-contracts",
        "equipment-maintenance-draft",
        "equipment-maintenance-problem",
        "equipment-maintenance-problem-new",
        "equipment-maintenance-problem-photos",
        "equipment-maintenance-problems",
        "equipment-maintenance-report-export",
        "equipment-maintenance-reports",
        "equipment-maintenance-rule",
        "equipment-maintenance-rule-change",
        "equipment-maintenance-rule-new",
        "equipment-maintenance-setup",
        "equipment-maintenance-template",
        "equipment-maintenance-template-new",
        "equipment-maintenance-vendors",
        "equipment-maintenance-work",
        "equipment-maintenance-work-correct",
        "equipment-maintenance-work-list",
        "equipment-maintenance-work-new",
    }
)
WEBSOCKET_ROUTES = frozenset({"asset-live-updates"})
ROUTES = PAGES | FILE | POSTED | WEBSOCKET_ROUTES
URL_NAMES = ROUTES - WEBSOCKET_ROUTES
# Every page is read with GET; a change is refused in both read-only modes by its method. The
# export runs an audited command although it answers with a file, so neither mode has it.
_READ_ONLY_PAGES = PAGES - {
    "equipment-maintenance-check-report-export",
    "equipment-maintenance-report-export",
}
VIEW_AS_READABLE = _READ_ONLY_PAGES | WEBSOCKET_ROUTES
READABLE_WHILE_OFFBOARDING = _READ_ONLY_PAGES | FILE
NOTIFICATION_EVENTS = frozenset(
    {
        "maintenance.equipment_rule_due",
        "maintenance.equipment_contract_expiry",
        "maintenance.equipment_check_alert",  # overdue checks and expiring dates (issue #843)
        # The problem events of NOT-3 for a problem about an asset (NOT-9, issue #836).
        "equipment_problem.reported",
        "equipment_problem.assigned",
        "equipment_problem.extension_requested",
        "equipment_problem.extension_decided",
        "equipment_problem.deadline_overdue",
        "equipment_problem.administrator_closed",
        "equipment_problem.reopened_by_administrator",
        "equipment_asset.status_changed",  # out of service or back (issue #841)
    }
)
NOTIFICATION_VISIBILITY = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible"
}
NOTIFICATION_VISIBILITY_BATCH = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible_many"
}
LIVE_UPDATE_AUTHORIZERS = {"asset": "cya.equipment_maintenance.facade.asset_live_authorizer"}
SCHEMA_LINKS = (
    {
        "from": "full",
        "target": "cya_equipment_maintenance",
        "spec": "SPEC §11.12 asset-owned checklists",
    },
)
# Checklist identities and immutable history are retained. Drafts and the open pointer are the
# only mutable records in this slice.
APPEND_ONLY_TABLES = frozenset(
    {
        "equipment_check_alert",
        "equipment_check_alert_event",
        "equipment_checklist",
        "equipment_checklist_end",
        "equipment_checklist_item",
        "equipment_checklist_version_publication",
    }
)
MUTABLE_TABLES = frozenset({"equipment_checklist_draft", "equipment_checklist_open"})
VERSIONED_TABLES = frozenset(
    {
        "equipment_check_schedule",
        "equipment_check_template",
        "equipment_checklist_version",
        "equipment_checklist_version_item",
    }
)
# Test transactions commit these records before the agency fixture is flushed. Empty child rows
# first so retained-history triggers and their tenant-pinned keys do not block cleanup.
TEST_TRUNCATE_TABLES = (
    "equipment_check_alert",
    "equipment_check_alert_event",
    "equipment_check_schedule",
    "equipment_check_template",
    "equipment_checklist_version_item",
    "equipment_checklist_version_publication",
    "equipment_checklist_version",
    "equipment_checklist_draft",
    "equipment_checklist_end",
    "equipment_checklist_open",
    "equipment_checklist_item",
    "equipment_checklist",
)
# What the shared session, check and problem commands ask about an asset
# (cya.deficiencies.subjects, issues #836 and #837).
ASSET_PROBLEMS = {
    "access": "cya.equipment_maintenance.problem_subject.access",
    "lock": "cya.equipment_maintenance.problem_subject.lock",
    "items": "cya.equipment_maintenance.problem_subject.items",
    "checklist": "cya.equipment_maintenance.problem_subject.checklist",
    "pinned_item": "cya.equipment_maintenance.problem_subject.pinned_item",
    "pinned_items": "cya.equipment_maintenance.problem_subject.pinned_items",
    "place": "cya.maintenance.assets.recorded_place",
    "people": "cya.equipment_maintenance.problem_subject.people",
    "status_changed": "cya.equipment_maintenance.problem_subject.status_changed",
    # What its schedule owes (issue #838).
    "owed": "cya.equipment_maintenance.owed.owed",
    "scheduled": "cya.equipment_maintenance.owed.scheduled_assets",
    "limits": "cya.equipment_maintenance.owed.limits",
    "link": "cya.equipment_maintenance.problem_subject.link",
    # For the daily job of maintenance alerts (MAL-3).
    "daily_alerts": "cya.equipment_maintenance.check_alerts.notify_check_alerts",
    # For the page of a vehicle (EQC-10).
    "on_vehicle": "cya.equipment_maintenance.asset_attention.on_vehicle",
    # For the pages of maintenance work, which are core's (MWK-7).
    "shown": "cya.equipment_maintenance.problem_subject.shown",
}
# A change of the agency's time zone gives each check schedule a new revision (SPEC TIME-5).
ZONE_SCHEDULES = {"equipment_check_schedules": "cya.equipment_maintenance.facade.zone_schedules"}
HOME_PANELS = {
    "equipment_maintenance_attention": "cya.equipment_maintenance.facade.home_attention",
    "equipment_maintenance_checks": "cya.equipment_maintenance.facade.home_checks",
}
ACTIONS = frozenset({"configure_equipment_maintenance_expiry_warnings"})
APPS = frozenset({"cya.equipment_maintenance"})
URLCONFS = (("", "cya.equipment_maintenance.urls"),)
