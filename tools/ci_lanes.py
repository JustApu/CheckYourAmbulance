#!/usr/bin/env python3
"""Route a pull request's changed files to CI lanes (issues #19, #692 and #725).

Reads changed paths (both the new and the previous name of a rename) one per line on standard
input and decides, in one pass:

- run-django: whether the Django/MariaDB job runs at all;
- django-mode: "full" (lint, checks, the whole offline suite and the helper tests), "focused"
  (lint, checks and only the selected labels: the focused suites of changed server-rendered
  templates, or the module lanes of issue #725 - each lane's tests, its core contract tests and
  the labels its declared dependencies add) or "none" (no Django job);
- django-labels: the manage.py test labels for that job;
- django-exclude-tags: the test tag a full run or a lane leaves out ("migration_rollback"), or
  nothing;
- django-shard-count and django-shards: how many parallel jobs per MariaDB version split the
  suite, and the JSON list of their 1-based shard numbers;
- django-lanes: the module lanes selected, by key (empty for a full or focused run);
- django-scoped: the jobs that run a module installed alone with core and the shared stored files
  (cya.testing.scoped_settings; issue #720), as a JSON list of module, shard and shard count: one
  module's jobs for each selected lane, every module's for a full run, and none otherwise. These
  repeat the full install's runs until the owner retires them (the reset release on the go-live
  host);
- run-client-scripts: whether the Node client-script harnesses run;
- run-browser-smoke: whether the deterministic cross-viewport browser smoke runs.

Lanes come from the module manifests (cya/<key>/manifest.py) and the ownership literals in
tools/module_ownership.py, read with ast and never imported or executed; a new module gets a lane
by adding a manifest and no change here. The classifier fails closed: a failed or empty file
query, a truncated list, an invalid module contract, an unclassified path, a path with a core,
shared, tooling or full owner, a changed manifest, a workflow change or a template without focused
coverage runs the full Django suite and both UI jobs. Documentation-only paths need neither (the
workflow's top-level path filter usually skips those PRs before any job starts). Every value
printed is one of the constants below or a manifest value that passed validation (a test label
that names an existing package or module, a lane key), never text taken from a path.

Issue #158: a full run on a pull request leaves out the slow tests tagged migration_rollback
unless the PR changes one of their inputs (MIGRATION_PATH, MIGRATION_IMPORTS,
MIGRATION_TEST_INPUTS, a manifest's migration_test_inputs, MIGRATION_TOOLING) or the routing fails
closed. Every other event, including the nightly schedule, runs them.

Usage: tools/ci_lanes.py [--all | --query-failed] [--github-output FILE] < paths

--all is for events other than a pull request (push to main, manual dispatch, schedule): full
suite including the migration tests, and both UI jobs.
"""

import argparse
import json
import re
import sys
from pathlib import Path

if __package__:
    from .module_contract import (
        KEY_PATTERN,
        ManifestError,
        label_exists,
        owner_for_path,
        validate_manifests,
    )
    from .module_ownership import (
        CONTRACT_TESTS,
        CORE_CONSUMES,
        CORE_PATHS,
        FULL_PATHS,
        MODULE_APP_ROOTS,
        MODULE_INSTALL_APPS,
        NEUTRAL_PATHS,
        SHARED_PATHS,
        TOOLING_PATHS,
    )
else:  # Executed directly as ``python tools/ci_lanes.py`` in GitHub Actions.
    from module_contract import (
        KEY_PATTERN,
        ManifestError,
        label_exists,
        owner_for_path,
        validate_manifests,
    )
    from module_ownership import (
        CONTRACT_TESTS,
        CORE_CONSUMES,
        CORE_PATHS,
        FULL_PATHS,
        MODULE_APP_ROOTS,
        MODULE_INSTALL_APPS,
        NEUTRAL_PATHS,
        SHARED_PATHS,
        TOOLING_PATHS,
    )

