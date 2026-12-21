"""Literal ownership and lane metadata for the module-boundary contract."""

CORE_PATHS = ("cya/", "cya/testing/truncation.py")
SHARED_PATHS = (
    "cya/deficiencies/photo_store.py",
    "cya/deficiencies/photo_archive.py",
    "cya/deficiencies/photo_processing.py",
    "cya/deficiencies/photo_lifecycle.py",
    "cya/deficiencies/photo_purge.py",
    "cya/deficiencies/photo_purge_spool.py",
    "cya/deficiencies/photo_scan.py",
    "cya/deficiencies/photo_codec_worker.py",
    "cya/deficiencies/stored_file_owners.py",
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
    "cya/inventory/manifest.py",
    "cya/vehicle_checks/manifest.py",
    "tools/ci_lanes.py",
    "tools/module_contract.py",
    "tools/module_ownership.py",
    "tools/tests/",
)

# Core-to-Inventory dependencies are routed through the registry. These entries drive test-lane
# expansion when a module path used by core changes.
CORE_CONSUMES = (
    {
        "path": "cya/inventory/",
        "tests": (
            "cya.authorization.test_custom_role_module",
            "cya.authorization.test_custom_roles",
            "cya.routing.test_module_console",
            "cya.tests.test_shell",
        ),
    },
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

# Schema links from the shared stored-file code: its models name the photo and incident-file owner
# rows as model strings. Imports are not excused; they use the module facades.
SHARED_CONSUMES = ("cya/deficiencies/", "cya/inventory/")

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
    "cya/testing/inspections.py",
    "cya/testing/obligations.py",
    "cya/testing/resolution.py",
)

# Runtime imports that still bypass a module's registry or facade (issue #724). Each group is
# removed by one child issue, and the last leaves the tuple empty. Only remove entries: a new
# import must use the registry or the facade, and an entry that no longer excuses anything fails
# tools/tests/test_module_ownership.py.
TRANSITIONAL_EXCEPTIONS = (
    # Issue #738: Imports of helpers that already live in core, and the after-command hook
    {"source": "cya/accounts/admin_views.py", "target": "cya/kits/"},
    {"source": "cya/notifications/api.py", "target": "cya/operations/commands.py"},
    {"source": "cya/notifications/expiry_views.py", "target": "cya/kits/"},
    {"source": "cya/notifications/models.py", "target": "cya/checklists/models.py"},
    {"source": "cya/notifications/relay_views.py", "target": "cya/kits/"},
    {"source": "cya/core/audit_commands.py", "target": "cya/obligations/refresh.py"},
    # Issue #739: Home page and shell (HOME_PANELS)
    {"source": "cya/shell/home.py", "target": "cya/attention/"},
    {"source": "cya/shell/home.py", "target": "cya/checklists/"},
    {"source": "cya/shell/home.py", "target": "cya/checks/"},
    {"source": "cya/shell/home.py", "target": "cya/deficiencies/"},
    {"source": "cya/shell/home.py", "target": "cya/inspections/"},
    {"source": "cya/shell/home.py", "target": "cya/kits/"},
    {"source": "cya/shell/home.py", "target": "cya/operations/"},
    {"source": "cya/shell/home.py", "target": "cya/seals/"},
    {"source": "cya/shell/views.py", "target": "cya/operations/crew_views.py"},
    # Issue #740: Troubleshooting (TROUBLESHOOT_SECTIONS)
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/checklists/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/checks/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/deficiencies/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/inspections/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/odometer/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/operations/"},
    {"source": "cya/routing/troubleshoot_read.py", "target": "cya/schedules/"},
    # Issue #741: Live updates and crew recipients (LIVE_UPDATE_AUTHORIZERS, NOTIFICATION_RECIPIENTS)
    {"source": "cya/live_updates/auth.py", "target": "cya/checklists/models.py"},
    {"source": "cya/live_updates/auth.py", "target": "cya/inspections/models.py"},
    {"source": "cya/notifications/recipients.py", "target": "cya/operations/assignments.py"},
    # Issue #742: Zone change (ZONE_CHANGE)
    {"source": "cya/routing/schema.py", "target": "cya/schedules/zone_change.py"},
    {"source": "cya/routing/zone_changes.py", "target": "cya/schedules/zone_change.py"},
    # Issue #743: Inventory and Ambulance checks, facade only
    {"source": "cya/inventory/assignment.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/item_catalog_map.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/item_catalog_map_views.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/property_audit_views.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/property_audits.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/property_views.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/restocking.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/inventory/withdrawal_views.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/withdrawals.py", "target": "cya/checklists/models.py"},
    {"source": "cya/inventory/withdrawals.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/inspections/workflow_views.py", "target": "cya/inventory/"},
    {"source": "cya/kits/item_alias_views.py", "target": "cya/inventory/"},
    # Issue #737: Stored-file models and the shared stored-file code
    {"source": "cya/inventory/incident_file_lifecycle.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/inventory/incident_file_purge.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/inventory/incident_file_views.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/inventory/incident_files.py", "target": "cya/deficiencies/models.py"},
    {"source": "cya/deficiencies/photo_lifecycle.py", "target": "cya/deficiencies/"},
    {"source": "cya/deficiencies/photo_lifecycle.py", "target": "cya/inventory/"},
    {"source": "cya/deficiencies/photo_purge.py", "target": "cya/deficiencies/"},
    {"source": "cya/deficiencies/photo_purge.py", "target": "cya/inventory/"},
)

CONTRACT_TESTS = (
    "cya.tests.test_audit_integrity_db",
    "cya.tests.test_audit_schema",
    "cya.tests.test_cross_organization_isolation",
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
# migration graph, so a new cross-module dependency must update this reviewed contract.
MODULE_INSTALL_APPS = {
    "inventory": (
        "cya_checklists",
        "cya_checks",
        "cya_conditions",
        "cya_deficiencies",
        "cya_inspections",
        "cya_kits",
        "cya_obligations",
        "cya_paper",
        "cya_schedules",
        "cya_seals",
    ),
    "vehicle_checks": ("cya_inventory",),
}

CORE_LANE = (
    "cya.accounts",
    "cya.authorization",
    "cya.core",
    "cya.live_updates",
    "cya.notifications",
    "cya.routing",
    "cya.shell",
    "cya.tests",
    "cya.view_as",
    "tests",
)
