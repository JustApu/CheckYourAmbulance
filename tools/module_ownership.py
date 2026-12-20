"""Literal ownership and lane metadata for the module-boundary contract."""

CORE_PATHS = ("cya/", "cya/testing/truncation.py")
SHARED_PATHS = (
    "cya/deficiencies/photo_store.py",
    "cya/deficiencies/photo_archive.py",
    "cya/deficiencies/photo_processing.py",
    "cya/deficiencies/photo_lifecycle.py",
    "cya/deficiencies/photo_purge.py",
    "cya/deficiencies/photo_purge_spool.py",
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
    "cya/inventory/manifest.py",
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
)

# Full-suite scenario dispatchers are shared by multiple modules. These vehicle-checks adapters
# are intentional dependencies of the dispatcher, not core runtime imports.
FULL_CONSUMES = (
    "cya/testing/inspections.py",
    "cya/testing/obligations.py",
    "cya/testing/resolution.py",
)

# Transitional full-mode ownership for Ambulance checks remains until issue #723 installs its
# registry. These explicit edges are the current cross-owner imports that future parts will remove.
TRANSITIONAL_EXCEPTIONS = (
    {"source": "cya/inspections/workflow_views.py", "target": "cya/inventory/"},
    {"source": "cya/inspections/tests/test_deficiency_restocking.py", "target": "cya/inventory/"},
    {"source": "cya/kits/item_alias_views.py", "target": "cya/inventory/"},
    {"source": "cya/deficiencies/photo_purge.py", "target": "cya/inventory/"},
    {"source": "cya/deficiencies/photo_lifecycle.py", "target": "cya/inventory/"},
    {"source": "cya/deficiencies/models.py", "target": "cya/inventory/"},
    {
        "source": "cya/deficiencies/migrations/0012_incident_file_purge_outbox.py",
        "target": "cya/inventory/",
    },
    {
        "source": "cya/deficiencies/tests/test_photo_retention_command.py",
        "target": "cya/inventory/",
    },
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