ROOT = Path(__file__).resolve().parents[1]
FULL_LABELS = ("cya",)
# Full runs split the suite across this many jobs per MariaDB version, by a stable hash of the
# test class (cya/testing/sharding.py; issue #158 item 4, option 3). Focused runs use one job; a
# lane uses the largest shard count its modules declare (at most this many).
DJANGO_SHARDS = 4  # 3 until 2026-12-17, when a full shard reached the 30-minute job cap

# Names an owner may not take as a module key: they are the non-module owners of a path.
RESERVED_OWNERS = frozenset({"core", "shared", "tooling", "neutral", "full"})

# Issue #158 item 4, option 2. Test classes that reverse or reapply migrations carry this tag
# (tools/migration_test_tags.py checks that none is missing it).
MIGRATION_TAG = "migration_rollback"
# Any file in a migrations package under cya/, whatever the app's package name (any valid Python
# identifier, digits included) or nesting depth.
MIGRATION_PATH = re.compile(r"^cya/(?:[A-Za-z_][A-Za-z0-9_]*/)+migrations/.+")
# The app directory of a migration path, to find the modules whose migrations depend on it.
MIGRATION_APP = re.compile(r"^cya/([A-Za-z_][A-Za-z0-9_]*)/(?:[A-Za-z_][A-Za-z0-9_]*/)*migrations/")
# Application modules that a migration imports, so that changing them changes what a migration
# does. tools/tests/test_ci_lanes.py fails if a migration imports a module not listed here.
MIGRATION_IMPORTS = frozenset(
    {
        "cya/accounts/fields.py",
        "cya/checklists/models.py",
        # Inventory's shared asset migration reads the event-kind enum from its models.
        "cya/inventory/models.py",
        # The reset migrations render the audit guard for the installed modules (issue #720).
        "cya/core/audit_guard_operation.py",
        # The Vehicle Officer migrations widen role rules through it (issue #535).
        "cya/core/role_widening.py",
        "cya/obligations/models.py",
    }
)
# Test modules with tagged classes, and the test-support modules they import (directly or through
# each other) from a tests package. tools/tests/test_ci_lanes.py fails if this list misses one.
# Each module manifest lists its own migration_test_inputs; Contract unions them with this set.
MIGRATION_TEST_INPUTS = frozenset(
    {
        # The audit schema lifecycle tests drop and recreate guards on a disposable schema.
        "cya/tests/test_audit_integrity_db.py",
        # The migration reset: the record move, its refusals and a fresh install (issue #720).
        "cya/tests/test_later_reset.py",
        "cya/tests/test_scoped_install.py",
        # Inventory's tagged migration round-trip fixture imports the catalog test case.
        "cya/inventory/tests/test_catalog.py",
        # The undo of asset problems, sessions, checks and obligations (issues #836 to #838)
        # builds on the direct database tests of their rules.
        "cya/checklists/tests/support.py",
        "cya/maintenance/tests/test_asset_check_database.py",
        "cya/maintenance/tests/test_asset_check_migration.py",
        "cya/maintenance/tests/test_asset_obligation_database.py",
        "cya/maintenance/tests/test_asset_obligation_migration.py",
        "cya/maintenance/tests/test_asset_problem_database.py",
        "cya/maintenance/tests/test_asset_problem_migration.py",
        "cya/maintenance/tests/test_asset_session_database.py",
        "cya/obligations/tests/support.py",
        # The undo of what lets a zone change write check schedules (issue #839).
        "cya/equipment_maintenance/tests/test_schedules.py",
        "cya/maintenance/tests/test_check_schedule_zone_migration.py",
        # The undo of the events of the email about checks (issue #843).
        "cya/maintenance/tests/test_check_alert_migration.py",
        # The undo of the schedule slot names (issue #878).
        "cya/tests/test_slot_name_migration.py",
    }
)
# What decides which tests run and how the test database is built: the shared test package and
# runner, settings and database session checks, the reset record switch that migrate runs first,
# dependencies, the tag check and this routing.
MIGRATION_TOOLING = re.compile(
    r"^(?:cya/testing/.+|cya/settings\.py|cya/core/db\.py|manage\.py|pyproject\.toml"
    r"|cya/routing/migration_reset\.py|cya/routing/management/commands/migrate\.py"
    r"|requirements/.+|tools/migration_test_tags\.py|tools/ci_lanes\.py"
    r"|tools/tests/test_ci_lanes\.py|tools/tests/test_migration_test_tags\.py)$"
)
# GitHub's list-pull-request-files endpoint returns at most 3,000 files; at or above that count
# the returned list may be a prefix that misses a server path, so routing fails closed.
FILE_LIST_LIMIT = 3000

