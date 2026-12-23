MANIFEST = {
    "key": "inventory",
    "paths": (
        "cya/inventory/",
        "cya/inventory/testing.py",
        "cya/attention/",
        "cya/checklists/",
        "cya/checks/",
        "cya/kits/",
        "cya/obligations/",
        "cya/paper/",
    ),
    "tests": ("cya.inventory",),
    "core_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.routing.test_module_console",
    ),
    "shards": 1,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        "focused": ("cya.inventory",),
        "harnesses": {},
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (
        "cya/inventory/tests/test_import_migration.py",
        "cya/inventory/tests/test_imports.py",
        "cya/inventory/tests/test_lots.py",
        "cya/inventory/tests/test_ledger.py",
        "cya/inventory/tests/test_units.py",
        "cya/inventory/tests/test_allocation.py",
        "cya/inventory/tests/test_property_condition_migration.py",
        "cya/inventory/tests/test_property.py",
        "cya/inventory/tests/test_catalog.py",
        "cya/checklists/tests/support.py",
    ),
    "consumes": (
        {"path": "cya/conditions/", "tests": ("cya.inventory",)},
        {"path": "cya/deficiencies/", "tests": ("cya.inventory",)},
        {"path": "cya/inspections/", "tests": ("cya.inventory",)},
        {"path": "cya/operations/", "tests": ("cya.inventory",)},
        {"path": "cya/odometer/", "tests": ("cya.inventory",)},
        {"path": "cya/schedules/", "tests": ("cya.inventory",)},
        {"path": "cya/seals/", "tests": ("cya.inventory",)},
        {"path": "cya/testing/", "tests": ("cya.inventory",)},
        {"path": "tools/module_ownership.py", "tests": ("cya.inventory",)},
    ),
    "host_checks": {
        "serial": (
            "cya.inventory",
            "cya.tests.test_audit_integrity_db",
            "cya.tests.test_audit_schema",
            "cya.tests.test_cross_organization_isolation",
            "cya.tests.test_shell",
            "cya.routing.tests",
            "cya.routing.test_modules",
            "cya.view_as.test_routes",
        ),
    },
    "notes": (
        (
            "Inventory keeps its app and migration graph installed for every agency; "
            "the lane selects tests only."
        ),
        (
            "Catalog, supplier and asset identity remain Inventory-owned shared records "
            "under INVM-2 and PROP-3."
        ),
    ),
}
