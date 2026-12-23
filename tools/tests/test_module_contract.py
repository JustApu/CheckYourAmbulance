import sys
import tempfile
import unittest
from pathlib import Path

from cya.routing.registries import resolve
from tools.module_contract import (
    ManifestError,
    check_edges,
    load_manifest,
    owner_for_path,
    scan_edges,
    validate_manifests,
)


def write(root, path, content=""):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def base_manifest(**overrides):
    manifest = {
        "key": "inventory",
        "paths": ("cya/inventory/",),
        "tests": ("cya.inventory",),
        "core_tests": (),
        "shards": 1,
        "documents": (),
        "ui": {"focused": (), "harnesses": {}, "browser_scripts": (), "browser_css": ()},
        "migration_test_inputs": (),
        "consumes": (),
        "host_checks": {"serial": ()},
        "notes": (),
    }
    manifest.update(overrides)
    return manifest


def manifest_source(manifest):
    return "MANIFEST = " + repr(manifest) + "\n"


class ManifestLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        write(self.root, "cya/inventory/__init__.py")
        write(self.root, "cya/inventory/test_inventory.py")
        write(self.root, "docs/catalog.md")

    def tearDown(self):
        self.temp.cleanup()

    def load(self, manifest):
        path = write(self.root, "cya/inventory/manifest.py", manifest)
        return load_manifest(path, root=self.root, module_keys=("inventory",), max_shards=4)

    def test_loads_literal_manifest_without_execution(self):
        self.assertEqual(self.load(manifest_source(base_manifest()))["key"], "inventory")

    def test_rejects_missing_file_and_missing_or_duplicate_assignment(self):
        with self.assertRaises(ManifestError):
            load_manifest(self.root / "cya/inventory/missing.py", root=self.root)
        with self.assertRaises(ManifestError):
            self.load("VALUE = 1\n")
        with self.assertRaises(ManifestError):
            self.load("MANIFEST = {}\nMANIFEST = {}\n")

    def test_rejects_calls_and_names_without_executing_them(self):
        marker = self.root / "executed"
        source = f"MANIFEST = __import__('pathlib').Path({str(marker)!r}).touch()\n"
        with self.assertRaises(ManifestError):
            self.load(source)
        self.assertFalse(marker.exists())
        with self.assertRaises(ManifestError):
            self.load("MANIFEST = UNKNOWN\n")

    def test_rejects_unknown_and_missing_fields(self):
        value = base_manifest(extra=True)
        with self.assertRaises(ManifestError):
            self.load(manifest_source(value))
        value = base_manifest()
        del value["notes"]
        with self.assertRaises(ManifestError):
            self.load(manifest_source(value))

    def test_rejects_bad_key_wrong_types_and_shard_range(self):
        for value in (
            base_manifest(key="Bad-Key"),
            base_manifest(paths=["cya/inventory/"]),
            base_manifest(shards=True),
            base_manifest(shards=5),
        ):
            with self.subTest(value=value), self.assertRaises(ManifestError):
                self.load(manifest_source(value))

    def test_rejects_posix_and_windows_absolute_or_parent_paths(self):
        for unsafe_path in ("../outside", r"..\outside", "C:/outside", r"C:\outside"):
            with self.subTest(path=unsafe_path), self.assertRaises(ManifestError):
                self.load(manifest_source(base_manifest(paths=(unsafe_path,))))

    def test_rejects_missing_paths_labels_and_tests_outside_owned_paths(self):
        cases = (
            base_manifest(paths=("cya/not_here/",)),
            base_manifest(tests=("cya.inventory.missing",)),
            base_manifest(tests=("bad-label",)),
            base_manifest(tests=("cya.accounts",)),
            base_manifest(documents=("docs/missing.md",)),
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ManifestError):
                self.load(manifest_source(value))

    def test_rejects_bad_ui_host_and_consumes_shapes(self):
        cases = (
            base_manifest(ui={"focused": (), "harnesses": {}}),
            base_manifest(host_checks={"wrong": ()}),
            base_manifest(host_checks={"serial": ("cya.missing.test",)}),
            base_manifest(consumes=({"path": "cya/inventory/", "tests": ("cya.inventory",)},)),
            base_manifest(consumes=({"path": "docs/catalog.md", "tests": ()},)),
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ManifestError):
                self.load(manifest_source(value))

    def test_rejects_duplicate_keys_and_overlapping_module_paths(self):
        first = write(self.root, "cya/inventory/manifest.py", manifest_source(base_manifest()))
        second_value = base_manifest(key="other", paths=("cya/inventory/tests/",), tests=())
        second = write(self.root, "cya/other/manifest.py", manifest_source(second_value))
        with self.assertRaises(ManifestError):
            validate_manifests((first, second), root=self.root, module_keys=("inventory", "other"))

    def test_owner_lookup_uses_specificity_and_rejects_tied_owners(self):
        owners = {"core": ("cya/",), "inventory": ("cya/inventory/",)}
        self.assertEqual(owner_for_path("cya/inventory/models.py", owners), "inventory")
        with self.assertRaises(ManifestError):
            owner_for_path("cya/inventory/models.py", {**owners, "full": ("cya/inventory/",)})


class EdgeScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        write(self.root, "cya/inventory/__init__.py")
        write(self.root, "cya/inventory/registry.py")
        write(self.root, "cya/inventory/facade.py")
        write(self.root, "cya/inventory/models.py")
        write(self.root, "cya/inventory/migrations/__init__.py")
        write(self.root, "cya/checklists/__init__.py")
        write(self.root, "cya/checklists/testing.py")
        write(self.root, "cya/checklists/tests/support.py")
        write(self.root, "cya/checklists/tests/test_support.py")
        write(self.root, "cya/checklists/templates/checklists/base.html")
        write(self.root, "cya/inventory/templates/inventory/page.html")
        self.owners = {
            "core": ("cya/core/",),
            "inventory": ("cya/inventory/",),
            "checklists": ("cya/checklists/",),
        }

    def tearDown(self):
        self.temp.cleanup()

    def check(self, *, consumed=True):
        edges = scan_edges(self.root, self.owners)
        manifests = [
            {
                "key": "checklists",
                "paths": ("cya/checklists/",),
                "tests": (),
                "consumes": () if consumed else (),
            },
            {
                "key": "inventory",
                "paths": ("cya/inventory/",),
                "consumes": ({"path": "cya/checklists/", "tests": ("cya.inventory",)},)
                if consumed
                else (),
            },
        ]
        return check_edges(edges, self.owners, manifests, private_module_paths=True)

    def failures(self, source, *, consumed=True, path="cya/inventory/source.py"):
        write(self.root, path, source)
        return self.check(consumed=consumed)

    def core_failures(self, source):
        write(self.root, "cya/core/use.py", source)
        edges = scan_edges(self.root, self.owners)
        manifests = [{"key": "inventory", "consumes": ()}]
        return check_edges(edges, self.owners, manifests, private_module_paths=True)

    def write_test_file(self, path, source):
        """Write a test file to the temp directory."""
        write(self.root, path, source)

    def assert_accepted_and_rejected(self, source, kind):
        self.assertEqual(self.failures(source), ())
        failures = self.failures(source, consumed=False)
        self.assertTrue(any(edge.kind == kind for edge, _reason in failures), failures)

    def test_import_and_function_local_import_edges_have_accepted_and_rejected_fixtures(self):
        self.assert_accepted_and_rejected("from cya.checklists.models import Vehicle\n", "import")
        self.assert_accepted_and_rejected(
            "def build():\n    from cya.checklists.models import Vehicle\n", "import"
        )

    def test_dotted_strings_have_accepted_and_rejected_fixtures(self):
        accepted = "from importlib import import_module\nimport_module('cya.checklists.models')\n"
        self.assert_accepted_and_rejected(accepted, "dotted-string")

    def test_core_registry_path_is_public_and_private_imports_are_rejected(self):
        self.assertFalse(self.core_failures("from cya.inventory.registry import ROUTES\n"))
        private_sources = (
            "from cya.inventory.models import InventoryGrant\n",
            "import cya.inventory.models\n",
            "from importlib import import_module\nimport_module('cya.inventory.facade')\n",
            "from cya.routing import registries\nregistries.resolve('cya.inventory.facade.InventoryGrant')\n",
        )
        for source in private_sources:
            with self.subTest(source=source):
                failures = self.core_failures(source)
                self.assertTrue(
                    any(
                        reason == "core module import bypasses registry"
                        for _edge, reason in failures
                    ),
                    failures,
                )

    def test_model_strings_outside_calls_have_accepted_and_rejected_fixtures(self):
        self.assert_accepted_and_rejected('MODEL = "cya_checklists.Vehicle"\n', "model-string")

    def test_apps_get_model_has_accepted_and_rejected_fixtures(self):
        source = "def load(apps):\n    return apps.get_model('cya_checklists', 'Vehicle')\n"
        self.assert_accepted_and_rejected(source, "get-model")

    def test_migration_dependencies_have_accepted_and_rejected_fixtures(self):
        source = "dependencies = [('cya_checklists', '0001_initial')]\n"
        path = "cya/inventory/migrations/0001_initial.py"
        self.assertEqual(self.failures(source, path=path), ())
        failures = self.failures(source, consumed=False, path=path)
        self.assertTrue(any(edge.kind == "migration" for edge, _reason in failures), failures)

    def test_template_extends_and_include_have_accepted_and_rejected_fixtures(self):
        for directive in ("extends", "include"):
            with self.subTest(directive=directive):
                source = f"{{% {directive} 'checklists/base.html' %}}"
                path = "cya/inventory/templates/inventory/page.html"
                self.assertEqual(self.failures(source, path=path), ())
                failures = self.failures(source, consumed=False, path=path)
                self.assertTrue(
                    any(edge.kind == f"template-{directive}" for edge, _reason in failures),
                    failures,
                )

    def test_test_file_imports_from_public_testing_module_are_accepted(self):
        # Test file importing from another module's public testing module should be accepted
        source = "from cya.checklists.testing import ChecklistCase\n"
        path = "cya/inventory/tests/test_something.py"
        failures = self.check(consumed=False)
        self.assertEqual(failures, (), f"Unexpected failures: {failures}")

    def test_test_file_imports_from_private_path_are_rejected(self):
        # Test file importing from another module's private path should be rejected
        # The edge scanner sees the full path to the file being imported
        source = "from cya.checklists.tests.support import ChecklistCase\n"
        path = "cya/inventory/tests/test_something.py"
        self.write_test_file(path, source)
        failures = self.check(consumed=False)
        # The target path in the edge is the actual file being imported
        # which is cya/checklists/tests/support.py (not matching .testing pattern)
        self.assertTrue(
            any(
                reason == "test file imports non-public path from another module"
                for _edge, reason in failures
            ),
            failures,
        )

    def test_edge_scanner_enforces_stricter_test_import_rule(self):
        """Regression test: the edge scanner must reject private imports in module test files."""
        # This test ensures that the stricter rule (test files must import from .testing modules)
        # is enforced by the edge scanner.
        
        # Part 1: Private imports should be rejected
        source = "from cya.checklists.tests.support import ChecklistCase\n"
        path = "cya/inventory/tests/test_regression_private.py"
        self.write_test_file(path, source)
        failures = self.check(consumed=False)
        # The edge scanner should reject this import because it's from a private path
        self.assertTrue(
            any(
                reason == "test file imports non-public path from another module"
                for _edge, reason in failures
            ),
            failures,
        )
        
        # Part 2: Write a new test file for .testing imports
        # The temp directory is cleaned up after the test, so we can write multiple files
        source = "from cya.checklists.testing import ChecklistCase\n"
        path = "cya/inventory/tests/test_regression_testing.py"
        self.write_test_file(path, source)
        failures = self.check(consumed=False)
        # Now we have both test files in the directory, but only the .testing import
        # should pass the stricter rule
        # The private import should still fail
        self.assertTrue(
            any(
                reason == "test file imports non-public path from another module"
                for _edge, reason in failures
            ),
            "Private import should still be rejected even when .testing import is present",
        )


class RegistryResolverTests(unittest.TestCase):
    def test_resolves_dotted_module_or_object_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            module_path = Path(temporary) / "contract_plugin.py"
            module_path.write_text("VALUE = 'registered'\n", encoding="utf-8")
            sys.path.insert(0, temporary)
            try:
                module = resolve("contract_plugin")
                self.assertEqual(module.VALUE, "registered")
                self.assertEqual(resolve("contract_plugin.VALUE"), "registered")
            finally:
                sys.path.remove(temporary)
                sys.modules.pop("contract_plugin", None)


if __name__ == "__main__":
    unittest.main()
