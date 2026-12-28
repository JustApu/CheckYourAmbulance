"""Tests for tools/host_check_plan.py (issues #725 and #823) and tools/module_lane.py.

The plan is advisory and offline. Before a merge it holds only what CI does not run.
"""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools.module_ownership import CORE_LANE

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import ci_lanes  # noqa: E402
import host_check_plan  # noqa: E402
import module_lane  # noqa: E402

AMBULANCE_PATH = "cya/checks/models.py"
INVENTORY_PATH = "cya/inventory/receiving.py"
MIGRATION = "cya/checks/migrations/0099_example.py"
ALL_STEPS = ["round-trips", "audit", "deployment"]
AMBULANCE_LABELS = ci_lanes.lane_labels("vehicle_checks")
INVENTORY_LABELS = ci_lanes.lane_labels("inventory")


def make_plan(*paths, **kwargs):
    kwargs.setdefault("changed_files", len(paths))
    return host_check_plan.plan(list(paths), **kwargs)


def step_ids(result):
    return [step["id"] for step in result["steps"]]


class PreMergePlanTests(unittest.TestCase):
    def assert_steps(self, result, expected):
        self.assertEqual(step_ids(result), expected, result["reason"])
        self.assertEqual(result["scope"], "pre-merge" if expected else "none")

    def test_what_ci_covers_needs_no_host_check(self):
        for path in (
            AMBULANCE_PATH,
            INVENTORY_PATH,
            "cya/routing/modules.py",
            "cya/maintenance/files.py",
            "cya/settings.py",
            "cya/testing/runner.py",
            "cya/inventory/manifest.py",
            "cya/inventory/templates/inventory/receipt.html",
            "tools/ci_lanes.py",
            ".github/workflows/checks.yml",
            "cya/unknown_app/models.py",
            "README.md",
            "docs/data-model-contracts.md",
        ):
            with self.subTest(path=path):
                self.assert_steps(make_plan(path), [])

    def test_a_migration_needs_the_round_trips_and_then_the_audit_verification(self):
        for path in (
            MIGRATION,
            "cya/inventory/migrations/0099_example.py",
            "cya/maintenance/migrations/0099_example.py",
            "cya/module_links/migrations/0099_example.py",
            "cya/routing/migrations/0099_example.py",
        ):
            with self.subTest(path=path):
                self.assert_steps(make_plan(path, AMBULANCE_PATH), ["round-trips", "audit"])

    def test_what_a_migration_runs_with_needs_the_round_trips(self):
        for path in (
            *sorted(ci_lanes.MIGRATION_IMPORTS),
            "cya/routing/migration_reset.py",
            "cya/routing/management/commands/migrate.py",
            "cya/routing/management/commands/migrate_agencies.py",
            "cya/core/db.py",
            "requirements/base.txt",
        ):
            with self.subTest(path=path):
                self.assertTrue(path.endswith("/base.txt") or (ROOT / path).is_file(), path)
                self.assert_steps(make_plan(path), ["round-trips", "audit"])

    def test_an_audit_registration_needs_only_the_audit_verification(self):
        for path in (
            "cya/inventory/registry.py",
            "cya/vehicle_maintenance/registry.py",
            "cya/routing/registries.py",
            "cya/core/audit_schema.py",
            "tools/audit_enforcement.py",
        ):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file(), path)
                self.assert_steps(make_plan(path), ["audit"])

    def test_a_deployment_file_is_tried_before_the_release_and_not_its_documentation(self):
        self.assert_steps(make_plan("deploy/rocky9/cya.service"), ["deployment"])
        self.assert_steps(make_plan("deploy/README.md"), [])

    def test_each_step_is_listed_once_in_running_order(self):
        result = make_plan(
            "deploy/backup/cya-backup-full",
            "cya/inventory/registry.py",
            MIGRATION,
            "cya/inventory/migrations/0099_example.py",
        )
        self.assert_steps(result, ALL_STEPS)

    def test_no_pre_merge_step_runs_a_test_suite(self):
        for step in host_check_plan.plan([], query_failed=True)["steps"]:
            self.assertNotIn(" test ", step["command"] or "")

    def test_a_list_that_may_be_incomplete_needs_every_step(self):
        self.assert_steps(host_check_plan.plan([AMBULANCE_PATH]), ALL_STEPS)
        counts = (None, True, 3000, 3001, "3000", "", "abc", -1, 1.5, float("nan"), "1.5", [], {})
        for count in counts:
            with self.subTest(count=count):
                self.assert_steps(
                    host_check_plan.plan([AMBULANCE_PATH], changed_files=count), ALL_STEPS
                )
        self.assert_steps(host_check_plan.plan([], query_failed=True), ALL_STEPS)
        self.assert_steps(host_check_plan.plan([], changed_files=0), ALL_STEPS)
        self.assert_steps(host_check_plan.plan(["", "  "], changed_files=2), ALL_STEPS)

    def test_a_count_above_the_paths_given_means_an_incomplete_list(self):
        one = [AMBULANCE_PATH]
        self.assert_steps(host_check_plan.plan(one, changed_files=2), ALL_STEPS)
        self.assert_steps(host_check_plan.plan(one * 2, changed_files="2"), ALL_STEPS)
        self.assert_steps(host_check_plan.plan([*one, " "], changed_files=2), ALL_STEPS)
        # One renamed file supplies two paths.
        self.assert_steps(host_check_plan.plan([*one, INVENTORY_PATH], changed_files=1), [])

    def test_more_paths_than_the_count_allows_means_the_two_do_not_match(self):
        three = [AMBULANCE_PATH, INVENTORY_PATH, "cya/settings.py"]
        self.assert_steps(host_check_plan.plan(three, changed_files=1), ALL_STEPS)
        self.assert_steps(host_check_plan.plan(three, changed_files=0), ALL_STEPS)
        self.assert_steps(host_check_plan.plan(three, changed_files=2), [])
        self.assert_steps(host_check_plan.plan(three, changed_files=3), [])

    def test_a_release_candidate_always_gets_the_full_validation(self):
        for paths in ((AMBULANCE_PATH,), (MIGRATION,), ("README.md",), ()):
            with self.subTest(paths=paths):
                result = host_check_plan.plan(list(paths), release=True)
                self.assertEqual((result["scope"], step_ids(result)), ("full", ["full-validation"]))
                self.assertIn(" test cya ", result["steps"][0]["command"])


