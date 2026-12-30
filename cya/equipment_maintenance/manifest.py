MANIFEST = {
    "key": "equipment_maintenance",
    "paths": ("cya/equipment_maintenance/",),
    # The INSTALLED_APPS entries that are this module (cya.testing.scoped_settings).
    "install": ("cya.equipment_maintenance.apps.EquipmentMaintenanceConfig",),
    "tests": ("cya.equipment_maintenance",),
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
    # Shared check subjects are exposed through the Vehicle checks facade. This integration test
    # exercises that public face for an equipment-only agency.
    "uses": {
        "vehicle_checks": (
            "cya.equipment_maintenance.tests.test_check_subject_facade",
            "cya.equipment_maintenance.tests.test_check_pages",
        )
    },
    "integration_tests": (
        "cya.maintenance.tests.equipment_scenarios",
        "cya.maintenance.tests.test_asset_check_commands",
        "cya.maintenance.tests.test_asset_check_database",
        "cya.maintenance.tests.test_asset_check_migration",
        "cya.maintenance.tests.test_asset_change_pages",
        "cya.maintenance.tests.test_check_reports",
        "cya.maintenance.tests.test_asset_obligation_commands",
        "cya.maintenance.tests.test_asset_obligation_database",
        "cya.maintenance.tests.test_asset_obligation_migration",
        "cya.maintenance.tests.test_asset_schedule_changes",
        "cya.maintenance.tests.test_asset_status",
        "cya.maintenance.tests.test_asset_attention",
        "cya.maintenance.tests.test_asset_list",
        "cya.maintenance.tests.test_asset_problem_commands",
        "cya.maintenance.tests.test_asset_problem_database",
        "cya.maintenance.tests.test_asset_problem_migration",
        "cya.maintenance.tests.test_asset_problem_pages",
        "cya.maintenance.tests.test_asset_session_database",
        "cya.maintenance.tests.test_check_alert_migration",
        "cya.maintenance.tests.test_check_alerts",
        "cya.maintenance.tests.test_check_schedule_zone_migration",
        "cya.maintenance.tests.test_asset_check_reads",
        "cya.maintenance.tests.test_asset_states",
        "cya.maintenance.tests.test_many_asset_states",
        # Their fixtures include a checklist template, whose pages they open.
        "cya.tests.test_cross_organization_isolation",
        "cya.view_as.test_routes",
    ),
    "host_checks": {"serial": ("cya.equipment_maintenance",)},
    "notes": (
        (
            "The shared vehicle, reading, supplier and asset records stay in their tables "
            "(issue #805), so this module's alone run keeps every app installed and "
            "subscribes its test agency to this module only."
        ),
    ),
}