# Server-rendered template or client-asset paths: cya/<app>/templates/** or cya/<app>/static/**.
UI_PATH = re.compile(r"^cya/([a-z_]+)/(?:templates|static)/.+")
# The offline Node harnesses that execute the client scripts.
HARNESS_PATH = re.compile(r"^cya/[a-z_]+/tests/[a-z_]+_harness\.js$")

# The core parts of the UI maps. A module's manifest adds its own (ui.focused, ui.harnesses,
# ui.browser_scripts, ui.browser_css); Contract merges them. An app with no focused suite has none
# of its own: a module-owned page then uses the module's lane labels, any other page runs the full
# suite.
CORE_UI_TESTS = {
    "authorization": (
        "cya.authorization",
        "cya.tests.test_role_administration_http",
        "cya.tests.test_role_transition_integration",
    ),
    "shell": ("cya.tests.test_shell", "cya.tests.test_home"),
}

# Shared shell templates that affect every extending/included page keep full coverage. Only the
# shell's leaf pages use its focused suite; an unmapped shell template also fails closed below.
SHELL_FULL_TEMPLATES = frozenset(
    {
        "cya/shell/templates/shell/reorder.js",  # included by cross-module reorder pages
        "cya/shell/templates/shell/command_flow.js",  # included by cross-module check pages
        "cya/shell/templates/shell/base.html",
        "cya/shell/templates/shell/save_state.html",
        "cya/shell/templates/shell/brand_mark.html",  # in every page header (issue #194)
        "cya/shell/templates/shell/empty_state.html",  # included by many apps (issue #194)
    }
)
SHELL_FOCUSED_TEMPLATES = frozenset(
    {
        "cya/shell/templates/shell/home.html",
        "cya/shell/templates/shell/forbidden.html",
        "cya/shell/templates/shell/placeholder.html",
        "cya/shell/templates/shell/administration.html",
    }
)

# Only CSS files loaded directly by the browser fixture may bypass database checks.
CORE_BROWSER_CSS = frozenset({"cya/shell/templates/shell/shell.css"})

# Core client scripts with an offline Node harness that reads their source.
CORE_SCRIPT_HARNESSES = {
    "cya/shell/templates/shell/reorder.js": "cya/inventory/tests/dashboard_reorder_harness.js",
    "cya/shell/templates/shell/command_flow.js": "cya/shell/tests/command_flow_harness.js",
    # Routing has no focused UI suite, so a change here runs the full suite as well (#438).
    "cya/routing/templates/routing/console_copy.js": "cya/routing/tests/console_copy_harness.js",
    "cya/routing/templates/routing/troubleshoot_scope.js": (
        "cya/routing/tests/troubleshoot_scope_harness.js"
    ),
}

# These core scripts are read and executed in Chromium rather than a mock-DOM harness.
CORE_BROWSER_SCRIPTS = frozenset(
    {
        "cya/authorization/templates/authorization/roles.js",
        "cya/shell/templates/shell/shell.js",
    }
)
BROWSER_TEST_PATHS = frozenset(
    {
        "tools/browser_smoke.mjs",
        "tools/vehicle_landing_smoke.mjs",
        "tools/vehicle_readings_smoke.mjs",
        "tools/vehicle_print_smoke.mjs",
        "tools/configuration_screen_smoke.mjs",
        "tools/photos_panel_smoke.mjs",
    }
)

