"""Literal ownership and lane metadata for the module-boundary contract."""

CORE_PATHS = ("cya/", "cya/testing/truncation.py")
SHARED_PATHS = (
    "cya/deficiencies/photo_store.py",
    "cya/stored_files/",
    "cya/deficiencies/photo_archive.py",
    "cya/deficiencies/photo_processing.py",
    "cya/deficiencies/photo_lifecycle.py",
    "cya/deficiencies/photo_purge.py",
    "cya/deficiencies/photo_purge_spool.py",
    "cya/deficiencies/photo_scan.py",
    "cya/deficiencies/photo_codec_worker.py",
    "cya/deficiencies/stored_file_owners.py",
    "cya/deficiencies/record_files.py",
    "cya/deficiencies/record_uploads.py",
)
TOOLING_PATHS = ("tools/", "tests/", "manage.py")
NEUTRAL_PATHS = (
    ".github/ISSUE_TEMPLATE/",
    "docs/",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "OPEN_QUESTIONS.md",
    "PROJECT_HANDOFF.md",
    "README.md",
    "REQUIREMENTS.md",
    "SECURITY.md",
    "SPEC.md",
    "LICENSE",
)
FULL_PATHS = (
    ".github/",
    ".gitignore",
    "compose.yaml",
    "deploy/",
    "package-lock.json",
    "package.json",
    "prototype/",
    "pyproject.toml",
    "requirements/",
    "spike/",
    "cya/testing/",
    # The foreign keys and trigger rules between the modules (issue #720): both depend on it.
    "cya/module_links/",
    "cya/inventory/manifest.py",
    "cya/vehicle_checks/manifest.py",
    "cya/vehicle_maintenance/manifest.py",
    "cya/equipment_maintenance/manifest.py",
    "cya/purchasing/manifest.py",
    "tools/ci_lanes.py",
    "tools/module_contract.py",
    "tools/module_ownership.py",
    "tools/tests/",
)

# Core dependencies on paths outside a module manifest's integration_tests. These entries drive
# test-lane expansion when a path used by core changes.
CORE_CONSUMES = (
    {
        "path": "cya/testing/bindings.py",
        "tests": ("cya.tests.test_scenarios",),
    },
    # Home's template includes the crew stylesheet; a template include is not an import.
    {
        "path": "cya/inspections/templates/inspections/inspection.css",
        "tests": ("cya.tests.test_home",),
    },
)

# Full-suite support paths that a module's code or tests use, by module key. A change to one of
# them runs the full suite, so these entries only excuse the dependency in the edge check.
MODULE_FULL_USES = {
    "equipment_maintenance": (
        # A key test reads the links of the full install to the shared asset record.
        "cya/module_links/migrations/0009_equipment_checklists.py",
        "cya/testing/agency_case.py",
        "cya/testing/equipment_checks.py",
        "cya/testing/installed.py",
    ),
    "inventory": (
        "tools/module_ownership.py",
        "cya/testing/agency_case.py",
        "cya/testing/equipment_checks.py",
        "cya/testing/installed.py",
        "cya/testing/notifications.py",
        "cya/testing/vehicles.py",
        "cya/maintenance/access.py",
        "cya/maintenance/assets.py",
        "cya/maintenance/bootstrap.py",
        "cya/maintenance/grants.py",
        # Inventory's historical migration tests traverse the shared vehicle-place link.
        "cya/module_links/migrations/0004_shared_asset_vehicle_places.py",
    ),
    "vehicle_checks": (
        "cya/testing/agency.py",
        "cya/testing/agency_case.py",
        "cya/testing/installed.py",
        "cya/testing/fixtures.py",
        "cya/testing/network.py",
        "cya/testing/notifications.py",
        "cya/testing/role_http.py",
        "cya/testing/scenarios.py",
        "cya/testing/stubs.py",
    ),
    "purchasing": (
        "cya/testing/agency_case.py",
        "cya/testing/installed.py",
        "cya/testing/role_http.py",
        "cya/testing/vehicles.py",
    ),
}

# The shared stored-file code names no module's tables (issue #720): cya_module_links holds the
# links to the owner rows of photos and of other records' files. Its imports use the module facades.
SHARED_CONSUMES = ()

