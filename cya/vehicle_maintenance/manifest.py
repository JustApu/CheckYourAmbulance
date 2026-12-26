MANIFEST = {
    "key": "vehicle_maintenance",
    "paths": ("cya/vehicle_maintenance/",),
    # The INSTALLED_APPS entries that are this module (cya.testing.scoped_settings).
    "install": ("cya.vehicle_maintenance.apps.VehicleMaintenanceConfig",),
    "tests": ("cya.vehicle_maintenance",),
    # Grants, rules and work of both modules are core's (cya/maintenance/).
    "core_tests": ("cya.maintenance",),
    "shards": 1,
    "documents": (),
    "ui": {
        "focused": {},
        "harnesses": {},
        "browser_scripts": (),
        "browser_css": (),
    },
    "migration_test_inputs": (),
    "uses": {},
    "integration_tests": (),
    "host_checks": {"serial": ("cya.vehicle_maintenance",)},
    "notes": (
        (
            "The shared vehicle, reading, supplier and asset records stay in their tables "
            "(issue #805), so this module's alone run keeps every app installed and "
            "subscribes its test agency to this module only."
        ),
    ),
}