# Documentation and repository metadata need neither lane.
NEUTRAL_PATH = re.compile(r"^(?:docs/.*|.*\.md|\.gitignore|\.gitattributes)$")
# Markdown read by tests, so a server input despite the extension: the contract manifest test
# reads the contracts document; cya/tests/test_asgi_server.py parses the runbook's launch command;
# cya/tests/test_email_first_signin.py reads the cookie table in the privacy commitments.
# tools/tests/test_ci_lanes.py fails if a test starts reading another document not listed here.
# A module's manifest `documents` names the ones its lane may keep in the lane.
SERVER_DOCUMENTS = frozenset(
    {"docs/data-model-contracts.md", "docs/deployment-runbook.md", "docs/privacy-commitments.md"}
)
# Paths known to affect only server checks (Python, migrations, dependencies, tests, tools).
SERVER_PATH = re.compile(
    r"^(?:cya/.+\.py|tests/.+|tools/.+|requirements/.+|manage\.py|pyproject\.toml|compose\.ya?ml)$"
)
# Issue templates, their configuration and issue forms (issue #574): repository metadata that no
# job reads, so the whole .github/ISSUE_TEMPLATE/ tree is neutral.
TEMPLATE_METADATA_PATH = re.compile(r"^\.github/ISSUE_TEMPLATE/.+$")
# A module manifest, whoever owns it: it decides its own lane, so a PR cannot shrink its own lane.
MANIFEST_PATH = re.compile(r"^cya/[A-Za-z_][A-Za-z0-9_]*/manifest\.py$")
# Workflow and CI configuration: run both lanes so the changed jobs are exercised.
WORKFLOW_PATH = re.compile(r"^\.github/.+")


class Contract:
    """The module manifests and path owners, loaded once per classification."""

    def __init__(self, root):
        self.root = Path(root)
        manifests = validate_manifests(
            sorted((self.root / "cya").glob("*/manifest.py")),
            root=self.root,
            max_shards=DJANGO_SHARDS,
        )
        if not manifests:
            raise ManifestError("no module manifest was found")
        for manifest in manifests:
            if manifest["key"] in RESERVED_OWNERS:
                raise ManifestError(f"module key {manifest['key']!r} is a reserved owner name")
            if not KEY_PATTERN.fullmatch(manifest["key"]):
                raise ManifestError(f"module key {manifest['key']!r} is malformed")
        self.modules = {manifest["key"]: manifest for manifest in manifests}
        self.owners = {
            "core": CORE_PATHS,
            "shared": SHARED_PATHS,
            "tooling": TOOLING_PATHS,
            "neutral": NEUTRAL_PATHS,
            "full": FULL_PATHS,
        }
        self.owners.update({key: manifest["paths"] for key, manifest in self.modules.items()})
        self.ui_tests = dict(CORE_UI_TESTS)
        self.script_harnesses = dict(CORE_SCRIPT_HARNESSES)
        self.browser_scripts = set(CORE_BROWSER_SCRIPTS)
        self.browser_css = set(CORE_BROWSER_CSS)
        for manifest in manifests:
            ui = manifest["ui"]
            for app in ui["focused"]:
                if app in self.ui_tests:
                    raise ManifestError(f"ui.focused app {app!r} is declared twice")
            self.ui_tests.update(ui["focused"])
            self.script_harnesses.update(ui["harnesses"])
            self.browser_scripts.update(ui["browser_scripts"])
            self.browser_css.update(ui["browser_css"])
        self.migration_inputs = MIGRATION_TEST_INPUTS.union(
            *(manifest["migration_test_inputs"] for manifest in manifests)
        )

    def owner(self, path):
        """The owner of a path: a module key, a reserved owner name or None."""
        return owner_for_path(path, self.owners)

    def lane_labels(self, key):
        """A module lane's labels: its tests, host-check labels, core tests and contract tests."""
        manifest = self.modules[key]
        return tuple(
            dict.fromkeys(
                (
                    *manifest["tests"],
                    *manifest["host_checks"]["serial"],
                    *manifest["core_tests"],
                    *manifest["integration_tests"],
                    *CONTRACT_TESTS,
                )
            )
        )

    def documents(self, key):
        return frozenset(self.modules[key]["documents"])

    def consumed_labels(self, path):
        """The labels a consumer declares for a changed path of a provider module."""
        labels = []
        owner = self.owner(path)
        # A user's integration tests import the provider's code, so only Python paths add them.
        if owner in self.modules and path.endswith(".py"):
            for key, manifest in self.modules.items():
                if key != owner:
                    labels.extend(manifest["uses"].get(owner, ()))
        if owner != "core" and path.endswith(".py"):
            for entry in CORE_CONSUMES:
                if _prefix_match(path, entry["path"]):
                    labels.extend(entry["tests"])
        return tuple(labels)

    def migration_labels(self, key):
        """The module's own migration tests, from its manifest's migration_test_inputs."""
        labels = []
        for path in self.modules[key]["migration_test_inputs"]:
            parts = path.removesuffix(".py").split("/")
            if path.endswith(".py") and parts[-1].startswith("test_") and "tests" in parts[:-1]:
                labels.append(".".join(parts))
        return tuple(labels)

    def dependent_modules(self, key, app_label):
        """The other modules whose migrations depend on the changed migration's app.

        The dependency is per app: a migration in an app of this module that no other module's
        migration closure includes selects nothing.
        """
        if app_label not in MODULE_APP_ROOTS.get(key, ()):
            return ()
        return tuple(
            other
            for other in self.modules
            if other != key and app_label in MODULE_INSTALL_APPS.get(other, ())
        )