# Operator tools that build synthetic histories through the Ambulance checks commands. Their own
# tests (cya.tests.test_load_prepare, cya.tests.test_rehearsal_history) are in that module's
# manifest.
TOOLING_CONSUMES = (
    "cya/checklists/",
    "cya/checks/",
    "cya/deficiencies/",
    "cya/obligations/",
    "cya/schedules/",
)

# Full-suite scenario dispatchers are shared by multiple modules. These vehicle-checks adapters
# are intentional dependencies of the dispatcher, not core runtime imports.
FULL_CONSUMES = (
    "cya/conditions/evaluator.py",
    "cya/operations/vehicles.py",
    "cya/testing/inspections.py",
    "cya/testing/obligations.py",
    "cya/testing/resolution.py",
    # The full shared-link migration builds its guards from Inventory's frozen migration.
    "cya/inventory/migrations/0015_shared_asset_identity_and_places.py",
    # It puts the rule of an asset's events in place again (issue #841).
    "cya/inventory/migrations/0017_equipment_asset_status.py",
    # It takes the test of a session in progress from the frozen rule for vehicles (issue #837).
    "cya/inspections/migrations/0002_database_rules.py",
)

# Runtime imports excused from the registry-or-facade rule (issue #724). The list ended empty and
# must stay empty: a new import has to use the registry or the facade. Never add an entry;
# tools/tests/test_module_ownership.py asserts the tuple is empty.
TRANSITIONAL_EXCEPTIONS = ()

CONTRACT_TESTS = (
    "cya.tests.test_audit_integrity_db",
    "cya.tests.test_audit_schema",
    "cya.tests.test_cross_organization_isolation",
    # The undo of problems, and of sessions and checks, about assets (issues #836 and #837).
    "cya.maintenance.tests.test_asset_check_migration",
    "cya.maintenance.tests.test_asset_obligation_migration",
    "cya.maintenance.tests.test_asset_problem_migration",
    "cya.maintenance.tests.test_check_alert_migration",
    "cya.maintenance.tests.test_check_schedule_zone_migration",
    # The undo of the schedule slot names (issue #878).
    "cya.tests.test_slot_name_migration",
    # The schema the reset migrations build and the record move onto them (issue #720).
    "cya.tests.test_later_reset",
    "cya.tests.test_module_installation_contract",
    # Each module installs without the other (issue #720).
    "cya.tests.test_scoped_install",
    "cya.tests.test_shell",
    "cya.routing.tests",
    "cya.routing.test_modules",
    "cya.view_as.test_routes",
    "tests.test_contract_manifest",
    "tests.test_audit_enforcement",
    "tests.test_audit_grants",
)

MODULE_APP_ROOTS = {
    "inventory": ("cya_inventory",),
    "vehicle_maintenance": ("cya_vehicle_maintenance",),
    "equipment_maintenance": ("cya_equipment_maintenance",),
    "purchasing": ("cya_purchasing",),
    "vehicle_checks": (
        "cya_attention",
        "cya_checklists",
        "cya_checks",
        "cya_conditions",
        "cya_deficiencies",
        "cya_inspections",
        "cya_kits",
        "cya_obligations",
        "cya_odometer",
        "cya_operations",
        "cya_paper",
        "cya_schedules",
        "cya_seals",
    ),
}

# Cross-module app labels in the transitive migration closure of each module's app roots.
# These are separate from MODULE_APP_ROOTS: the contract test derives the closure from Django's
# migration graph, so a new cross-module dependency must update this reviewed contract. Both are
# empty since issue #720: each module installs with core and cya_stored_files alone, and
# cya_module_links, which needs both modules, holds the links between them.
MODULE_INSTALL_APPS = {
    "inventory": (),
    "vehicle_checks": (),
    "vehicle_maintenance": (),
    "equipment_maintenance": (),
    "purchasing": (),
}

CORE_LANE = (
    "cya.accounts",
    "cya.authorization",
    "cya.core",
    "cya.live_updates",
    "cya.maintenance",
    "cya.notifications",
    "cya.routing",
    "cya.shell",
    "cya.tests",
    "cya.view_as",
    "tests",
)
