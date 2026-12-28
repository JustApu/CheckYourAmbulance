"""What the Equipment maintenance module registers with core (SPEC 19.0.0 §11, issue #806).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

ROUTES = frozenset(
    {
        "equipment-maintenance",
        "equipment-maintenance-setup",
        "equipment-maintenance-template",
        "equipment-maintenance-template-new",
        "equipment-assets",
        "equipment-asset-new",
        "equipment-asset",
        "equipment-maintenance-vendors",
    }
)
URL_NAMES = ROUTES
# Asset pages are readable in both read-only modes. POST mutations use the normal module grants.
VIEW_AS_READABLE = ROUTES
READABLE_WHILE_OFFBOARDING = ROUTES
NOTIFICATION_EVENTS = frozenset({"maintenance.equipment_rule_due"})
NOTIFICATION_VISIBILITY = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible"
}
NOTIFICATION_VISIBILITY_BATCH = {
    "equipment_maintenance": "cya.equipment_maintenance.facade.still_visible_many"
}
HOME_PANELS = {
    "equipment_maintenance_attention": "cya.equipment_maintenance.facade.home_attention"
}
APPS = frozenset({"cya.equipment_maintenance"})
URLCONFS = (("", "cya.equipment_maintenance.urls"),)
