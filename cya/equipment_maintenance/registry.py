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
    }
)
URL_NAMES = ROUTES
# Every page is read with GET; a change is refused in both read-only modes by its method.
VIEW_AS_READABLE = ROUTES
READABLE_WHILE_OFFBOARDING = ROUTES
APPS = frozenset({"cya.equipment_maintenance"})
URLCONFS = (("", "cya.equipment_maintenance.urls"),)
