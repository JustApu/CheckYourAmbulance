"""What the Vehicle maintenance module registers with core (SPEC 19.0.0 §11, issue #806).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

# A file's content is never served while viewing as someone else (PHO-6).
FILE = frozenset({"vehicle-maintenance-file"})
# Forms with no page of their own.
POSTED = frozenset(
    {
        "vehicle-maintenance-draft-files",
        "vehicle-maintenance-file-change",
        "vehicle-maintenance-work-files",
    }
)
PAGES = frozenset(
    {
        "vehicle-maintenance",
        "vehicle-maintenance-apply",
        "vehicle-maintenance-draft",
        "vehicle-maintenance-reading",
        "vehicle-maintenance-readings",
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
NOTIFICATION_EVENTS = frozenset({"maintenance.vehicle_rule_due"})
# Every page is read with GET; a change is refused in both read-only modes by its method.
VIEW_AS_READABLE = PAGES
READABLE_WHILE_OFFBOARDING = PAGES | FILE
APPS = frozenset({"cya.vehicle_maintenance"})
URLCONFS = (("", "cya.vehicle_maintenance.urls"),)
