"""Routing tests for tools/ci_lanes.py (issue #19).

These assert the configured patterns and the fail-closed behavior, not GitHub's path filtering.
"""

import ast
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cya.routing.catalog import MODULE_KEYS
from tools.module_contract import load_manifest
from tools.module_ownership import CONTRACT_TESTS, CORE_LANE, MODULE_APP_ROOTS

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import ci_lanes  # noqa: E402

TEMPLATE = "cya/inspections/templates/inspections/deficiency.html"
SCRIPT = "cya/inspections/templates/inspections/workflows.js"


CONTRACT, CONTRACT_ERROR = ci_lanes.load_contract()
INVENTORY_LABELS = ci_lanes.lane_labels("inventory")
INVENTORY_DOCUMENTS = frozenset(CONTRACT.modules["inventory"]["documents"])
# An Inventory change also runs the Purchasing tests that need Inventory's code or tables.
INVENTORY_RUN_LABELS = (
    *INVENTORY_LABELS,
    *CONTRACT.modules["purchasing"]["uses"]["inventory"],
)


def classify(paths, **kwargs):
    """The production classifier with the PR's changed-file count, which it requires."""
    paths = list(paths)
    kwargs.setdefault("changed_files", len(paths))
    return ci_lanes.classify(paths, **kwargs)


def lanes(*paths, **kwargs):
    decision = classify(list(paths), **kwargs)
    return (
        decision["run-django"],
        decision["django-mode"],
        decision["django-labels"],
        decision["run-client-scripts"],
    )


def browser_smoke(*paths, **kwargs):
    return classify(list(paths), **kwargs)["run-browser-smoke"]