class SyntheticModuleTests(unittest.TestCase):
    """A new module gets its lane from its manifest, with no change to the tool."""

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
        out = self.run_plan(MIGRATION + "\n", ["--changed-files", "1"])
        self.assertIn("Host check plan (pre-merge)", out)
        self.assertIn("1. [round-trips]", out)
        self.assertIn("CI must have passed at the same head", out)
        self.assertIn("advisory", out)

    def test_a_change_that_ci_covers_says_that_no_host_check_is_needed(self):
        out = self.run_plan(AMBULANCE_PATH + "\n", ["--complete"])
        self.assertIn("No host check is needed.", out)
        self.assertIn("CI must have passed at the same head", out)

    def test_a_missing_count_or_a_failed_query_prints_every_step(self):
        for text, argv in ((AMBULANCE_PATH + "\n", []), ("", ["--query-failed"])):
            with self.subTest(argv=argv):
                out = self.run_plan(text, argv)
                for step in ALL_STEPS:
                    self.assertIn(f"[{step}]", out)

    def test_release_prints_the_full_plan(self):
        out = self.run_plan("", ["--release"])
        self.assertIn("(full)", out)
        self.assertNotIn("CI must have passed", out)

    def test_no_text_from_a_path_reaches_the_output(self):
        hostile = "cya/inventory/migrations/$(touch x)\nrun=1.py"
        out = self.run_plan(hostile + "\n", ["--complete"])
        self.assertNotIn("touch", out)
        self.assertNotIn("run=1", out)


class ModuleLaneTests(unittest.TestCase):
    def test_labels_of_each_module_are_its_lane_labels(self):
        self.assertEqual(module_lane.labels_for("inventory"), INVENTORY_LABELS)
        self.assertEqual(module_lane.labels_for("vehicle_checks"), AMBULANCE_LABELS)
        self.assertEqual(module_lane.labels_for("core"), tuple(CORE_LANE))

    def test_the_migration_graph_contract_is_in_every_lane(self):
        label = "cya.tests.test_module_installation_contract"
        self.assertIn(label, AMBULANCE_LABELS)
        self.assertIn(label, INVENTORY_LABELS)

    def test_a_module_lane_holds_no_other_modules_tests(self):
        self.assertNotIn("cya.inventory", AMBULANCE_LABELS)
        self.assertNotIn("cya.checks", INVENTORY_LABELS)
        self.assertNotIn("cya.vehicle_checks.tests", INVENTORY_LABELS)

    def test_main_prints_validated_labels_only(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(module_lane.main(["--labels", "inventory"]), 0)
        printed = out.getvalue().split()
        self.assertEqual(tuple(printed), INVENTORY_LABELS)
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
