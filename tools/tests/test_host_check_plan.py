"""Tests for tools/host_check_plan.py and tools/module_lane.py (issue #725).

The plan is advisory and offline: these tests read the real module manifests and a synthetic tree.
"""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tools.module_ownership import CORE_LANE

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import ci_lanes  # noqa: E402
import host_check_plan  # noqa: E402
import module_lane  # noqa: E402

CONTRACT, _ERROR = ci_lanes.load_contract()
AMBULANCE_PATH = "cya/checks/models.py"
INVENTORY_PATH = "cya/inventory/receiving.py"
AMBULANCE_LABELS = ci_lanes.lane_labels("vehicle_checks")
INVENTORY_LABELS = ci_lanes.lane_labels("inventory")
# The lane also runs the tests that Purchasing declares for Inventory (issue #622).
INVENTORY_RUN_LABELS = (*INVENTORY_LABELS, *CONTRACT.modules["purchasing"]["uses"]["inventory"])


def make_plan(*paths, **kwargs):
    kwargs.setdefault("changed_files", len(paths))
    return host_check_plan.plan(list(paths), **kwargs)


def commands(result):
    return " | ".join(step["command"] or "" for step in result["steps"])


class ModulePlanTests(unittest.TestCase):
    def test_an_ambulance_checks_change_plans_only_ambulance_checks_host_checks(self):
        result = make_plan(AMBULANCE_PATH)
        self.assertEqual((result["scope"], result["modules"]), ("module", ("vehicle_checks",)))
        text = commands(result)
        self.assertIn("check --fail-level WARNING", text)
        self.assertIn("makemigrations --check", text)
        self.assertIn("cya.vehicle_checks.tests", text)
        self.assertNotIn("cya.inventory", text)
        self.assertNotIn("migrate", text.replace("makemigrations", ""))
        self.assertNotIn("verify_audit", text)

    def test_an_inventory_change_plans_only_inventory_host_checks_and_declared_uses(self):
        result = make_plan(INVENTORY_PATH)
        self.assertEqual(result["modules"], ("inventory",))
        text = commands(result)
        self.assertIn("cya.inventory", text)
        # Ambulance checks declares no test label for Inventory changes, so no step names it.
        self.assertEqual(CONTRACT.modules["vehicle_checks"]["uses"]["inventory"], ())
        self.assertNotIn("uses-vehicle_checks", [step["id"] for step in result["steps"]])
        self.assertNotIn("cya.vehicle_checks.tests", text)
        self.assertNotIn("cya.checks ", text + " ")

    def test_both_modules_plan_the_checks_of_both_without_a_third_module(self):
        result = make_plan(AMBULANCE_PATH, INVENTORY_PATH)
        self.assertEqual(set(result["modules"]), {"vehicle_checks", "inventory"})
        self.assertEqual(
            [step["id"] for step in result["steps"]].count("check"), 1, "one check step"
        )

    def test_a_module_declares_its_own_serial_labels_or_the_lane_labels(self):
        serial = CONTRACT.modules["vehicle_checks"]["host_checks"]["serial"]
        self.assertTrue(serial)
        step = next(
            s for s in make_plan(AMBULANCE_PATH)["steps"] if s["id"] == "serial-vehicle_checks"
        )
        for label in serial:
            self.assertIn(label, step["command"])
        self.assertNotIn("--parallel", step["command"])

    def test_changed_migrations_plan_a_round_trip_for_that_app_and_the_audit_verification(self):
        result = make_plan("cya/checks/migrations/0099_example.py")
        ids = [step["id"] for step in result["steps"]]
        self.assertIn("round-trip-cya_checks", ids)
        self.assertNotIn("round-trip-cya_inventory", ids)
        self.assertIn("audit", ids)
        self.assertEqual(sum(i.startswith("round-trip-") for i in ids), 1)
        two = make_plan(
            "cya/checks/migrations/0099_example.py", "cya/deficiencies/migrations/0099_example.py"
        )
        self.assertEqual(sum(s["id"].startswith("round-trip-") for s in two["steps"]), 2)

    def test_a_non_integral_or_malformed_count_needs_the_full_validation(self):
        for count in (1.5, 0.5, float("nan"), float("inf"), "1.5", "1e2", " ", [], {}, "9" * 5000):
            with self.subTest(count=count):
                result = host_check_plan.plan([AMBULANCE_PATH], changed_files=count)
                self.assertEqual(result["scope"], "full")
        self.assertEqual(
            host_check_plan.plan([AMBULANCE_PATH], changed_files="1")["scope"], "module"
        )

    # Neither module's migrations depend on the other's since issue #720, and Inventory has no
    # migration test of its own, so the test declares both.
    @mock.patch.dict(ci_lanes.MODULE_INSTALL_APPS, {"inventory": ("cya_checks",)})
    @mock.patch.object(
        ci_lanes.Contract,
        "migration_labels",
        lambda _self, key: ("cya.inventory.tests.test_ledger",) if key == "inventory" else (),
    )
    def test_a_migration_another_module_depends_on_plans_only_its_own_migration_tests(self):
        result = make_plan("cya/checks/migrations/0099_example.py")
        step = next(s for s in result["steps"] if s["id"] == "dependent-migrations-inventory")
        for label in CONTRACT.migration_labels("inventory"):
            self.assertIn(label, step["command"])
        self.assertNotIn("cya.inventory ", step["command"] + " ")
        self.assertNotIn("cya.vehicle_checks", step["command"])
        # A migration of an app Inventory does not depend on selects no Inventory step.
        attention = make_plan("cya/attention/migrations/0099_example.py")
        self.assertEqual(attention["modules"], ("vehicle_checks",))
        self.assertFalse(
            [s["id"] for s in attention["steps"] if s["id"].startswith("dependent-migrations-")]
        )
        self.assertIn("round-trip-cya_attention", [s["id"] for s in attention["steps"]])
        # The reverse needs nothing of Ambulance checks, and a non-migration change neither.
        ids = [s["id"] for s in make_plan("cya/inventory/migrations/0099_example.py")["steps"]]
        self.assertFalse([i for i in ids if i.startswith("dependent-migrations-")])
        ids = [s["id"] for s in make_plan(AMBULANCE_PATH)["steps"]]
        self.assertFalse([i for i in ids if i.startswith("dependent-migrations-")])

    def test_a_changed_registry_plans_the_audit_verification_without_a_round_trip(self):
        ids = [step["id"] for step in make_plan("cya/inventory/registry.py")["steps"]]
        self.assertIn("audit", ids)
        self.assertFalse([i for i in ids if i.startswith("round-trip-")])

    def test_ui_and_test_paths_inside_a_module_stay_module_scoped(self):
        for path in (
            "cya/inventory/templates/inventory/receipt.html",
            "cya/inventory/tests/test_receiving.py",
            "cya/seals/templates/seals/vehicle.js",
        ):
            with self.subTest(path=path):
                self.assertEqual(make_plan(path)["scope"], "module")

    def test_a_rename_and_a_deletion_are_planned_by_every_path_they_name(self):
        both = make_plan("cya/kits/stock.py", "cya/inventory/stock.py")
        self.assertEqual(set(both["modules"]), {"vehicle_checks", "inventory"})
        self.assertEqual(make_plan("cya/checks/old_module.py")["modules"], ("vehicle_checks",))
        self.assertEqual(make_plan("cya/routing/old_module.py")["scope"], "full")
        self.assertEqual(make_plan("cya/shell/old.html", INVENTORY_PATH)["scope"], "full")


