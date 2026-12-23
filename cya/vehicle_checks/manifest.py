MANIFEST = {
    "key": "vehicle_checks",
    "paths": (
        "cya/vehicle_checks/",
        "cya/deficiencies/",
        "cya/inspections/",
        "cya/operations/",
    ),
    "tests": ("cya.vehicle_checks",),
    "core_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.routing.test_module_console",
    ),
    "shards": 4,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        "focused": ("cya.vehicle_checks",),
        "harnesses": {},
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (),
    "consumes": (
        {"path": "cya/attention/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/conditions/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/checklists/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/checks/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/inventory/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/kits/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/obligations/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/odometer/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/paper/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/schedules/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/seals/", "tests": ("cya.vehicle_checks",)},
        {"path": "cya/testing/", "tests": ("cya.vehicle_checks",)},
    ),
    "host_checks": {
        "serial": (
            "cya.vehicle_checks",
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
            "Vehicle checks keeps its app and migration graph installed for every agency; "
            "the lane selects tests only."
        ),
    ),
}
