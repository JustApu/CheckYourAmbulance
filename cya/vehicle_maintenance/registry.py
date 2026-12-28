"""What the Vehicle maintenance module registers with core (SPEC 19.0.0 §11, issue #806).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

# A file's content is never served while viewing as someone else (PHO-6).
FILE = frozenset({"vehicle-maintenance-file", "vehicle-maintenance-contract-file"})
# Forms with no page of their own.
POSTED = frozenset(
    {
        "vehicle-maintenance-draft-files",
        "vehicle-maintenance-contract-change",
        "vehicle-maintenance-contract-file-add",
        "vehicle-maintenance-contract-file-change",
        "vehicle-maintenance-file-change",
        "vehicle-maintenance-work-files",
    }
)
PAGES = frozenset(
    {
        "vehicle-maintenance",
        "vehicle-maintenance-apply",
        "vehicle-maintenance-contract-history",
        "vehicle-maintenance-contract-new",
        "vehicle-maintenance-contract",
        "vehicle-maintenance-contracts",
        "vehicle-maintenance-draft",
        "vehicle-maintenance-reading",
        "vehicle-maintenance-readings",
        "vehicle-maintenance-report-export",
        "vehicle-maintenance-reports",
        "vehicle-maintenance-rule",
        "vehicle-maintenance-rule-change",
        "vehicle-maintenance-rule-new",
        "vehicle-maintenance-setup",
        "vehicle-maintenance-template",
        "vehicle-maintenance-template-new",
        "vehicle-maintenance-vendors",
        "vehicle-maintenance-vehicle",
        "vehicle-maintenance-vehicles",
        "vehicle-maintenance-work",
        "vehicle-maintenance-work-correct",
        "vehicle-maintenance-work-list",
        "vehicle-maintenance-work-new",
    }
)
ROUTES = PAGES | FILE | POSTED
URL_NAMES = ROUTES
NOTIFICATION_EVENTS = frozenset(
    {"maintenance.vehicle_rule_due", "maintenance.vehicle_contract_expiry"}
)
NOTIFICATION_VISIBILITY = {"vehicle_maintenance": "cya.vehicle_maintenance.facade.still_visible"}
NOTIFICATION_VISIBILITY_BATCH = {
    "vehicle_maintenance": "cya.vehicle_maintenance.facade.still_visible_many"
}
HOME_PANELS = {"vehicle_maintenance_attention": "cya.vehicle_maintenance.facade.home_attention"}
# Every page is read with GET; a change is refused in both read-only modes by its method.
# Export executes an audited command even though the response is a file, so it is excluded from
# both read-only routes. The report page remains readable in both modes.
_READ_ONLY_PAGES = PAGES - {"vehicle-maintenance-report-export"}
VIEW_AS_READABLE = _READ_ONLY_PAGES
READABLE_WHILE_OFFBOARDING = _READ_ONLY_PAGES | FILE
ACTIONS = frozenset({"configure_vehicle_maintenance_expiry_warnings"})
APPS = frozenset({"cya.vehicle_maintenance"})
URLCONFS = (("", "cya.vehicle_maintenance.urls"),)