class FullPlanTests(unittest.TestCase):
    def assert_full(self, result):
        self.assertEqual(result["scope"], "full", result["reason"])
        self.assertEqual([step["id"] for step in result["steps"]], ["full-validation"])

    def test_core_shared_tooling_and_full_suite_paths_need_the_full_validation(self):
        for path in (
            "cya/routing/modules.py",
            "cya/shell/views.py",
            "cya/core/models.py",
            "cya/stored_files/models.py",
            "cya/module_links/migrations/0001_database_rules.py",
            "tools/audit_enforcement.py",
            "cya/testing/runner.py",
            "tests/test_audit_grants.py",
        ):
            with self.subTest(path=path):
                self.assert_full(make_plan(AMBULANCE_PATH, path))

    def test_deployment_requirements_and_settings_need_the_full_validation(self):
        for path in (
            "deploy/rocky9/cya.service",
            "deploy/backup/cya-backup-full",
            "requirements/base.txt",
            "cya/settings.py",
            "pyproject.toml",
            "manage.py",
            ".github/workflows/checks.yml",
        ):
            with self.subTest(path=path):
                self.assert_full(make_plan(INVENTORY_PATH, path))

    def test_unknown_paths_and_module_manifests_need_the_full_validation(self):
        for path in (
            "cya/unknown_app/models.py",
            "Dockerfile",
            "cya/inventory/manifest.py",
            "cya/vehicle_checks/manifest.py",
        ):
            with self.subTest(path=path):
                self.assert_full(make_plan(path))

    def test_a_release_candidate_always_needs_the_full_validation(self):
        for paths in ((AMBULANCE_PATH,), (INVENTORY_PATH,), ("README.md",), ()):
            with self.subTest(paths=paths):
                self.assert_full(host_check_plan.plan(list(paths), release=True))

    def test_a_missing_failed_or_truncated_list_needs_the_full_validation(self):
        self.assert_full(host_check_plan.plan([AMBULANCE_PATH]))  # no count
        self.assert_full(host_check_plan.plan([AMBULANCE_PATH], changed_files=None))
        self.assert_full(host_check_plan.plan([AMBULANCE_PATH], changed_files=True))
        for count in (3000, 3001, "3000", "", "abc", -1):
            with self.subTest(count=count):
                self.assert_full(host_check_plan.plan([AMBULANCE_PATH], changed_files=count))
        self.assert_full(host_check_plan.plan([], query_failed=True))
        self.assert_full(host_check_plan.plan([], changed_files=0))
        self.assert_full(host_check_plan.plan(["", "  "], changed_files=2))

    def test_documentation_and_metadata_need_no_host_check(self):
        for paths in (
            ("README.md", "docs/review.md"),
            (".github/ISSUE_TEMPLATE/config.yml",),
            ("docs/inventory-receiving.md", ".gitignore"),
        ):
            with self.subTest(paths=paths):
                result = make_plan(*paths)
                self.assertEqual((result["scope"], result["steps"]), ("none", ()))
        # Neutral paths do not widen a module plan.
        self.assertEqual(make_plan(INVENTORY_PATH, "README.md")["scope"], "module")

    def test_an_invalid_contract_needs_the_full_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cya/widgets").mkdir(parents=True)
            (root / "cya/widgets/__init__.py").write_text("", encoding="utf-8")
            (root / "cya/widgets/manifest.py").write_text("MANIFEST = {\n", encoding="utf-8")
            result = host_check_plan.plan(["cya/widgets/models.py"], changed_files=1, root=root)
            self.assert_full(result)
            self.assertIn("module contract invalid", result["reason"])