def _prefix_match(path, pattern):
    return path.startswith(pattern) if pattern.endswith("/") else path == pattern


def load_contract(root=None):
    """The module contract for a checkout, or the error that makes it invalid."""
    try:
        return Contract(root or ROOT), None
    except (ManifestError, OSError, SyntaxError, UnicodeDecodeError, ValueError) as error:
        return None, error


def lane_labels(key, root=None):
    contract, error = load_contract(root)
    if error is not None:
        raise error
    return contract.lane_labels(key)


def valid_label(label, root=None):
    """Whether a test label is well formed and names an existing package or module."""
    return isinstance(label, str) and label_exists(Path(root or ROOT), label)


def is_migration_input(path, contract=None):
    """Whether a change to path can change what the migration_rollback tests do or find."""
    inputs = contract.migration_inputs if contract is not None else MIGRATION_TEST_INPUTS
    return bool(
        MIGRATION_PATH.match(path)
        or path in MIGRATION_IMPORTS
        or path in inputs
        or MIGRATION_TOOLING.match(path)
    )


def _neutral(path):
    return bool(NEUTRAL_PATH.match(path) or TEMPLATE_METADATA_PATH.match(path))


def _lane_only(paths, contract):
    """The module keys of a pull request whose every path is in a module, or is documentation
    that the touched modules allow, and none otherwise (the empty tuple)."""
    keys = []
    for path in paths:
        owner = contract.owner(path)
        if owner in contract.modules and owner != "full":
            keys.append(owner)
    touched = tuple(dict.fromkeys(keys))
    if not touched:
        return ()
    allowed = frozenset().union(*(contract.documents(key) for key in touched))
    for path in paths:
        if contract.owner(path) in contract.modules:
            continue
        if path in SERVER_DOCUMENTS:
            if path in allowed:
                continue
            return ()
        if not _neutral(path):
            return ()
    return touched


