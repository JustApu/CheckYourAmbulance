MANIFEST = {
    "key": "vehicle_checks",
    "paths": (
        "cya/vehicle_checks/",
        "cya/attention/",
        "cya/checklists/",
        "cya/checks/",
        "cya/conditions/",
        "cya/deficiencies/",
        "cya/inspections/",
        "cya/kits/",
        "cya/obligations/",
        "cya/odometer/",
        "cya/operations/",
        "cya/paper/",
        "cya/schedules/",
        "cya/seals/",
        "cya/testing/inspections.py",
        "cya/testing/obligations.py",
        "cya/testing/resolution.py",
        "cya/testing/bindings.py",
    ),
    # The INSTALLED_APPS entries that are this module (cya.testing.scoped_settings).
    "install": (
        "cya.checklists",
        "cya.schedules",
        "cya.conditions",
        "cya.operations",
        "cya.obligations",
        "cya.checks",
        "cya.deficiencies",
        "cya.attention",
        "cya.odometer",
        "cya.kits",
        "cya.seals",
        "cya.paper",
        "cya.inspections",
    ),
    "tests": (
        "cya.attention",
        "cya.checklists",
        "cya.checks",
        "cya.conditions",
        "cya.deficiencies",
        "cya.inspections",
        "cya.kits",
        "cya.obligations",
        "cya.odometer",
        "cya.operations",
        "cya.paper",
        "cya.schedules",
        "cya.seals",
        "cya.vehicle_checks.tests",
    ),
    "core_tests": (),
    "shards": 4,
    "documents": ("docs/data-model-contracts.md",),
    "ui": {
        # Focused offline suites for each app's server-rendered pages (by app directory).
        "focused": {
            "attention": ("cya.attention", "cya.tests.test_background_refresh"),
            "inspections": (
                "cya.inspections",
                "cya.attention",
                "cya.maintenance.tests.test_asset_problem_pages",
                "cya.operations",
                "cya.seals",
                "cya.shell",  # Home includes inspection.css (issue #194)
                "cya.tests.test_background_refresh",
                "cya.tests.test_home",
            ),
            "operations": (
                "cya.operations",
                "cya.kits",  # its item form includes operations/_measurement_fields.html
                "cya.tests.test_background_refresh",
            ),
            "seals": (
                "cya.seals",
                "cya.inspections",
                "cya.attention",
                "cya.tests.test_background_refresh",
            ),
        },
        # Client script -> the offline Node harness that reads its source.
        "harnesses": {
            "cya/attention/templates/attention/readiness.js": (
                "cya/attention/tests/readiness_script_harness.js"
            ),
            "cya/deficiencies/templates/deficiencies/configuration.js": (
                "cya/deficiencies/tests/configuration_harness.js"
            ),
            "cya/inspections/templates/inspections/checklist.js": (
                "cya/inspections/tests/workflow_script_harness.js"
            ),
            "cya/inspections/templates/inspections/workflows.js": (
                "cya/inspections/tests/workflow_script_harness.js"
            ),
            "cya/inspections/templates/inspections/vehicle.js": (
                "cya/inspections/tests/vehicle_script_harness.js"
            ),
            "cya/inspections/templates/inspections/observation.js": (
                "cya/inspections/tests/workflow_script_harness.js"
            ),
            "cya/inspections/templates/inspections/photos.js": (
                "cya/inspections/tests/photos_script_harness.js"
            ),
            "cya/inspections/templates/inspections/paper_entry.js": (
                "cya/inspections/tests/paper_entry_script_harness.js"
            ),
            "cya/kits/templates/kits/positions.js": "cya/kits/tests/positions_script_harness.js",
            "cya/operations/templates/operations/status.js": (
                "cya/operations/tests/status_script_harness.js"
            ),
            "cya/seals/templates/seals/vehicle.js": "cya/seals/tests/vehicle_script_harness.js",
        },
        "browser_scripts": (),
        # Stylesheets that the browser smoke fixture loads directly.
        "browser_css": (
            "cya/attention/templates/attention/readiness.css",
            "cya/inspections/templates/inspections/inspection.css",
            "cya/inspections/templates/inspections/vehicle_print.css",
        ),
    },
    "migration_test_inputs": (),
    # Runtime imports use Inventory's facade. A change to Inventory runs only the Ambulance checks
    # test modules that import Inventory code (the scanner finds exactly these), not whole apps.
    "uses": {"inventory": ()},
    # Every core test module that imports Ambulance checks code (tools/tests/test_module_ownership.py).
    "integration_tests": (
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.live_updates.test_groups",
        "cya.live_updates.tests",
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
        "cya.maintenance.tests.test_asset_check_reads",
        "cya.maintenance.tests.test_check_alerts",
        "cya.maintenance.tests.test_asset_states",
        "cya.maintenance.tests.test_many_asset_states",
        "cya.maintenance.tests.test_problems",
        "cya.maintenance.tests.test_readings",
        "cya.maintenance.tests.test_rule_pages",
        "cya.maintenance.tests.test_rules",
        "cya.maintenance.tests.test_work",
        "cya.maintenance.tests.test_work_pages",
        "cya.maintenance.tests.test_work_races",
        "cya.notifications.tests",
        "cya.routing.test_module_console",
        "cya.routing.test_troubleshoot_scope",
        "cya.routing.test_troubleshoot_sections",
        "cya.routing.test_zone_changes",
        "cya.routing.tests",
        "cya.tests.test_asgi_server",
        "cya.tests.test_background_refresh",
        "cya.tests.test_core_helper_moves",
        "cya.tests.test_cross_organization_isolation",
        "cya.tests.test_cross_organization_jobs",
        "cya.tests.test_cross_organization_paper",
        "cya.tests.test_home",
        "cya.tests.test_https_settings",
        "cya.tests.test_load_prepare",
        "cya.tests.test_ordered_ids",
        "cya.tests.test_rehearsal_history",
        "cya.tests.test_slot_name_migration",
        "cya.tests.test_scenarios",
        "cya.tests.test_shell",
        "cya.tests.test_signin_rate_limit",
        "cya.view_as.test_live",
        "cya.view_as.test_routes",
        "cya.view_as.tests",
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