class SyntheticModuleTests(unittest.TestCase):
    """A new module is planned from its manifest, with no change to the tool."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for label in ci_lanes.CONTRACT_TESTS:
            self.touch(Path(*label.split(".")).with_suffix(".py").as_posix())
        for key in ("widgets", "gadgets"):
            self.touch(f"cya/{key}/__init__.py")
            self.touch(f"cya/{key}/tests/__init__.py")
        self.manifest("widgets", host_checks={"serial": ("cya.widgets.tests",)})
        self.manifest("gadgets")

    def touch(self, relative):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    def manifest(self, name, **overrides):
        value = {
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
        value.update(overrides)
        (self.root / f"cya/{name}/manifest.py").write_text(f"MANIFEST = {value!r}\n", "utf-8")

    def test_a_new_module_is_planned_from_its_manifest_only(self):
        result = host_check_plan.plan(["cya/widgets/models.py"], changed_files=1, root=self.root)
        self.assertEqual((result["scope"], result["modules"]), ("module", ("widgets",)))
        self.assertIn("cya.widgets.tests", commands(result))
        self.assertNotIn("gadgets", commands(result))

    def test_a_module_without_serial_labels_uses_its_lane_labels(self):
        result = host_check_plan.plan(["cya/gadgets/models.py"], changed_files=1, root=self.root)
        step = next(s for s in result["steps"] if s["id"] == "serial-gadgets")
        self.assertIn("cya.gadgets.tests", step["command"])
        self.assertIn("tests.test_contract_manifest", step["command"])

    def test_the_local_lane_matches_what_ci_runs_for_a_provider_change(self):
        self.manifest(
            "widgets", uses={"gadgets": ("cya.widgets.tests",)}, host_checks={"serial": ()}
        )
        ci = ci_lanes.classify(["cya/gadgets/models.py"], changed_files=1, root=self.root)
        self.assertIn("cya.widgets.tests", ci["django-labels"])
        self.assertEqual(module_lane.labels_for("gadgets", self.root), ci["django-labels"])
        # A module nobody declares a use for keeps just its own lane.
        own = ci_lanes.classify(["cya/widgets/models.py"], changed_files=1, root=self.root)
        self.assertEqual(module_lane.labels_for("widgets", self.root), own["django-labels"])

    def test_only_a_declared_use_adds_another_module(self):
        self.manifest(
            "widgets", uses={"gadgets": ("cya.widgets.tests",)}, host_checks={"serial": ()}
        )
        used = host_check_plan.plan(["cya/gadgets/models.py"], changed_files=1, root=self.root)
        self.assertIn("uses-widgets", [step["id"] for step in used["steps"]])
        unused = host_check_plan.plan(["cya/widgets/models.py"], changed_files=1, root=self.root)
        self.assertNotIn("gadgets", commands(unused))


class CommandLineTests(unittest.TestCase):
    def run_plan(self, text, argv):
        sys.stdin, original = io.StringIO(text), sys.stdin
        try:
            with redirect_stdout(io.StringIO()) as out:
                host_check_plan.main(argv)
        finally:
            sys.stdin = original
        return out.getvalue()

    def test_the_plan_prints_a_numbered_advisory_checklist(self):
        out = self.run_plan(AMBULANCE_PATH + "\n", ["--changed-files", "1"])
        self.assertIn("Host check plan (module)", out)
        self.assertIn("1. [check]", out)
        self.assertIn("advisory", out)

    def test_a_missing_count_prints_the_full_plan_and_complete_trusts_a_local_list(self):
        self.assertIn("(full)", self.run_plan(AMBULANCE_PATH + "\n", []))
        self.assertIn("(module)", self.run_plan(AMBULANCE_PATH + "\n", ["--complete"]))

    def test_release_and_query_failure_print_the_full_plan(self):
        self.assertIn("(full)", self.run_plan("", ["--release"]))
        self.assertIn("(full)", self.run_plan("", ["--query-failed"]))

    def test_no_text_from_a_path_reaches_the_output(self):
        hostile = "cya/inventory/$(touch x)\nrun=1.py"
        out = self.run_plan(hostile + "\n", ["--complete"])
        self.assertNotIn("touch", out)
        self.assertNotIn("run=1", out)


class ModuleLaneTests(unittest.TestCase):
    def test_labels_of_each_module_are_its_lane_labels(self):
        self.assertEqual(module_lane.labels_for("inventory"), INVENTORY_RUN_LABELS)
        self.assertEqual(module_lane.labels_for("vehicle_checks"), AMBULANCE_LABELS)
        self.assertEqual(module_lane.labels_for("core"), tuple(CORE_LANE))

    def test_the_migration_graph_contract_is_in_every_lane_and_a_host_step_for_a_migration(self):
        label = "cya.tests.test_module_installation_contract"
        self.assertIn(label, AMBULANCE_LABELS)
        self.assertIn(label, INVENTORY_LABELS)
        # A host plan names it as its own step whenever a migration changed, whatever the
        # module's explicit serial labels are.
        for path in ("cya/checks/migrations/0099_example.py", "cya/inventory/migrations/0099_x.py"):
            steps = {s["id"]: s for s in make_plan(path)["steps"]}
            self.assertIn(label, steps["install-graph-contract"]["command"])
        ids = [s["id"] for s in make_plan(AMBULANCE_PATH)["steps"]]
        self.assertNotIn("install-graph-contract", ids)

    def test_a_module_lane_holds_no_other_modules_tests(self):
        self.assertNotIn("cya.inventory", AMBULANCE_LABELS)
        self.assertNotIn("cya.checks", INVENTORY_LABELS)
        self.assertNotIn("cya.vehicle_checks.tests", INVENTORY_LABELS)

    def test_main_prints_validated_labels_only(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(module_lane.main(["--labels", "inventory"]), 0)
        printed = out.getvalue().split()
        self.assertEqual(tuple(printed), INVENTORY_RUN_LABELS)
        for label in printed:
            self.assertTrue(ci_lanes.valid_label(label), label)

    def test_an_unknown_key_is_refused(self):
        for key in ("nope", "", "Core", "inventory;ls", "../x"):
            with self.subTest(key=key), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(module_lane.main(["--labels", key]), 2)
                self.assertNotIn(key or "x", err.getvalue().replace("module key", ""))

    def test_an_invalid_contract_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cya/widgets").mkdir(parents=True)
            (root / "cya/widgets/manifest.py").write_text("MANIFEST = {\n", encoding="utf-8")
            with self.assertRaises(ci_lanes.ManifestError):
                module_lane.labels_for("widgets", root)


if __name__ == "__main__":
    unittest.main()