def parse_count(value):
    """The changed-file count as an int, or None for anything but a whole number.

    A bool, a float (1.5 would otherwise truncate to 1), None and text that is not plain digits
    are all refused.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        try:
            return int(value.strip())
        except ValueError:  # more digits than the interpreter converts
            return None
    return None


def classify(paths, query_failed=False, changed_files=None, root=None):
    """Return the lane decision for an iterable of changed paths.

    changed_files is the PR's total changed-file count from the event and is required: at or above
    the API's list limit, or when it is missing or malformed, the list may be incomplete and the
    decision fails closed.
    """
    paths = [p.strip() for p in paths if p.strip()]
    count = parse_count(changed_files)
    if count is None or count < 0 or count >= FILE_LIST_LIMIT:
        return _decision(
            full=True,
            client=True,
            browser=True,
            reason=f"the PR's changed-file count ({changed_files!r}) is missing, may reach the "
            f"{FILE_LIST_LIMIT}-file list limit or is unknown; running all lanes",
        )
    if query_failed or not paths:
        reason = "the changed-file query failed" if query_failed else "no changed files"
        return _decision(
            full=True, client=True, browser=True, reason=f"{reason}; running all lanes"
        )
    contract, error = load_contract(root)
    if error is not None:
        return _decision(
            full=True,
            client=True,
            browser=True,
            reason=f"module contract invalid ({type(error).__name__}); running all lanes",
        )
    try:
        decision = _classify(paths, contract)
    except ManifestError as error:
        return _decision(
            full=True,
            client=True,
            browser=True,
            reason=f"module ownership invalid ({type(error).__name__}); running all lanes",
        )
    return _validated(decision, contract)


def _classify(paths, contract):
    full = client = browser = migrations = False
    labels = []
    lanes = []
    reasons = []
    touched = _lane_only(paths, contract)
    for path in sorted(set(paths)):
        owner = contract.owner(path)
        if is_migration_input(path, contract):
            migrations = True
            reasons.append(f"{path}: migration test input; {MIGRATION_TAG} tests run")
            app = MIGRATION_APP.match(path)
            if touched and owner in contract.modules and app:
                for other in contract.dependent_modules(owner, f"cya_{app.group(1)}"):
                    labels.extend(contract.migration_labels(other))
                    reasons.append(f"{path}: a migration the {other} module's apps depend on")
        if path in SERVER_DOCUMENTS and touched and path in contract.documents(touched[0]):
            # Only a document every touched module allows passes _lane_only; its readers are
            # in the lane labels of the modules that allow it.
            for key in touched:
                if path in contract.documents(key):
                    lanes.append(key)
                    labels.extend(contract.lane_labels(key))
            reasons.append(f"{path}: read by a server test in the module lane")
        elif path in SERVER_DOCUMENTS:
            full = True
            reasons.append(f"{path}: read by a server test")
        elif _neutral(path):
            continue
        elif MANIFEST_PATH.match(path):
            full = True
            reasons.append(f"{path}: a module manifest decides its own lane; full suite")
        elif HARNESS_PATH.match(path):
            client = True
            reasons.append(f"{path}: client-script harness")
        elif match := UI_PATH.match(path):
            app_labels = contract.ui_tests.get(match.group(1))
            if app_labels is None and touched and owner in contract.modules:
                # A module page with no focused suite of its own uses the module's lane.
                lanes.append(owner)
                app_labels = contract.lane_labels(owner)
            if path in contract.browser_css:
                browser = True
                reasons.append(f"{path}: CSS; browser smoke")
            elif path in SHELL_FULL_TEMPLATES:
                full = True
                client = client or path in contract.script_harnesses
                browser = True
                reasons.append(
                    f"{path}: shared shell template; full suite and applicable UI checks"
                )
            elif path in contract.script_harnesses:
                client = True
                if app_labels is None:
                    full = True
                    reasons.append(f"{path}: script without focused coverage; full suite")
                else:
                    labels.extend(app_labels)
                    reasons.append(f"{path}: tested client script; focused tests and harness")
            elif path in contract.browser_scripts:
                browser = True
                if app_labels is None:
                    full = True
                    reasons.append(f"{path}: browser script without focused coverage; full suite")
                else:
                    labels.extend(app_labels)
                    reasons.append(f"{path}: shared shell script; focused tests and browser smoke")
            elif path in SHELL_FOCUSED_TEMPLATES:
                labels.extend(contract.ui_tests["shell"])
                browser = True
                reasons.append(f"{path}: shell leaf template; focused tests and browser smoke")
            elif path.endswith(".html") and app_labels is not None and match.group(1) != "shell":
                browser = True
                labels.extend(app_labels)
                reasons.append(f"{path}: server template; focused tests and browser smoke")
            else:
                full = client = browser = migrations = True
                reasons.append(f"{path}: UI path without explicit focused coverage; all lanes")
        elif path in BROWSER_TEST_PATHS:
            full = True
            browser = True
            reasons.append(f"{path}: browser test source; full suite and browser smoke")
        elif WORKFLOW_PATH.match(path):
            full = client = browser = migrations = True
            reasons.append(f"{path}: CI configuration; all lanes")
        elif touched and owner in contract.modules and path.endswith(".py"):
            lanes.append(owner)
            labels.extend(contract.lane_labels(owner))
            reasons.append(f"{path}: {owner} module only; {owner} lane")
        elif SERVER_PATH.match(path):
            full = True
            reasons.append(f"{path}: server")
        else:
            full = client = browser = migrations = True
            reasons.append(f"{path}: unclassified; all lanes")
        if touched and not full:
            extra = contract.consumed_labels(path)
            if extra:
                labels.extend(extra)
                reasons.append(f"{path}: consumed elsewhere; the consumers' declared tests run")

    if full:
        if not migrations:
            reasons.append(f"no migration test input changed; {MIGRATION_TAG} tests excluded")
        return _decision(
            full=True,
            client=client,
            browser=browser,
            migrations=migrations,
            reason="; ".join(reasons),
        )
    selected = tuple(dict.fromkeys(lane for lane in lanes if lane in contract.modules))
    if labels and touched and selected:
        # A module lane: its labels reach the tagged tests (see Contract.lane_labels).
        if not migrations:
            reasons.append(f"no migration test input changed; {MIGRATION_TAG} tests excluded")
        shards = max((contract.modules[key]["shards"] for key in selected), default=1)
        return _decision(
            labels=tuple(dict.fromkeys(labels)),
            lanes=selected,
            shards=shards,
            client=client,
            browser=browser,
            migrations=migrations,
            reason=f"lanes {', '.join(selected) or 'none'}: " + "; ".join(reasons),
        )
    if labels:
        unique = tuple(dict.fromkeys(labels))
        return _decision(labels=unique, client=client, browser=browser, reason="; ".join(reasons))
    return _decision(
        client=client, browser=browser, reason="; ".join(reasons) or "documentation only"
    )


def _validated(decision, contract):
    """Fail closed when a decision carries a label or lane key that is not a validated value."""
    labels = decision["django-labels"]
    bad = [
        label
        for label in labels
        if label not in FULL_LABELS and not valid_label(label, contract.root)
    ]
    bad += [key for key in decision["django-lanes"] if not KEY_PATTERN.fullmatch(key)]
    count = decision["django-shard-count"]
    if bad or not 1 <= count <= DJANGO_SHARDS:
        return _decision(
            full=True,
            client=True,
            browser=True,
            reason="a selected label, lane or shard count failed validation; running all lanes",
        )
    return decision


def _decision(
    full=False,
    client=False,
    browser=False,
    labels=(),
    migrations=True,
    reason="",
    lanes=(),
    shards=1,
):
    """A lane decision. migrations=False leaves the tagged tests out of a full run or a module
    lane; the UI focused runs reach no tagged test and always pass the default.

    Fail-closed callers rely on the default: every full decision runs the migration tests unless
    the path loop found no migration input.
    """
    if full:
        return {
            "run-django": True,
            "django-mode": "full",
            "django-labels": FULL_LABELS,
            "django-exclude-tags": () if migrations else (MIGRATION_TAG,),
            "django-shard-count": DJANGO_SHARDS,
            "django-lanes": (),
            "run-client-scripts": client,
            "run-browser-smoke": browser,
            "reason": reason,
        }
    # Only a module lane's labels include a tagged module (tools/tests/test_ci_lanes.py checks
    # that no focused UI label does), and a lane uses the shard count its modules declare.
    return {
        "run-django": bool(labels),
        "django-mode": "focused" if labels else "none",
        "django-labels": tuple(labels),
        "django-exclude-tags": () if migrations or not labels else (MIGRATION_TAG,),
        "django-shard-count": shards if lanes else 1,
        "django-lanes": tuple(lanes),
        "run-client-scripts": client,
        "run-browser-smoke": browser,
        "reason": reason,
    }


def scoped_jobs(decision, root=None):
    """The module-alone jobs that go with a decision (issue #720): see django-scoped above.

    An invalid contract yields none: the decision is then the full suite, whose tool tests fail.
    """
    contract, error = load_contract(root)
    if error is not None:
        return []
    keys = decision["django-lanes"]
    if decision["django-mode"] == "full":
        keys = tuple(contract.modules)
    return [
        {"module": key, "shard": shard, "count": contract.modules[key]["shards"]}
        for key in keys
        for shard in range(1, contract.modules[key]["shards"] + 1)
    ]


def output_lines(decision):
    count = decision["django-shard-count"]
    return [
        f"run-django={'true' if decision['run-django'] else 'false'}",
        f"django-mode={decision['django-mode']}",
        f"django-labels={' '.join(decision['django-labels'])}",
        f"django-exclude-tags={' '.join(decision['django-exclude-tags'])}",
        f"django-shard-count={count}",
        f"django-shards=[{','.join(str(index) for index in range(1, count + 1))}]",
        f"django-lanes={' '.join(decision['django-lanes'])}",
        f"django-scoped={json.dumps(scoped_jobs(decision), separators=(',', ':'))}",
        f"run-client-scripts={'true' if decision['run-client-scripts'] else 'false'}",
        f"run-browser-smoke={'true' if decision['run-browser-smoke'] else 'false'}",
    ]


def summary_markdown(decision):
    """The lane decision as Markdown for the job's step summary: validated values only."""
    lanes = " ".join(decision["django-lanes"]) or "none"
    labels = " ".join(decision["django-labels"]) or "none"
    return (
        "### CI lane decision\n\n"
        f"- Django job: {'yes' if decision['run-django'] else 'no'} ({decision['django-mode']})\n"
        f"- Module lanes: {lanes}\n"
        f"- Test labels: `{labels}`\n"
        f"- Shards: {decision['django-shard-count']}\n"
        f"- Excluded tags: {' '.join(decision['django-exclude-tags']) or 'none'}\n"
        f"- Client scripts: {'yes' if decision['run-client-scripts'] else 'no'}; "
        f"browser smoke: {'yes' if decision['run-browser-smoke'] else 'no'}\n\n"
        "The reason line lists the paths that decided it; it is in the job log.\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--all",
        action="store_true",
        help="not a pull request: full suite with the migration tests, and both UI jobs",
    )
    parser.add_argument("--query-failed", action="store_true")
    parser.add_argument("--changed-files", help="the PR's total changed-file count")
    parser.add_argument("--github-output")
    parser.add_argument("--summary", help="append the decision as Markdown (the step summary)")
    args = parser.parse_args(argv)
    if args.all:
        decision = _decision(
            full=True, client=True, browser=True, reason="not a pull request; all lanes"
        )
    else:
        decision = classify(
            [] if args.query_failed else sys.stdin, args.query_failed, args.changed_files
        )
    print(f"Lane decision: {decision['reason']}")
    lines = output_lines(decision)
    for line in lines:
        print(line)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(summary_markdown(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