class RoutingTests(unittest.TestCase):
    def test_seal_page_changes_run_its_template_tests_and_script_harness(self):
        template = classify(["cya/seals/templates/seals/vehicle.html"])
        self.assertEqual(template["django-mode"], "focused")
        self.assertIn("cya.seals", template["django-labels"])
        script = classify(["cya/seals/templates/seals/vehicle.js"])
        self.assertIn("cya.seals", script["django-labels"])
        self.assertTrue(script["run-client-scripts"])

    def test_ui_only_runs_client_scripts_and_focused_template_tests(self):
        run, mode, labels, client = lanes(TEMPLATE, SCRIPT)
        self.assertEqual((run, mode, client), (True, "focused", True))
        # inspections templates are included by operations and attention pages
        for label in ("cya.inspections", "cya.attention", "cya.operations"):
            self.assertIn(label, labels)
        self.assertNotIn("cya", labels)
        self.assertEqual(len(labels), len(set(labels)))

    def test_html_templates_keep_focused_django_tests_and_add_browser_smoke(self):
        self.assertEqual(
            lanes(TEMPLATE),
            (
                True,
                "focused",
                (
                    "cya.inspections",
                    "cya.attention",
                    "cya.maintenance.tests.test_asset_problem_pages",
                    "cya.operations",
                    "cya.seals",
                    "cya.shell",
                    "cya.tests.test_background_refresh",
                    "cya.tests.test_home",
                ),
                False,
            ),
        )
        self.assertTrue(browser_smoke(TEMPLATE))

    def test_shell_leaf_templates_use_the_existing_focused_suite(self):
        for path in ci_lanes.SHELL_FOCUSED_TEMPLATES:
            with self.subTest(path=path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "focused")
                self.assertEqual(
                    decision["django-labels"], ("cya.tests.test_shell", "cya.tests.test_home")
                )
                self.assertTrue(decision["run-browser-smoke"])

    def test_shared_shell_templates_keep_the_full_suite(self):
        for path in ci_lanes.SHELL_FULL_TEMPLATES:
            with self.subTest(path=path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "full")
                self.assertTrue(decision["run-browser-smoke"])

    def test_covered_css_uses_browser_smoke_without_database_or_client_harnesses(self):
        for path in CONTRACT.browser_css:
            with self.subTest(path=path):
                self.assertEqual(lanes(path), (False, "none", (), False))
                self.assertTrue(browser_smoke(path))

    def test_only_mapped_context_scripts_use_focused_tests_and_node_harnesses(self):
        for path in CONTRACT.script_harnesses:
            with self.subTest(path=path):
                decision = classify([path])
                # An app without a focused UI suite fails closed to the full suite.
                app = path.split("/")[1]
                owner = CONTRACT.owner(path)
                expected = (
                    "full"
                    if path in ci_lanes.SHELL_FULL_TEMPLATES
                    else "focused"
                    if app in CONTRACT.ui_tests or owner in CONTRACT.modules
                    else "full"
                )
                self.assertEqual(decision["django-mode"], expected)
                self.assertTrue(decision["run-client-scripts"])
                self.assertEqual(
                    decision["run-browser-smoke"], path in ci_lanes.SHELL_FULL_TEMPLATES
                )

    def test_shared_shell_script_uses_shell_tests_and_browser(self):
        decision = classify(["cya/shell/templates/shell/shell.js"])
        self.assertEqual(decision["django-labels"], ("cya.tests.test_shell", "cya.tests.test_home"))
        self.assertTrue(decision["run-browser-smoke"])

    def test_role_matrix_script_uses_authorization_tests_and_browser_smoke(self):
        decision = classify(["cya/authorization/templates/authorization/roles.js"])
        self.assertEqual(
            decision["django-labels"],
            (
                "cya.authorization",
                "cya.tests.test_role_administration_http",
                "cya.tests.test_role_transition_integration",
            ),
        )
        self.assertTrue(decision["run-browser-smoke"])
        self.assertFalse(decision["run-client-scripts"])

    def test_browser_test_source_change_runs_full_server_and_browser_checks(self):
        for path in ci_lanes.BROWSER_TEST_PATHS:
            with self.subTest(path=path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "full")
                self.assertTrue(decision["run-browser-smoke"])

    def test_unknown_ui_paths_run_every_lane(self):
        decision = classify(["cya/newapp/static/newapp/app.css"])
        self.assertEqual(decision["django-mode"], "full")
        self.assertTrue(decision["run-client-scripts"])
        self.assertTrue(decision["run-browser-smoke"])

    def test_harness_only_runs_client_scripts_without_the_database(self):
        self.assertEqual(
            lanes("cya/operations/tests/status_script_harness.js"), (False, "none", (), True)
        )

    def test_server_only_runs_the_full_suite_without_client_scripts(self):
        for path in (
            "cya/routing/modules.py",
            "cya/core/migrations/0019_example.py",
            "requirements/base.txt",
            "tests/test_audit_grants.py",
            "tools/validate_scenarios.py",
            "manage.py",
            "pyproject.toml",
        ):
            with self.subTest(path):
                self.assertEqual(lanes(path), (True, "full", ("cya",), False))

    def test_a_module_server_change_with_its_template_runs_its_lane_and_browser_smoke(self):
        decision = classify([TEMPLATE, "cya/inspections/workflow_views.py"])
        self.assertEqual(decision["django-mode"], "focused")
        self.assertEqual(decision["django-lanes"], ("vehicle_checks",))
        self.assertTrue(decision["run-browser-smoke"])

    def test_a_core_server_change_with_a_template_runs_full_suite_and_browser_smoke(self):
        self.assertEqual(lanes(TEMPLATE, "cya/routing/modules.py"), (True, "full", ("cya",), False))
        self.assertTrue(browser_smoke(TEMPLATE, "cya/routing/modules.py"))

    def test_issue_and_pull_request_templates_run_no_lane(self):
        # Issue #574: template metadata is neutral, alone or with documentation.
        templates = (
            ".github/ISSUE_TEMPLATE/config.yml",
            ".github/ISSUE_TEMPLATE/bug.yaml",
            ".github/ISSUE_TEMPLATE/milestone-work.md",
            ".github/ISSUE_TEMPLATE/nested/form.yml",
            ".github/ISSUE_TEMPLATE/notes.txt",
            ".github/pull_request_template.md",
        )
        self.assertEqual(lanes(*templates), (False, "none", (), False))
        self.assertFalse(browser_smoke(*templates))
        self.assertEqual(lanes(*templates, "docs/coordination.md"), (False, "none", (), False))

    def test_a_template_with_a_server_change_runs_the_server_lane(self):
        self.assertEqual(
            lanes(".github/ISSUE_TEMPLATE/config.yml", "cya/routing/modules.py"),
            (True, "full", ("cya",), False),
        )
        decision = classify([".github/ISSUE_TEMPLATE/config.yml", "cya/checks/models.py"])
        self.assertEqual(decision["django-lanes"], ("vehicle_checks",))

    def test_workflow_and_configuration_changes_run_both_lanes(self):
        for path in (
            ".github/workflows/checks.yml",
            ".github/dependabot.yml",
            ".github/workflows/ISSUE_TEMPLATE/form.yml",
            ".github/issue_template.yml",
        ):
            with self.subTest(path):
                self.assertEqual(lanes(path), (True, "full", ("cya",), True))

    def test_a_rename_is_routed_by_both_names(self):
        # The workflow passes filename and previous_filename; either side can require a lane.
        decision = classify(["cya/inspections/views.py", TEMPLATE])
        self.assertEqual(decision["django-lanes"], ("vehicle_checks",))
        self.assertTrue(browser_smoke("cya/inspections/views.py", TEMPLATE))
        # Moving a file between modules runs both lanes.
        both = classify(["cya/kits/stock.py", "cya/inventory/stock.py"])
        self.assertEqual(set(both["django-lanes"]), {"vehicle_checks", "inventory"})
        self.assertEqual(lanes("cya/shell/old.py", "docs/new.md"), (True, "full", ("cya",), False))

    def test_a_deletion_is_routed_by_its_path(self):
        self.assertEqual(lanes("cya/operations/templates/operations/old.html")[1], "focused")
        self.assertEqual(
            classify(["cya/checks/old_module.py"])["django-lanes"], ("vehicle_checks",)
        )
        self.assertEqual(lanes("cya/routing/old_module.py")[1], "full")

    def test_unknown_paths_fail_closed_to_both_lanes(self):
        for path in ("Dockerfile", "cya/checks/fixtures/data.json", "scripts/run.sh", "Makefile"):
            with self.subTest(path):
                self.assertEqual(lanes(path), (True, "full", ("cya",), True))
                self.assertTrue(browser_smoke(path))

    def test_deployment_and_test_host_configuration_fail_closed(self):
        for path in ("deploy/rocky9/cya.service", "deploy/backup/cya-backup-full", "Dockerfile"):
            with self.subTest(path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "full")
                self.assertTrue(decision["run-client-scripts"])
                self.assertTrue(decision["run-browser-smoke"])

    def test_a_template_without_focused_coverage_runs_the_full_suite(self):
        self.assertEqual(
            lanes("cya/shell/templates/shell/unknown.dat"), (True, "full", ("cya",), True)
        )
        self.assertEqual(
            lanes("cya/shell/templates/shell/new-page.html"),
            (True, "full", ("cya",), True),
        )
        self.assertEqual(lanes("cya/newapp/static/newapp/app.css")[1], "full")

    def test_documentation_needs_neither_lane_except_the_contract_document(self):
        self.assertEqual(
            lanes("README.md", "docs/review.md", "docs/x.json", ".gitignore"),
            (False, "none", (), False),
        )
        self.assertEqual(lanes("docs/data-model-contracts.md")[1], "full")
        self.assertEqual(lanes("docs/deployment-runbook.md")[1], "full")

    def test_query_failure_and_empty_results_fail_closed(self):
        self.assertEqual(lanes(query_failed=True), (True, "full", ("cya",), True))
        self.assertEqual(lanes(), (True, "full", ("cya",), True))
        self.assertEqual(lanes("", "  "), (True, "full", ("cya",), True))
        self.assertTrue(browser_smoke(query_failed=True))
        self.assertTrue(browser_smoke())

    def test_a_list_that_may_be_truncated_fails_closed(self):
        # The files endpoint returns at most 3,000 files; a UI-only prefix could hide a server
        # path, so the event's total count decides.
        self.assertEqual(lanes(TEMPLATE, changed_files=2999)[1], "focused")
        for count in (3000, 3001, "3000", "", "abc", "unknown", -1):
            with self.subTest(count=count):
                self.assertEqual(
                    lanes(TEMPLATE, changed_files=count), (True, "full", ("cya",), True)
                )
        # A missing count is unsafe too: the classifier itself never assumes a complete list.
        for decision in (
            ci_lanes.classify([TEMPLATE]),
            ci_lanes.classify([TEMPLATE], changed_files=None),
            ci_lanes.classify([TEMPLATE], changed_files=True),
        ):
            self.assertEqual(decision["django-mode"], "full")
            self.assertTrue(decision["run-browser-smoke"])
        with redirect_stdout(io.StringIO()):
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "out"
                sys.stdin, original = io.StringIO(TEMPLATE + "\n"), sys.stdin
                try:
                    ci_lanes.main(["--github-output", str(target)])  # no --changed-files
                finally:
                    sys.stdin = original
                self.assertIn("django-mode=full", target.read_text().splitlines())
        self.assertTrue(browser_smoke(TEMPLATE, changed_files=3000))

    def test_output_never_carries_text_from_a_path(self):
        hostile = "cya/inspections/templates/$(touch x)\nrun-django=false.html"
        lines = ci_lanes.output_lines(classify([hostile, "cya/x/templates/`id`.js"]))
        allowed = {label for labels in CONTRACT.ui_tests.values() for label in labels} | {"cya"}
        allowed |= set(INVENTORY_RUN_LABELS)
        for line in lines:
            key, _, value = line.partition("=")
            self.assertIn(
                key,
                (
                    "run-django",
                    "django-mode",
                    "django-labels",
                    "django-exclude-tags",
                    "django-shard-count",
                    "django-shards",
                    "django-lanes",
                    "django-scoped",
                    "run-client-scripts",
                    "run-browser-smoke",
                ),
            )
            if key == "django-labels":
                self.assertTrue(set(value.split()) <= allowed, value)
            elif key == "django-exclude-tags":
                self.assertIn(value, ("", ci_lanes.MIGRATION_TAG))
            elif key == "django-shard-count":
                self.assertIn(value, ("1", str(ci_lanes.DJANGO_SHARDS)))
            elif key == "django-lanes":
                self.assertTrue(set(value.split()) <= set(CONTRACT.modules), value)
            elif key == "django-scoped":
                for job in json.loads(value):
                    self.assertIn(job["module"], CONTRACT.modules)
            elif key == "django-shards":
                self.assertRegex(value, r"^\[[1-9][0-9]*(?:,[1-9][0-9]*)*\]$")
            else:
                self.assertIn(value, ("true", "false", "full", "focused", "none"))

    def test_each_selected_lane_also_runs_its_module_alone(self):
        def jobs(*paths):
            return [
                (job["module"], job["shard"], job["count"])
                for job in ci_lanes.scoped_jobs(classify(list(paths)))
            ]

        inventory = [("inventory", 1, 1)]
        vehicle = [("vehicle_checks", shard, 4) for shard in range(1, 5)]
        self.assertEqual(jobs("cya/inventory/models.py"), inventory)
        self.assertEqual(jobs("cya/checks/models.py"), vehicle)
        self.assertCountEqual(
            jobs("cya/checks/models.py", "cya/inventory/models.py"), inventory + vehicle
        )
        maintenance = [("vehicle_maintenance", 1, 1), ("equipment_maintenance", 1, 1)]
        self.assertEqual(jobs("cya/vehicle_maintenance/facade.py"), maintenance[:1])
        self.assertEqual(jobs("cya/equipment_maintenance/facade.py"), maintenance[1:])
        purchasing = [("purchasing", 1, 1)]
        self.assertEqual(jobs("cya/purchasing/models.py"), purchasing)
        # A full run covers code every module uses, so it runs each alone.
        for path in ("cya/core/models.py", "cya/stored_files/models.py", "cya/testing/runner.py"):
            with self.subTest(path=path):
                self.assertCountEqual(jobs(path), inventory + vehicle + maintenance + purchasing)
        # No Django job, or only a template's focused tests: nothing to repeat.
        self.assertEqual(jobs("README.md"), [])
        self.assertEqual(jobs(TEMPLATE), [])

    def test_main_writes_github_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out"
            sys.stdin, original = io.StringIO(TEMPLATE + "\n"), sys.stdin
            try:
                with redirect_stdout(io.StringIO()):
                    ci_lanes.main(["--changed-files", "1", "--github-output", str(target)])
            finally:
                sys.stdin = original
            written = target.read_text().splitlines()
        self.assertIn("django-mode=focused", written)
        self.assertIn("run-browser-smoke=true", written)

    def test_a_non_pull_request_event_runs_both_lanes_in_full(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out"
            with redirect_stdout(io.StringIO()):
                ci_lanes.main(["--all", "--github-output", str(target)])
            written = target.read_text().splitlines()
        shards = ",".join(str(index) for index in range(1, ci_lanes.DJANGO_SHARDS + 1))
        for line in (
            "run-django=true",
            "django-mode=full",
            "django-labels=cya",
            "django-exclude-tags=",
            f"django-shard-count={ci_lanes.DJANGO_SHARDS}",
            f"django-shards=[{shards}]",
            "django-lanes=",
            "run-client-scripts=true",
            "run-browser-smoke=true",
        ):
            self.assertIn(line, written)


INVENTORY_CODE = "cya/inventory/receiving.py"
INVENTORY_MIGRATION = "cya/inventory/migrations/0099_example.py"
INVENTORY_TEMPLATE = "cya/inventory/templates/inventory/receipt.html"

EXPECTED_INVENTORY_LABELS = frozenset(
    {
        "cya.inventory",
        "cya.tests.test_audit_integrity_db",
        "cya.tests.test_audit_schema",
        "cya.tests.test_cross_organization_isolation",
        # Their assets are also in Inventory (AC-77, issue #845).
        "cya.maintenance.tests.equipment_scenarios",
        "cya.maintenance.tests.test_asset_check_migration",
        "cya.maintenance.tests.test_asset_obligation_migration",
        "cya.maintenance.tests.test_asset_problem_migration",
        "cya.maintenance.tests.test_check_alert_migration",
        "cya.maintenance.tests.test_check_schedule_zone_migration",
        "cya.tests.test_slot_name_migration",
        "cya.tests.test_later_reset",
        "cya.tests.test_module_installation_contract",
        "cya.tests.test_scoped_install",
        "cya.tests.test_shell",
        "cya.routing.tests",
        "cya.routing.test_modules",
        "cya.view_as.test_routes",
        "cya.authorization.test_custom_role_module",
        "cya.authorization.test_custom_roles",
        "cya.routing.test_module_console",
        "tests.test_contract_manifest",
        "tests.test_audit_enforcement",
        "tests.test_audit_grants",
    }
)


class InventoryLaneTests(unittest.TestCase):
    """The inventory lane stays pinned and runs for inventory-only changes (issues #19, #692)."""

    def test_inventory_manifest_labels_match_the_existing_lane(self):
        manifest = load_manifest(
            ROOT / "cya/inventory/manifest.py", root=ROOT, module_keys=MODULE_KEYS
        )
        labels = set(
            (
                *manifest["tests"],
                *manifest["core_tests"],
                *manifest["integration_tests"],
                *CONTRACT_TESTS,
            )
        )
        self.assertEqual(labels, EXPECTED_INVENTORY_LABELS)
        self.assertEqual(set(INVENTORY_LABELS), EXPECTED_INVENTORY_LABELS)

    TAG = (ci_lanes.MIGRATION_TAG,)

    def test_an_inventory_only_change_runs_the_inventory_lane(self):
        for paths in (
            (INVENTORY_CODE,),
            ("cya/inventory/tests/test_receiving.py",),
            ("cya/inventory/urls.py", "cya/inventory/registry.py", INVENTORY_CODE),
            # Neutral paths, inventory documentation included, do not leave the lane.
            (INVENTORY_CODE, "docs/inventory-receiving.md", "README.md"),
            (INVENTORY_CODE, ".github/ISSUE_TEMPLATE/config.yml"),
        ):
            with self.subTest(paths=paths):
                decision = classify(list(paths))
                self.assertEqual(decision["django-mode"], "focused")
                self.assertEqual(decision["django-labels"], INVENTORY_RUN_LABELS)
                self.assertEqual(decision["django-lanes"], ("inventory",))
                self.assertEqual(decision["django-exclude-tags"], self.TAG)
                self.assertEqual(decision["django-shard-count"], 1)
                self.assertFalse(decision["run-client-scripts"])
                self.assertFalse(decision["run-browser-smoke"])
                self.assertIn("inventory lane", decision["reason"])

    def test_the_lane_runs_the_issue_s_labels(self):
        self.assertEqual(set(INVENTORY_LABELS), EXPECTED_INVENTORY_LABELS)
        self.assertEqual(len(INVENTORY_LABELS), len(set(INVENTORY_LABELS)))

    def test_an_inventory_migration_runs_the_lane_with_the_migration_tests(self):
        for paths in ((INVENTORY_MIGRATION,), (INVENTORY_MIGRATION, INVENTORY_CODE)):
            with self.subTest(paths=paths):
                decision = classify(list(paths))
                self.assertEqual(decision["django-mode"], "focused")
                self.assertEqual(decision["django-labels"], INVENTORY_RUN_LABELS)
                self.assertEqual(decision["django-exclude-tags"], ())
                self.assertEqual(decision["django-shard-count"], 1)

    def test_the_lane_reaches_every_tagged_test_when_migrations_change(self):
        # With a migration input the lane runs the tagged tests inside its labels; every tagged
        # module must be one of them, as it would be in a full run.
        tagged = _tagged_modules()
        self.assertIn("cya/tests/test_audit_integrity_db.py", tagged)
        for module in tagged:
            with self.subTest(module=module):
                self.assertTrue(any(_label_covers(label, module) for label in INVENTORY_RUN_LABELS))

    def test_inventory_with_a_core_path_runs_the_full_suite(self):
        for other in (
            "cya/routing/modules.py",
            "cya/shell/views.py",
            "cya/urls.py",
            "tools/audit_enforcement.py",
            "docs/deployment-runbook.md",  # read by a server test
            "docs/privacy-commitments.md",  # read by a server test
        ):
            with self.subTest(other=other):
                decision = classify([INVENTORY_CODE, other])
                self.assertEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-labels"], ("cya",))
        self.assertEqual(
            classify([INVENTORY_MIGRATION, "cya/core/models.py"])["django-exclude-tags"],
            (),
        )
        self.assertEqual(lanes(".github/workflows/checks.yml", INVENTORY_CODE)[1], "full")
        self.assertEqual(lanes("Dockerfile", INVENTORY_CODE)[1], "full")

    def test_inventory_with_the_contracts_document_runs_the_lane_with_its_readers(self):
        for paths in (
            (INVENTORY_MIGRATION, "docs/data-model-contracts.md"),
            (INVENTORY_CODE, "docs/data-model-contracts.md", "docs/inventory-receiving.md"),
            ("cya/inventory/tests/scan_script_harness.js", "docs/data-model-contracts.md"),
        ):
            with self.subTest(paths=paths):
                decision = classify(list(paths))
                self.assertEqual(decision["django-mode"], "focused")
                self.assertEqual(
                    decision["django-labels"],
                    INVENTORY_LABELS if "harness" in paths[0] else INVENTORY_RUN_LABELS,
                )
        self.assertEqual(
            excluded(INVENTORY_CODE, "docs/data-model-contracts.md"), (ci_lanes.MIGRATION_TAG,)
        )
        self.assertEqual(excluded(INVENTORY_MIGRATION, "docs/data-model-contracts.md"), ())

    def test_every_reader_of_an_inventory_document_is_in_the_lane(self):
        literal = re.compile(r'["\'](docs/[^"\']+\.md)["\']')
        joined = re.compile(r'"docs"\s*/\s*"([^"/]+\.md)"')
        sources = [
            *ROOT.glob("cya/**/tests/*.py"),
            *ROOT.glob("cya/**/test_*.py"),
            *ROOT.glob("tests/**/*.py"),
        ]
        readers = {}
        for source in sources:
            text = source.read_text(encoding="utf-8")
            read = set(literal.findall(text)) | {f"docs/{n}" for n in joined.findall(text)}
            for document in read & INVENTORY_DOCUMENTS:
                readers.setdefault(document, set()).add(source.relative_to(ROOT).as_posix())
        self.assertEqual(set(readers), set(INVENTORY_DOCUMENTS))  # the scan finds them
        self.assertIn("tests/test_contract_manifest.py", readers["docs/data-model-contracts.md"])
        for document, modules in readers.items():
            for module in modules:
                with self.subTest(document=document, module=module):
                    self.assertTrue(any(_label_covers(label, module) for label in INVENTORY_LABELS))

    def test_the_contracts_document_without_inventory_keeps_today_s_rule(self):
        for paths in (
            ("docs/data-model-contracts.md",),
            ("docs/data-model-contracts.md", "docs/inventory-receiving.md"),
            ("docs/data-model-contracts.md", INVENTORY_CODE, "cya/core/models.py"),
            ("docs/data-model-contracts.md", INVENTORY_CODE, "docs/deployment-runbook.md"),
        ):
            with self.subTest(paths=paths):
                decision = classify(list(paths))
                self.assertEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-labels"], ("cya",))
        # Other server documents never join the lane.
        for document in ci_lanes.SERVER_DOCUMENTS - INVENTORY_DOCUMENTS:
            with self.subTest(document=document):
                self.assertEqual(lanes(INVENTORY_CODE, document)[1], "full")

    def test_an_inventory_and_an_ambulance_checks_template_run_both_template_suites(self):
        decision = classify([INVENTORY_TEMPLATE, TEMPLATE])
        self.assertEqual(decision["django-mode"], "focused")
        self.assertTrue(set(INVENTORY_LABELS) <= set(decision["django-labels"]))
        self.assertIn("cya.seals", decision["django-labels"])  # the inspections focused suite
        self.assertTrue(decision["run-browser-smoke"])
        self.assertFalse(decision["run-client-scripts"])

    def test_inventory_templates_follow_the_ui_rules_with_the_lane_labels(self):
        decision = classify([INVENTORY_TEMPLATE])
        self.assertEqual(decision["django-mode"], "focused")
        # A template is not code that Ambulance checks tests import: no provider labels join.
        self.assertEqual(decision["django-labels"], INVENTORY_LABELS)
        self.assertEqual(decision["django-exclude-tags"], self.TAG)
        self.assertTrue(decision["run-browser-smoke"])
        self.assertFalse(decision["run-client-scripts"])
        # A client script or static file without a harness or browser route has no focused
        # coverage and runs every lane, as for any app.
        for path in (
            "cya/inventory/templates/inventory/scan.js",
            "cya/inventory/static/inventory/new.css",
        ):
            with self.subTest(path=path):
                decision = classify([path, INVENTORY_CODE])
                self.assertEqual(decision["django-mode"], "full")
                self.assertTrue(decision["run-client-scripts"])
                self.assertTrue(decision["run-browser-smoke"])
                self.assertEqual(decision["django-exclude-tags"], ())

    def test_a_non_python_inventory_path_outside_templates_fails_closed(self):
        for path in ("cya/inventory/fixtures/data.json", "cya/inventory/migrations/sql/x.sql"):
            with self.subTest(path=path):
                self.assertEqual(lanes(path, INVENTORY_CODE), (True, "full", ("cya",), True))

    def test_inventory_documentation_alone_is_documentation_only(self):
        self.assertEqual(
            lanes("docs/inventory-receiving.md", "docs/inventory-counts.md"),
            (False, "none", (), False),
        )
        self.assertEqual(classify(["docs/inventory-receiving.md"])["reason"], "documentation only")

    def test_an_inventory_harness_alone_runs_only_client_scripts(self):
        self.assertEqual(
            lanes("cya/inventory/tests/scan_script_harness.js"), (False, "none", (), True)
        )

    def test_a_renamed_file_leaving_or_entering_inventory_runs_the_full_suite(self):
        # The workflow passes both names of a rename.
        self.assertEqual(lanes("cya/shell/templates/shell/old.html", INVENTORY_TEMPLATE)[1], "full")
        both = classify(["cya/kits/stock.py", "cya/inventory/stock.py"])
        self.assertEqual(set(both["django-lanes"]), {"vehicle_checks", "inventory"})

    def test_the_lane_output_is_the_classifier_s_constants(self):
        lines = ci_lanes.output_lines(classify([INVENTORY_CODE]))
        self.assertIn("django-mode=focused", lines)
        self.assertIn(f"django-labels={' '.join(INVENTORY_RUN_LABELS)}", lines)
        self.assertIn("django-lanes=inventory", lines)
        self.assertIn(f"django-exclude-tags={ci_lanes.MIGRATION_TAG}", lines)
        self.assertIn("django-shards=[1]", lines)

    def test_a_non_pull_request_event_still_runs_the_full_suite(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out"
            sys.stdin, original = io.StringIO(INVENTORY_CODE + "\n"), sys.stdin
            try:
                with redirect_stdout(io.StringIO()):
                    ci_lanes.main(["--all", "--github-output", str(target)])
            finally:
                sys.stdin = original
            written = target.read_text().splitlines()
        self.assertIn("django-mode=full", written)
        self.assertIn("django-labels=cya", written)
        self.assertIn("django-exclude-tags=", written)

    def test_the_lane_runs_every_audit_helper_test_of_the_table_lists(self):
        # tests/ modules that read tools/audit_enforcement.py's table lists, which collect
        # cya/inventory/registry.py, run in the lane's own Django job (no workflow change).
        readers = {
            f"tests.{path.stem}"
            for path in (ROOT / "tests").glob("test_*.py")
            if re.search(
                r"from tools\.audit_enforcement import[^)]*\b(?:APPEND_ONLY|MUTABLE|VERSIONED)\b",
                path.read_text(encoding="utf-8"),
            )
        }
        self.assertIn("tests.test_contract_manifest", readers)
        self.assertLessEqual(readers, set(INVENTORY_LABELS))

    def test_no_template_outside_inventory_uses_an_inventory_template(self):
        # Otherwise an inventory-only template change would skip that page's own tests.
        reference = re.compile(r'\{%\s*(?:include|extends)\s+"inventory/[^" ]+"')
        for template in sorted(ROOT.glob("cya/*/templates/**/*")):
            app = template.relative_to(ROOT).parts[1]
            if template.is_file() and app != "inventory":
                with self.subTest(template=str(template.relative_to(ROOT))):
                    self.assertIsNone(reference.search(template.read_text(encoding="utf-8")))


def excluded(*paths, **kwargs):
    return classify(list(paths), **kwargs)["django-exclude-tags"]


class MigrationRoutingTests(unittest.TestCase):
    """Issue #158 item 4, option 2: when a full PR run may leave out the migration tests."""

    TAG = (ci_lanes.MIGRATION_TAG,)

    def test_a_server_change_without_migration_inputs_excludes_the_tagged_tests(self):
        for path in (
            "cya/routing/modules.py",
            "cya/shell/views.py",
            "tests/test_audit_grants.py",
            "tools/validate_scenarios.py",
            "docs/data-model-contracts.md",
            "tools/browser_smoke.mjs",
            "cya/shell/templates/shell/base.html",
        ):
            with self.subTest(path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-exclude-tags"], self.TAG)

    def test_a_pr_changing_migrations_runs_the_tagged_tests(self):
        for path in (
            "cya/deficiencies/migrations/0019_example.py",
            "cya/newapp/migrations/0001_initial.py",
            "cya/billing2/migrations/0001_initial.py",  # digits in the app name (PR #232 review)
            "cya/_private/migrations/0001_initial.py",
            "cya/Reports/migrations/0001_initial.py",
            "cya/fleet/vehicles/migrations/0001_initial.py",  # a nested app
            "cya/obligations/migrations/__init__.py",
            "cya/core/migrations/sql/trigger.sql",  # not Python: also unclassified, all lanes
        ):
            with self.subTest(path):
                decision = classify([path, "cya/routing/modules.py"])
                self.assertEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-exclude-tags"], ())

    def test_a_module_migration_runs_its_lane_with_the_tagged_tests(self):
        decision = classify(["cya/deficiencies/migrations/0019_example.py"])
        self.assertEqual(decision["django-mode"], "focused")
        self.assertEqual(decision["django-lanes"], ("vehicle_checks",))
        self.assertEqual(decision["django-exclude-tags"], ())

    def test_a_non_integral_or_malformed_count_runs_everything(self):
        for count in (
            1.5,
            2999.9,
            0.5,
            float("nan"),
            float("inf"),
            -1,
            "1.5",
            "1e2",
            "٣",
            " ",
            [],
            {},
            "9" * 5000,
        ):
            with self.subTest(count=count):
                decision = ci_lanes.classify([TEMPLATE], changed_files=count)
                self.assertEqual(decision["django-mode"], "full")
                self.assertIn("changed-file count", decision["reason"])
        for count in (1, 2999, "7", " 7 "):
            with self.subTest(count=count):
                self.assertEqual(
                    ci_lanes.classify([TEMPLATE], changed_files=count)["django-mode"], "focused"
                )
        self.assertIsNone(ci_lanes.parse_count(1.0))
        self.assertIsNone(ci_lanes.parse_count(True))
        self.assertEqual(ci_lanes.parse_count(12), 12)

    # Neither module's migrations depend on the other's since issue #720, and Inventory has no
    # migration test of its own, so the test declares both.
    @mock.patch.dict(ci_lanes.MODULE_INSTALL_APPS, {"inventory": ("cya_checks",)})
    @mock.patch.object(
        ci_lanes.Contract,
        "migration_labels",
        lambda _self, key: ("cya.inventory.tests.test_ledger",) if key == "inventory" else (),
    )
    def test_a_migration_another_module_depends_on_adds_its_declared_migration_tests(self):
        decision = classify(["cya/checks/migrations/0099_example.py"])
        self.assertEqual(decision["django-lanes"], ("vehicle_checks",))
        migration = set(CONTRACT.migration_labels("inventory"))
        self.assertTrue(migration)  # Inventory's own migration tests
        self.assertTrue(migration <= set(decision["django-labels"]))
        self.assertNotIn("cya.inventory", decision["django-labels"])
        self.assertEqual(decision["django-exclude-tags"], ())
        # An Ambulance-checks app Inventory's migrations do not depend on selects nothing extra.
        unrelated = classify(["cya/attention/migrations/0099_example.py"])
        self.assertFalse(migration & set(unrelated["django-labels"]))
        self.assertEqual(unrelated["django-lanes"], ("vehicle_checks",))
        self.assertEqual(CONTRACT.dependent_modules("vehicle_checks", "cya_attention"), ())
        self.assertEqual(CONTRACT.dependent_modules("vehicle_checks", "cya_checks"), ("inventory",))
        self.assertEqual(CONTRACT.dependent_modules("vehicle_checks", "cya_inventory"), ())
        # The reverse: an Inventory migration needs no Ambulance checks lane.
        reverse = classify(["cya/inventory/migrations/0099_example.py"])
        self.assertEqual(reverse["django-lanes"], ("inventory",))

    def test_no_module_migration_selects_the_other_modules_migration_tests(self):
        for path, other in (
            ("cya/checks/migrations/0099_example.py", "inventory"),
            ("cya/inventory/migrations/0099_example.py", "vehicle_checks"),
        ):
            with self.subTest(path=path):
                app = f"cya_{path.split('/')[1]}"
                owner = classify([path])["django-lanes"][0]
                self.assertEqual(CONTRACT.dependent_modules(owner, app), ())
                self.assertNotIn(other, classify([path])["django-lanes"])

    def test_the_links_between_modules_and_the_shared_records_run_the_full_suite(self):
        for path in ("cya/module_links/migrations/0099_x.py", "cya/stored_files/models.py"):
            with self.subTest(path=path):
                self.assertEqual(classify([path])["django-mode"], "full")

    def test_paths_that_are_not_in_a_migrations_package_do_not_match(self):
        for path in (
            "cya/migrations.py",
            "cya/deficiencies/migration_helpers.py",
            "cya/deficiencies/tests/test_migrations_note.py",
            "cya/2bad/migrations/0001_x.py",  # not a Python package name
            "other/app/migrations/0001_x.py",
            "cya/deficiencies/migrations/",
        ):
            with self.subTest(path):
                self.assertIsNone(ci_lanes.MIGRATION_PATH.match(path))

    def test_every_migrations_package_in_the_repository_matches(self):
        packages = sorted(ROOT.glob("cya/**/migrations/__init__.py"))
        self.assertTrue(packages)
        for package in packages:
            for path in package.parent.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    relative = path.relative_to(ROOT).as_posix()
                    with self.subTest(relative):
                        self.assertTrue(ci_lanes.MIGRATION_PATH.match(relative))

    def test_migration_imports_tests_and_tooling_run_the_tagged_tests(self):
        paths = sorted(ci_lanes.MIGRATION_IMPORTS | CONTRACT.migration_inputs) + [
            "cya/testing/runner.py",
            "cya/testing/sharding.py",
            "cya/settings.py",
            "cya/core/db.py",
            "manage.py",
            "pyproject.toml",
            "requirements/base.txt",
            "tools/migration_test_tags.py",
            "tools/tests/test_migration_test_tags.py",
            "tools/ci_lanes.py",
            "tools/tests/test_ci_lanes.py",
        ]
        for path in paths:
            with self.subTest(path):
                self.assertEqual(excluded(path), ())

    def test_a_rename_or_deletion_of_a_migration_input_runs_the_tagged_tests(self):
        # The workflow passes both names of a rename, and a deleted file's path.
        self.assertEqual(
            excluded("cya/tests/test_audit_integrity_db.py", "cya/tests/x.py"),
            (),
        )
        self.assertEqual(excluded("cya/kits/migrations/0002_old.py"), ())

    def test_every_fail_closed_route_runs_the_tagged_tests(self):
        self.assertEqual(excluded(query_failed=True), ())
        self.assertEqual(excluded(), ())
        self.assertEqual(excluded("cya/x.py", changed_files=3000), ())
        self.assertEqual(excluded("cya/x.py", changed_files="unknown"), ())
        self.assertEqual(excluded(".github/workflows/checks.yml"), ())
        self.assertEqual(excluded("Dockerfile", "cya/x.py"), ())
        self.assertEqual(excluded("cya/shell/templates/shell/unknown.dat"), ())

    def test_a_non_full_run_never_excludes_and_uses_one_job(self):
        for paths in ((TEMPLATE,), (SCRIPT,), ("README.md",), (sorted(CONTRACT.browser_css)[0],)):
            with self.subTest(paths):
                decision = classify(list(paths))
                self.assertNotEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-exclude-tags"], ())
                self.assertEqual(decision["django-shard-count"], 1)

    def test_full_runs_are_sharded_and_list_every_shard(self):
        self.assertGreaterEqual(ci_lanes.DJANGO_SHARDS, 1)
        for paths in (("cya/x.py",), ("cya/core/migrations/0002_x.py",)):
            lines = ci_lanes.output_lines(classify(list(paths)))
            count = ci_lanes.DJANGO_SHARDS
            self.assertIn(f"django-shard-count={count}", lines)
            shards = next(line for line in lines if line.startswith("django-shards="))
            self.assertEqual(json.loads(shards.partition("=")[2]), list(range(1, count + 1)))

    def test_main_reports_the_exclusion(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out"
            sys.stdin, original = io.StringIO("cya/deficiencies/commands.py\n"), sys.stdin
            try:
                with redirect_stdout(io.StringIO()) as printed:
                    ci_lanes.main(["--changed-files", "1", "--github-output", str(target)])
            finally:
                sys.stdin = original
            written = target.read_text().splitlines()
        self.assertIn(f"django-exclude-tags={ci_lanes.MIGRATION_TAG}", written)
        self.assertIn("tests excluded", printed.getvalue())


def _module_path(name):
    """The repository file for a dotted cya module name, or None."""
    if not name or not name.startswith("cya"):
        return None
    base = ROOT.joinpath(*name.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate.relative_to(ROOT).as_posix()
    return None


def _imported_files(path):
    """Repository files that a module imports by absolute or relative cya name."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    package = ".".join(Path(path).with_suffix("").parts[:-1])
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1])
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            names = [module] + [f"{module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            resolved = _module_path(name)
            if resolved:
                found.add(resolved)
    return found


def _is_test_support(path):
    return "/tests/" in path or path.startswith("cya/testing/")


def _tagged_modules():
    """Test modules with a class tagged migration_rollback."""
    marker = f'@tag("{ci_lanes.MIGRATION_TAG}")'
    return {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.glob("cya/**/tests/**/test_*.py")
        if marker in path.read_text(encoding="utf-8")
    }


def _label_covers(label, module):
    prefix = label.replace(".", "/")
    return module == f"{prefix}.py" or module.startswith(f"{prefix}/")


class MigrationInputMapTests(unittest.TestCase):
    """The migration-input lists stay true to the repository (issue #158)."""

    def tagged_modules(self):
        return _tagged_modules()

    def test_every_tagged_module_is_a_migration_input(self):
        tagged = self.tagged_modules()
        self.assertIn("cya/tests/test_audit_integrity_db.py", tagged)  # the scan finds them
        self.assertLessEqual(tagged, CONTRACT.migration_inputs)

    def test_test_support_imported_by_tagged_modules_is_a_migration_input(self):
        pending = sorted(self.tagged_modules())
        seen = set()
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            pending.extend(p for p in _imported_files(path) if _is_test_support(p))
        # cya/testing/ is covered by MIGRATION_TOOLING; package __init__ modules hold no tests.
        support = {
            p for p in seen if not p.startswith("cya/testing/") and not p.endswith("/__init__.py")
        }
        self.assertIn("cya/tests/test_audit_integrity_db.py", support)
        self.assertEqual(support, set(CONTRACT.migration_inputs))

    def test_every_application_module_a_migration_imports_is_listed(self):
        imported = set()
        for migration in ROOT.glob("cya/*/migrations/*.py"):
            for path in _imported_files(migration.relative_to(ROOT).as_posix()):
                if not ci_lanes.MIGRATION_PATH.match(path):
                    imported.add(path)
        # Package __init__ modules run on import but hold no migration logic here.
        imported = {path for path in imported if not path.endswith("/__init__.py")}
        self.assertIn("cya/accounts/fields.py", imported)
        self.assertEqual(imported, set(ci_lanes.MIGRATION_IMPORTS))

    def test_every_listed_input_exists(self):
        for path in ci_lanes.MIGRATION_IMPORTS | CONTRACT.migration_inputs:
            with self.subTest(path):
                self.assertTrue((ROOT / path).is_file())

    def test_no_focused_label_contains_a_tagged_module(self):
        # Focused runs never pass --exclude-tag, so they must not reach a tagged test.
        for labels in CONTRACT.ui_tests.values():
            for label in labels:
                prefix = label.replace(".", "/")
                for module in self.tagged_modules():
                    with self.subTest(label=label, module=module):
                        self.assertFalse(
                            module == f"{prefix}.py" or module.startswith(f"{prefix}/")
                        )


class CoverageMapTests(unittest.TestCase):
    """The focused map stays true to the repository it routes."""

    def test_every_label_names_an_existing_package_or_module(self):
        for labels in (*CONTRACT.ui_tests.values(), INVENTORY_LABELS):
            for label in labels:
                path = ROOT.joinpath(*label.split("."))
                with self.subTest(label):
                    self.assertTrue(
                        path.is_dir() or path.with_suffix(".py").is_file(), f"{label} missing"
                    )

    def test_an_app_including_another_apps_templates_is_in_that_apps_focused_tests(self):
        reference = re.compile(r'\{%\s*(?:include|extends)\s+"([a-z_]+/[^" ]+)"')
        for template in sorted(ROOT.glob("cya/*/templates/**/*")):
            if not template.is_file():
                continue
            app = template.relative_to(ROOT).parts[1]
            for used_path in set(reference.findall(template.read_text(encoding="utf-8"))):
                used = used_path.split("/", 1)[0]
                if used_path in {
                    "shell/base.html",
                    "shell/save_state.html",
                    "shell/empty_state.html",
                    "shell/brand_mark.html",
                    "shell/reorder.js",
                    "shell/command_flow.js",
                }:
                    source_path = f"cya/shell/templates/{used_path}"
                    with self.subTest(template=str(template.relative_to(ROOT)), uses=used_path):
                        self.assertEqual(classify([source_path])["django-mode"], "full")
                    continue
                if used == app or used not in CONTRACT.ui_tests:
                    continue  # a change to an app without a focused set runs the full suite
                with self.subTest(template=str(template.relative_to(ROOT)), uses=used):
                    self.assertIn(f"cya.{app}", CONTRACT.ui_tests[used])

    def test_every_document_a_test_reads_is_a_server_input(self):
        # "docs" / "name.md" path joins or "docs/name.md" strings in test code.
        joined = re.compile(r'"docs"\s*/\s*"([^"/]+\.md)"')
        literal = re.compile(r'["\'](docs/[^"\']+\.md)["\']')
        sources = [
            *ROOT.glob("cya/**/tests/*.py"),
            *ROOT.glob("cya/tests/*.py"),
            *ROOT.glob("tests/**/*.py"),
        ]
        read = set()
        for source in sources:
            text = source.read_text(encoding="utf-8")
            read.update(f"docs/{name}" for name in joined.findall(text))
            read.update(literal.findall(text))
        self.assertIn("docs/deployment-runbook.md", read)  # the scan finds what it should
        self.assertLessEqual(read, ci_lanes.SERVER_DOCUMENTS)

    def test_every_harness_is_routed_to_the_client_script_lane(self):
        harnesses = sorted(ROOT.glob("cya/*/tests/*_harness.js"))
        self.assertTrue(harnesses)
        for harness in harnesses:
            with self.subTest(harness.name):
                self.assertTrue(ci_lanes.HARNESS_PATH.match(harness.relative_to(ROOT).as_posix()))

    def test_each_script_route_has_an_existing_harness_that_reads_its_source(self):
        for source_name, harness_name in CONTRACT.script_harnesses.items():
            source = ROOT / source_name
            harness = ROOT / harness_name
            with self.subTest(source=source_name):
                self.assertTrue(source.is_file())
                self.assertTrue(harness.is_file())
                self.assertIn(source.name, harness.read_text(encoding="utf-8"))

    def test_each_browser_script_exists_and_is_read_by_a_browser_smoke(self):
        sources = [
            (ROOT / smoke).read_text(encoding="utf-8") for smoke in ci_lanes.BROWSER_TEST_PATHS
        ]
        for script_path in CONTRACT.browser_scripts:
            with self.subTest(script_path=script_path):
                self.assertTrue((ROOT / script_path).is_file())
                self.assertTrue(any(script_path in source for source in sources))

    def test_each_browser_css_path_exists_and_is_read_by_the_browser_smoke(self):
        # Any registered browser smoke may read a CSS file; at least one must.
        sources = [
            (ROOT / smoke).read_text(encoding="utf-8") for smoke in ci_lanes.BROWSER_TEST_PATHS
        ]
        for css_path in CONTRACT.browser_css:
            with self.subTest(css_path=css_path):
                self.assertTrue((ROOT / css_path).is_file())
                self.assertTrue(any(css_path in source for source in sources))
                css = (ROOT / css_path).read_text(encoding="utf-8")
                for django_delimiter in ("{%", "{{", "{#"):
                    with self.subTest(css_path=css_path, delimiter=django_delimiter):
                        self.assertNotIn(django_delimiter, css)


class ModuleTestCoverageTests(unittest.TestCase):
    """Every test package belongs to a focused, contract, core, or full-suite lane."""

    def test_vehicle_checks_manifest_selects_its_real_test_package(self):
        manifest = load_manifest(
            ROOT / "cya/vehicle_checks/manifest.py", root=ROOT, module_keys=MODULE_KEYS
        )
        apps = {f"cya.{app.removeprefix('cya_')}" for app in MODULE_APP_ROOTS["vehicle_checks"]}
        self.assertEqual(set(manifest["tests"]), {*apps, "cya.vehicle_checks.tests"})
        self.assertEqual(
            set(manifest["ui"]["focused"]), {"attention", "inspections", "operations", "seals"}
        )

    def test_every_test_module_is_covered_by_a_ci_lane(self):
        manifests = [
            load_manifest(path, root=ROOT, module_keys=MODULE_KEYS)
            for path in sorted((ROOT / "cya").glob("*/manifest.py"))
        ]
        labels = {
            *CONTRACT_TESTS,
            *CORE_LANE,
            *ci_lanes.FULL_LABELS,
            "tools.tests",  # the stack-neutral helper test step
        }
        for manifest in manifests:
            labels.update(manifest["tests"])
            labels.update(manifest["core_tests"])
            labels.update(manifest["integration_tests"])
            for focused in manifest["ui"]["focused"].values():
                labels.update(focused)
            labels.update(manifest["host_checks"]["serial"])

        test_files = (
            *ROOT.glob("cya/**/tests/test_*.py"),
            *ROOT.glob("tests/**/test_*.py"),
            *ROOT.glob("tools/tests/test_*.py"),
        )
        uncovered = []
        for path in test_files:
            relative = path.relative_to(ROOT).with_suffix("")
            module_path = ".".join(relative.parts)
            covered = any(
                module_path == label or module_path.startswith(label + ".") for label in labels
            )
            if not covered:
                uncovered.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(uncovered, [])

    def test_each_browser_test_path_exists_and_runs_in_the_browser_job(self):
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        browser_command = package["scripts"]["test:browser-smoke"]
        for path in ci_lanes.BROWSER_TEST_PATHS:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())
                self.assertIn(path, browser_command)


def _widget_manifest(name, **overrides):
    manifest = {
        "key": name,
        "paths": (f"cya/{name}/",),
        "tests": (f"cya.{name}.tests",),
        "core_tests": (),
        "integration_tests": (),
        "shards": 1,
        "documents": (),
        "ui": {"focused": {}, "harnesses": {}, "browser_scripts": (), "browser_css": ()},
        "install": (),
        "migration_test_inputs": (),
        "uses": {},
        "host_checks": {"serial": ()},
        "notes": (),
    }
    manifest.update(overrides)
    return "MANIFEST = " + repr(manifest) + "\n"


class SyntheticModuleLaneTests(unittest.TestCase):
    """Lanes come from manifests alone: a new module needs no classifier change (issue #725)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for label in (*CONTRACT_TESTS, "tests"):
            self.touch(Path(*label.split(".")).with_suffix(".py").as_posix())
        for key in ("widgets", "gadgets"):
            self.touch(f"cya/{key}/__init__.py")
            self.touch(f"cya/{key}/tests/__init__.py")
        self.write_manifest("widgets", shards=2, uses={"gadgets": ("cya.widgets.tests",)})
        self.write_manifest("gadgets")

    def touch(self, relative, text=""):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def write_manifest(self, name, **overrides):
        self.touch(f"cya/{name}/manifest.py", _widget_manifest(name, **overrides))

    def run_lanes(self, *paths, **kwargs):
        kwargs.setdefault("changed_files", len(paths))
        return ci_lanes.classify(list(paths), root=self.root, **kwargs)

    def test_a_new_module_gets_its_own_lane_without_a_classifier_change(self):
        decision = self.run_lanes("cya/widgets/models.py")
        self.assertEqual(decision["django-mode"], "focused")
        self.assertEqual(decision["django-lanes"], ("widgets",))
        self.assertEqual(decision["django-labels"][0], "cya.widgets.tests")
        self.assertTrue(set(CONTRACT_TESTS) <= set(decision["django-labels"]))
        self.assertNotIn("cya.gadgets.tests", decision["django-labels"])
        self.assertEqual(decision["django-shard-count"], 2)
        self.assertIn("widgets", decision["reason"])

    def test_a_single_module_change_never_runs_another_modules_tests(self):
        decision = self.run_lanes("cya/gadgets/models.py")
        self.assertEqual(decision["django-lanes"], ("gadgets",))
        self.assertNotIn("cya.widgets.tests", decision["django-labels"][:1])
        # Widgets declares that it uses gadgets: a gadgets change adds only the declared label.
        self.assertEqual(
            [label for label in decision["django-labels"] if label.startswith("cya.widgets")],
            ["cya.widgets.tests"],
        )
        self.assertEqual(decision["django-shard-count"], 1)

    def test_several_modules_run_the_union_with_the_largest_shard_count(self):
        decision = self.run_lanes("cya/gadgets/models.py", "cya/widgets/models.py")
        self.assertEqual(set(decision["django-lanes"]), {"gadgets", "widgets"})
        self.assertEqual(decision["django-shard-count"], 2)
        self.assertEqual(len(decision["django-labels"]), len(set(decision["django-labels"])))

    def test_a_changed_manifest_runs_the_full_suite(self):
        for key in ("widgets", "gadgets"):
            with self.subTest(key=key):
                decision = self.run_lanes(f"cya/{key}/manifest.py")
                self.assertEqual(decision["django-mode"], "full")

    def test_core_shared_and_unknown_paths_run_the_full_suite(self):
        for path in ("cya/routing/modules.py", "cya/shell/views.py", "cya/unknown_app/x.py"):
            with self.subTest(path=path):
                decision = self.run_lanes("cya/widgets/models.py", path)
                self.assertEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-lanes"], ())

    def test_an_unknown_module_path_kind_runs_every_lane(self):
        decision = self.run_lanes("cya/widgets/fixtures/data.json")
        self.assertEqual(decision["django-mode"], "full")
        self.assertTrue(decision["run-client-scripts"])
        self.assertTrue(decision["run-browser-smoke"])

    def test_a_module_migration_and_a_dependent_module(self):
        decision = self.run_lanes("cya/widgets/migrations/0001_initial.py")
        self.assertEqual(decision["django-exclude-tags"], ())
        self.assertEqual(decision["django-lanes"], ("widgets",))

    def test_module_documents_stay_in_the_lane_and_other_documents_do_not(self):
        self.write_manifest("widgets", documents=("docs/widgets.md",))
        self.touch("docs/widgets.md")
        self.touch("docs/data-model-contracts.md")
        decision = self.run_lanes("cya/widgets/models.py", "docs/widgets.md")
        self.assertEqual(decision["django-lanes"], ("widgets",))
        self.assertEqual(self.run_lanes("docs/widgets.md")["django-mode"], "none")
        self.assertEqual(self.run_lanes("README.md")["django-mode"], "none")

    def test_an_invalid_contract_runs_everything_with_a_reason(self):
        cases = {
            "syntax": lambda: self.touch("cya/widgets/manifest.py", "MANIFEST = {\n"),
            "call": lambda: self.touch("cya/widgets/manifest.py", "MANIFEST = dict()\n"),
            "unknown field": lambda: self.write_manifest("widgets", extra=()),
            "shards": lambda: self.write_manifest("widgets", shards=9),
            "bad label": lambda: self.write_manifest("widgets", tests=("cya.widgets.missing",)),
            "bad key": lambda: self.write_manifest("widgets", key="Bad-Key"),
            "reserved key": lambda: self.write_manifest("widgets", key="core"),
            "unknown provider": lambda: self.write_manifest("widgets", uses={"nobody": ()}),
            "foreign label": lambda: self.write_manifest(
                "widgets", uses={"gadgets": ("cya.gadgets.tests",)}
            ),
            "overlap": lambda: self.write_manifest(
                "widgets", paths=("cya/widgets/", "cya/gadgets/")
            ),
        }
        for name, break_it in cases.items():
            with self.subTest(name):
                self.setUp()
                break_it()
                decision = self.run_lanes("cya/gadgets/models.py")
                self.assertEqual(decision["django-mode"], "full")
                self.assertTrue(decision["run-client-scripts"])
                self.assertTrue(decision["run-browser-smoke"])
                self.assertIn("module contract invalid", decision["reason"])

    def test_no_manifest_at_all_is_an_invalid_contract(self):
        (self.root / "cya/widgets/manifest.py").unlink()
        (self.root / "cya/gadgets/manifest.py").unlink()
        self.assertIn("module contract invalid", self.run_lanes("cya/widgets/x.py")["reason"])

    def test_module_ui_declarations_route_without_a_classifier_change(self):
        self.touch("cya/widgets/templates/widgets/page.html")
        self.touch("cya/widgets/templates/widgets/page.js")
        self.touch("cya/widgets/tests/page_harness.js")
        self.touch("cya/widgets/templates/widgets/page.css")
        self.touch("cya/widgets/tests/test_pages.py")
        self.write_manifest(
            "widgets",
            ui={
                "focused": {"widgets": ("cya.widgets.tests.test_pages",)},
                "harnesses": {
                    "cya/widgets/templates/widgets/page.js": "cya/widgets/tests/page_harness.js"
                },
                "browser_scripts": (),
                "browser_css": ("cya/widgets/templates/widgets/page.css",),
            },
        )
        page = self.run_lanes("cya/widgets/templates/widgets/page.html")
        self.assertEqual(page["django-labels"], ("cya.widgets.tests.test_pages",))
        self.assertEqual(page["django-lanes"], ())
        self.assertTrue(page["run-browser-smoke"])
        script = self.run_lanes("cya/widgets/templates/widgets/page.js")
        self.assertTrue(script["run-client-scripts"])
        self.assertEqual(script["django-labels"], ("cya.widgets.tests.test_pages",))
        css = self.run_lanes("cya/widgets/templates/widgets/page.css")
        self.assertEqual((css["run-django"], css["run-browser-smoke"]), (False, True))
        harness = self.run_lanes("cya/widgets/tests/page_harness.js")
        self.assertEqual((harness["run-django"], harness["run-client-scripts"]), (False, True))

    def test_every_output_label_and_lane_is_a_validated_identifier(self):
        for paths in (
            ("cya/widgets/models.py",),
            ("cya/gadgets/models.py", "cya/widgets/models.py"),
            ("cya/widgets/migrations/0001_initial.py",),
        ):
            decision = self.run_lanes(*paths)
            for label in decision["django-labels"]:
                self.assertTrue(ci_lanes.valid_label(label, self.root), label)
            for lane in decision["django-lanes"]:
                self.assertRegex(lane, r"^[a-z][a-z0-9_]*$")
            self.assertIn(decision["django-shard-count"], range(1, ci_lanes.DJANGO_SHARDS + 1))

    def test_a_label_that_stopped_naming_a_package_fails_closed(self):
        (self.root / "cya/widgets/tests/__init__.py").unlink()
        decision = self.run_lanes("cya/widgets/models.py")
        self.assertEqual(decision["django-mode"], "full")

    def test_the_label_validator_accepts_the_real_roots_and_rejects_malformed_values(self):
        for label in ("cya", "tests", *CORE_LANE, *CONTRACT_TESTS, *ci_lanes.FULL_LABELS):
            self.assertTrue(ci_lanes.valid_label(label), label)
        for label in (
            "",
            ".",
            "cya.",
            ".cya",
            "cya..x",
            "cya x",
            "cya;id",
            "cya.$(id)",
            "cya/inventory",
            "/cya",
            "C:/cya",
            "other.module",
            "cya.nonexistent_package",
            None,
            7,
        ):
            self.assertFalse(ci_lanes.valid_label(label), label)

    def test_a_decision_with_an_unvalidated_value_is_replaced_by_the_full_run(self):
        decision = classify(["cya/inventory/receiving.py"])
        tampered = dict(decision, **{"django-labels": ("cya.inventory; rm -rf x",)})
        contract, _error = ci_lanes.load_contract()
        self.assertEqual(ci_lanes._validated(tampered, contract)["django-mode"], "full")
        tampered = dict(decision, **{"django-lanes": ("Bad Lane",)})
        self.assertEqual(ci_lanes._validated(tampered, contract)["django-mode"], "full")
        tampered = dict(decision, **{"django-shard-count": 9})
        self.assertEqual(ci_lanes._validated(tampered, contract)["django-mode"], "full")


class RepositoryLaneTests(unittest.TestCase):
    """The real repository: each module's changes stay in its own lane (issue #725)."""

    def test_an_ambulance_checks_only_change_runs_no_inventory_test_and_not_the_full_suite(self):
        for path in (
            "cya/checks/models.py",
            "cya/inspections/views.py",
            "cya/deficiencies/commands.py",
            "cya/vehicle_checks/registry.py",
            "cya/seals/tests/test_seals.py",
        ):
            with self.subTest(path=path):
                decision = classify([path])
                self.assertEqual(decision["django-mode"], "focused")
                self.assertEqual(decision["django-lanes"], ("vehicle_checks",))
                self.assertFalse(
                    [label for label in decision["django-labels"] if "inventory" in label],
                    decision["django-labels"],
                )
                self.assertEqual(decision["django-shard-count"], 4)

    def test_an_inventory_only_change_runs_no_label_from_the_thirteen_ambulance_apps(self):
        apps = {f"cya.{app.removeprefix('cya_')}" for app in MODULE_APP_ROOTS["vehicle_checks"]}
        for path in (
            "cya/inventory/receiving.py",
            "cya/inventory/tests/test_receiving.py",
            "cya/inventory/registry.py",
        ):
            with self.subTest(path=path):
                decision = classify([path])
                self.assertNotEqual(decision["django-mode"], "full")
                self.assertEqual(decision["django-lanes"], ("inventory",))
                self.assertFalse(
                    [label for label in decision["django-labels"] if label in apps],
                    decision["django-labels"],
                )

    def test_both_modules_in_one_change_run_the_union(self):
        decision = classify(["cya/checks/models.py", "cya/inventory/receiving.py"])
        self.assertEqual(set(decision["django-lanes"]), {"vehicle_checks", "inventory"})
        self.assertIn("cya.inventory", decision["django-labels"])
        self.assertIn("cya.checks", decision["django-labels"])
        self.assertEqual(decision["django-shard-count"], 4)

    def test_the_migration_graph_contract_runs_in_every_lane(self):
        label = "cya.tests.test_module_installation_contract"
        self.assertIn(label, ci_lanes.CONTRACT_TESTS)
        for paths in (
            ["cya/checks/migrations/0099_example.py"],
            ["cya/attention/migrations/0099_example.py"],
            ["cya/inventory/migrations/0099_example.py"],
            ["cya/checks/models.py"],
        ):
            with self.subTest(paths=paths):
                self.assertIn(label, classify(paths)["django-labels"])
        for key in CONTRACT.modules:
            self.assertIn(label, ci_lanes.lane_labels(key))

    def test_neither_module_runs_a_test_of_the_other_module_s_apps(self):
        def covered(label, key):
            apps = {
                "cya." + path.split("/")[1]
                for path in CONTRACT.modules[key]["paths"]
                if path.startswith("cya/")
            }
            return [a for a in apps if label == a or label.startswith(a + ".")]

        inventory = classify(["cya/inventory/receiving.py"])["django-labels"]
        checks = classify(["cya/checks/models.py"])["django-labels"]
        self.assertEqual(inventory, INVENTORY_RUN_LABELS)
        self.assertFalse([name for name in inventory if covered(name, "vehicle_checks")])
        self.assertFalse([name for name in checks if covered(name, "inventory")])
        self.assertEqual(CONTRACT.modules["inventory"]["uses"]["vehicle_checks"], ())
        self.assertEqual(CONTRACT.modules["vehicle_checks"]["uses"]["inventory"], ())
        for decision in (
            classify(["cya/inventory/receiving.py"]),
            classify(["cya/checks/models.py"]),
        ):
            self.assertEqual(decision["django-mode"], "focused")

    def test_every_output_label_is_a_validated_identifier(self):
        for paths in (
            ("cya/checks/models.py",),
            ("cya/inventory/receiving.py", "cya/checks/models.py"),
            ("cya/checks/migrations/0099_x.py",),
            (TEMPLATE,),
            ("cya/shell/views.py",),
        ):
            decision = classify(list(paths))
            for label in decision["django-labels"]:
                self.assertTrue(ci_lanes.valid_label(label), label)

    def test_the_real_contract_loads_and_every_module_has_a_lane(self):
        self.assertIsNone(CONTRACT_ERROR)
        self.assertEqual(set(CONTRACT.modules), set(MODULE_KEYS))
        for key in CONTRACT.modules:
            self.assertTrue(ci_lanes.lane_labels(key))


class WorkflowTests(unittest.TestCase):
    """The workflow applies the classifier's output only after validating it (issue #725)."""

    @classmethod
    def setUpClass(cls):
        cls.workflow = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")

    def test_every_label_and_lane_key_is_guarded_before_the_test_command(self):
        guard = self.workflow.index("a test label failed validation")
        lane_guard = self.workflow.index("a lane key failed validation")
        command = self.workflow.index("manage.py test $DJANGO_LABELS")
        self.assertLess(guard, command)
        self.assertLess(lane_guard, command)
        self.assertIn(r"'^(cya|tests)(\.[A-Za-z_][A-Za-z0-9_]*)*$'", self.workflow)
        self.assertIn("'^[a-z][a-z0-9_]*$'", self.workflow)
        # A rejected value is never echoed into the log.
        self.assertNotIn('echo "$label"', self.workflow)
        self.assertNotIn("echo $label", self.workflow)

    def test_the_selected_lanes_reach_the_step_summary_in_every_classification(self):
        self.assertEqual(self.workflow.count('--summary "$GITHUB_STEP_SUMMARY"'), 3)
        self.assertIn("django-lanes: ${{ steps.filter.outputs.django-lanes }}", self.workflow)

    def test_lane_runs_use_the_shard_count_and_full_mode_steps_do_not_change(self):
        self.assertIn('if [ "$SHARD_COUNT" -gt 1 ]; then', self.workflow)
        self.assertEqual(
            self.workflow.count(
                "needs.stack-neutral.outputs.django-mode == 'full' && matrix.shard == 1"
            ),
            2,
        )
        self.assertIn("python3 tools/ci_lanes.py --all", self.workflow)
        self.assertIn("python3 tools/ci_lanes.py --query-failed", self.workflow)
        self.assertIn(
            '--changed-files "${{ github.event.pull_request.changed_files }}"', self.workflow
        )
        self.assertIn("  schedule:\n", self.workflow)
        self.assertIn("  workflow_dispatch:\n", self.workflow)

    def test_every_action_stays_pinned_to_a_commit(self):
        uses = re.findall(r"^\s*(?:-\s*)?uses:\s*(\S+)", self.workflow, re.MULTILINE)
        self.assertTrue(uses)
        for reference in uses:
            with self.subTest(reference=reference):
                self.assertRegex(reference, r"@[0-9a-f]{40}$")

    def test_the_step_summary_carries_only_validated_values(self):
        text = ci_lanes.summary_markdown(classify(["cya/inventory/receiving.py"]))
        self.assertIn("Module lanes: inventory", text)
        self.assertIn("Shards: 1", text)
        hostile = classify(["cya/inspections/templates/$(touch x)\n::set-output.html"])
        self.assertNotIn("touch", ci_lanes.summary_markdown(hostile))
        self.assertNotIn("::", ci_lanes.summary_markdown(hostile))


if __name__ == "__main__":
    unittest.main()
