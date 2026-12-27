MANIFEST = {
    "key": "purchasing",
    "paths": ("cya/purchasing/",),
    # The INSTALLED_APPS entries that are this module (cya.testing.scoped_settings).
    "install": ("cya.purchasing.apps.PurchasingConfig",),
    "tests": ("cya.purchasing",),
    "core_tests": (),
    "shards": 1,
    "documents": (),
    "ui": {
        "focused": {},
        "harnesses": {},
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (
        "cya/purchasing/tests/support.py",
        "cya/purchasing/tests/test_migrations.py",
    ),
    # An allocation or a purchasing location may name a storage location while the agency has
    # Inventory (SPEC 20.0.0 PAL-1, PAL-4). Tests that need its records run in the full install.
    "uses": {
        "inventory": (
            "cya.purchasing.tests.test_migrations",
            "cya.purchasing.tests.test_references",
        ),
    },
    "integration_tests": (
        "cya.tests.test_cross_organization_isolation",
        "cya.view_as.test_routes",
    ),
    "host_checks": {"serial": ("cya.purchasing",)},
    "notes": (
        (
            "The catalog and the supplier directory are shared records in Inventory's tables "
            "(PUR-2), so this module's alone run keeps every app installed and subscribes its "
            "test agency to this module only."
        ),
    ),
}
