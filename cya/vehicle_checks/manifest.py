MANIFEST = {
    "key": "vehicle_checks",
    "paths": (
        "cya/vehicle_checks/",
        "cya/testing/inspections.py",
        "cya/testing/obligations.py",
        "cya/testing/resolution.py",
        "cya/testing/bindings.py",
    ),
    "tests": ("cya.vehicle_checks.tests",),
    "core_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.routing.test_module_console",
        "cya.tests.test_scenarios",
    ),
    "shards": 4,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        "focused": ("cya.vehicle_checks.tests",),
        "harnesses": {},
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (),
    "consumes": (
        {"path": "cya/attention/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/checklists/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/checks/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/conditions/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/deficiencies/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/inspections/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/kits/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/obligations/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/odometer/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/operations/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/paper/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/schedules/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/seals/", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/testing/network.py", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/testing/notifications.py", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/testing/role_http.py", "tests": ("cya.vehicle_checks.tests",)},
        {"path": "cya/testing/stubs.py", "tests": ("cya.vehicle_checks.tests",)},
    ),
    "host_checks": {
        "serial": (
            "cya.vehicle_checks.tests",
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
