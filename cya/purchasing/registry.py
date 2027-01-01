"""What the Purchasing module registers with core (SPEC 20.0.0 §11a, issue #622).

Plain data only, as in cya/inventory/registry.py: importing this module loads no model and needs
no settings. Core collects the names listed in cya.routing.registries; a name that is absent here
registers nothing.
"""

ROUTES = frozenset(
    {
        "purchasing",
        "purchasing-list",
        "purchasing-value",
        "purchasing-value-new",
    }
)
URL_NAMES = ROUTES
# Every page is read with GET; a change is refused in both read-only modes by its method.
VIEW_AS_READABLE = ROUTES
READABLE_WHILE_OFFBOARDING = ROUTES
APPS = frozenset({"cya.purchasing"})
URLCONFS = (("", "cya.purchasing.urls"),)
SCHEMA_LINKS = (
    # cya.module_links holds the keys to vehicles, assets and storage locations.
    {"from": "full", "target": "cya_purchasing", "spec": "SPEC 20.0.0 PAL-1 allocations"},
)
APPEND_ONLY_TABLES = frozenset(
    {
        "purchasing_list_value",
        "purchasing_list_value_version",
        "purchase_allocation",
        "purchase_allocation_part",
    }
)
# Children first: a test clears them with foreign keys off, in this order.
TEST_TRUNCATE_TABLES = (
    "purchase_allocation_part",
    "purchase_allocation",
    "purchasing_list_value_version",
    "purchasing_list_value",
)
# The module's tab, shown to whoever has a permission of it (PAZ-1).
WORKSPACE_TABS = (
    {
        "key": "purchasing",
        "label": "Purchasing",
        "icon": "purchasing",
        "url_name": "purchasing",
        "paths": ("/purchasing/",),
        "offered": "cya.purchasing.facade.offers_workspace",
    },
)
