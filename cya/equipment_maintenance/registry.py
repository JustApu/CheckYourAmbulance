"""What the Equipment maintenance module registers with core (SPEC 19.0.0 §11, issue #806).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

# A file's content is never served while viewing as someone else (PHO-6).
FILE = frozenset({"equipment-maintenance-file", "equipment-maintenance-contract-file"})
# Forms with no page of their own.
POSTED = frozenset(
    {
        "equipment-maintenance-draft-files",
        "equipment-maintenance-contract-change",
        "equipment-maintenance-contract-file-add",
        "equipment-maintenance-contract-file-change",
        "equipment-maintenance-file-change",
        "equipment-maintenance-work-files",
    }
)
PAGES = frozenset(
    {
        "equipment-asset",
        "equipment-asset-new",
        "equipment-assets",
        "equipment-maintenance",
        "equipment-maintenance-apply",
        "equipment-maintenance-asset",
        "equipment-maintenance-contract-history",
        "equipment-maintenance-contract-new",
        "equipment-maintenance-contract",
        "equipment-maintenance-contracts",
        "equipment-maintenance-draft",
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
ROUTES = PAGES | FILE | POSTED
URL_NAMES = ROUTES
# Every page is read with GET; a change is refused in both read-only modes by its method. The
# export runs an audited command although it answers with a file, so neither mode has it.
_READ_ONLY_PAGES = PAGES - {"equipment-maintenance-report-export"}
VIEW_AS_READABLE = _READ_ONLY_PAGES
READABLE_WHILE_OFFBOARDING = _READ_ONLY_PAGES | FILE
NOTIFICATION_EVENTS = frozenset(
    {"maintenance.equipment_rule_due", "maintenance.equipment_contract_expiry"}
)
NOTIFICATION_VISIBILITY = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible"
}
NOTIFICATION_VISIBILITY_BATCH = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible_many"
}
HOME_PANELS = {"equipment_maintenance_attention": "cya.equipment_maintenance.facade.home_attention"}
ACTIONS = frozenset({"configure_equipment_maintenance_expiry_warnings"})
APPS = frozenset({"cya.equipment_maintenance"})
URLCONFS = (("", "cya.equipment_maintenance.urls"),)
