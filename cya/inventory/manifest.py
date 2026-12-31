MANIFEST = {
    "key": "inventory",
    "paths": (
        "cya/inventory/",
        "cya/testing/assignments.py",
        "cya/testing/counts.py",
        "cya/testing/dispositions.py",
        "cya/testing/documents.py",
        "cya/testing/holds.py",
        "cya/testing/issuance.py",
        "cya/testing/pages.py",
        "cya/testing/property.py",
        "cya/testing/property_audits.py",
        "cya/testing/property_recovery.py",
        "cya/testing/returns.py",
        "cya/testing/thresholds.py",
        "cya/testing/transfers.py",
    ),
    # The INSTALLED_APPS entries that are this module (cya.testing.scoped_settings).
    "install": ("cya.inventory.apps.InventoryConfig",),
    "tests": ("cya.inventory",),
    "core_tests": (),
    "shards": 1,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        "focused": {},
        "harnesses": {
            "cya/inventory/templates/inventory/dashboard.js": (
                "cya/inventory/tests/dashboard_reorder_harness.js"
            ),
            "cya/inventory/templates/inventory/stock_return.js": (
                "cya/inventory/tests/stock_return_harness.js"
            ),
        },
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (
        "cya/inventory/tests/test_asset_subject_migration.py",
        "cya/inventory/tests/test_contract_migration.py",
        "cya/inventory/tests/test_equipment_alert_migration.py",
        "cya/inventory/tests/test_equipment_check_group_migration.py",
        "cya/inventory/tests/test_property.py",
    ),
    # Tests build Ambulance checks records; runtime code uses its facade. Only cya.module_links
    # links the tables, and a change to it runs the full suite (issue #720).
    "uses": {"vehicle_checks": ()},
    # Core tests that import Inventory code through its registry; they run in this lane.
    "integration_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.maintenance.tests.equipment_scenarios",
        "cya.routing.test_module_console",
        "cya.tests.test_shell",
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
