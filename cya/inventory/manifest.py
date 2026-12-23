MANIFEST = {
    "key": "inventory",
    "paths": (
        "cya/inventory/",
        "cya/inventory/testing.py",
        "cya/testing/assignments.py",
        "cya/testing/counts.py",
        "cya/testing/dispositions.py",
        "cya/testing/documents.py",
        "cya/testing/holds.py",
        "cya/testing/pages.py",
        "cya/testing/property.py",
        "cya/testing/property_audits.py",
        "cya/testing/returns.py",
        "cya/testing/thresholds.py",
        "cya/testing/transfers.py",
    ),
    "tests": ("cya.inventory",),
    "core_tests": (),
    "shards": 1,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        "focused": {},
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
    # Ambulance checks is a provider by schema links only; the contract tests every lane runs cover
    # them, so a change there adds no Inventory test (issue #725).
    "uses": {"vehicle_checks": ()},
    # Core tests that import Inventory code through its registry; they run in this lane.
    "integration_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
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
