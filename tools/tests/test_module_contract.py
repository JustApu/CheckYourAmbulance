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
    stale_exceptions,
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
        write(self.root, "cya/checklists/models.py")
        write(self.root, "cya/checklists/migrations/0001_initial.py")
        write(self.root, "cya/checklists/templates/checklists/base.html")
        write(self.root, "cya/inventory/templates/inventory/page.html")
        self.owners = {
            "core": ("cya/core/",),
            "inventory": ("cya/inventory/",),
            "full": ("cya/checklists/",),
        }

    def tearDown(self):
        self.temp.cleanup()

    def check(self, *, consumed=True):
        edges = scan_edges(self.root, self.owners)
        manifests = [
            {
                "key": "inventory",
                "consumes": ({"path": "cya/checklists/", "tests": ("cya.inventory",)},)
                if consumed
                else (),
            }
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

    def module_failures(self, source, *, path, exceptions=(), core_tests=(), shared=()):
        """Edges with checklists' app owned by a second module and photo code shared."""
        if not (self.root / "cya/vehicle_checks/__init__.py").exists():
            write(self.root, "cya/vehicle_checks/__init__.py")
        write(self.root, "cya/vehicle_checks/facade.py")
        write(self.root, "cya/vehicle_checks/registry.py")
        write(self.root, path, source)
        owners = {
            "core": ("cya/",),
            "shared": ("cya/deficiencies/photo_purge.py",),
            "inventory": ("cya/inventory/",),
            "vehicle_checks": ("cya/vehicle_checks/", "cya/checklists/"),
        }
        manifests = [
            {
                "key": "inventory",
                "core_tests": (),
                "consumes": ({"path": "cya/checklists/", "tests": ("cya.inventory",)},),
            },
            {"key": "vehicle_checks", "core_tests": core_tests, "consumes": ()},
        ]
        edges = scan_edges(self.root, owners)
        (self.root / path).unlink()  # each call judges only its own source file
        return check_edges(
            edges,
            owners,
            manifests,
            shared_consumes=shared,
            transitional_exceptions=exceptions,
        )

    def test_modules_and_shared_code_reach_a_module_only_through_its_public_faces(self):
        for path in ("cya/inventory/source.py", "cya/deficiencies/photo_purge.py"):
            for source in (
                "from cya.vehicle_checks.facade import vehicle\n",
                "from cya.vehicle_checks import facade\n",
                "def late():\n    from cya.vehicle_checks import registry\n",
            ):
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.module_failures(source, path=path), ())
            for source in (
                "from cya.checklists.models import Vehicle\n",
                "def late():\n    from cya.checklists import models\n",
                "from importlib import import_module\nimport_module('cya.checklists.models')\n",
            ):
                with self.subTest(path=path, source=source):
                    failures = self.module_failures(source, path=path)
                    self.assertEqual(
                        {reason for _edge, reason in failures}, {"module import bypasses facade"}
                    )

    def test_core_may_not_import_a_facade(self):
        failures = self.module_failures(
            "from cya.vehicle_checks.facade import vehicle\n", path="cya/shell/use.py"
        )
        self.assertEqual(
            {reason for _edge, reason in failures}, {"core module import bypasses registry"}
        )

    def test_a_module_package_is_not_a_public_face(self):
        write(self.root, "cya/vehicle_checks/__init__.py", "PRIVATE = 1\n")
        for path, reason in (
            ("cya/shell/use.py", "core module import bypasses registry"),
            ("cya/inventory/source.py", "module import bypasses facade"),
            ("cya/deficiencies/photo_purge.py", "module import bypasses facade"),
        ):
            for source in (
                "import cya.vehicle_checks\n",
                "import cya.vehicle_checks as checks\n",
                "from cya import vehicle_checks\n",
                "from cya.vehicle_checks import PRIVATE\n",
                "from cya.vehicle_checks import registry, PRIVATE\n",
                "from cya.vehicle_checks import *\n",
                "from importlib import import_module\nimport_module('cya.vehicle_checks')\n",
            ):
                with self.subTest(path=path, source=source):
                    failures = self.module_failures(source, path=path)
                    self.assertEqual({found for _edge, found in failures}, {reason})
            with self.subTest(path=path, accepted="registry"):
                self.assertEqual(
                    self.module_failures("from cya.vehicle_checks import registry\n", path=path),
                    (),
                )

    def test_a_module_test_and_a_schema_link_need_only_a_consumes_entry(self):
        for path, source in (
            ("cya/inventory/tests/test_x.py", "from cya.checklists.models import Vehicle\n"),
            ("cya/inventory/source.py", 'MODEL = "cya_checklists.Vehicle"\n'),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.module_failures(source, path=path), ())

    def test_a_shared_schema_link_needs_a_shared_consumer_which_excuses_no_import(self):
        path = "cya/deficiencies/photo_purge.py"
        link = 'MODEL = "cya_checklists.Vehicle"\n'
        shared = ("cya/checklists/",)
        self.assertTrue(self.module_failures(link, path=path))
        self.assertEqual(self.module_failures(link, path=path, shared=shared), ())
        private = "from cya.checklists.models import Vehicle\n"
        self.assertTrue(self.module_failures(private, path=path, shared=shared))

    def test_a_core_test_must_be_named_by_the_module_it_imports(self):
        source = "from cya.checklists.models import Vehicle\n"
        for path, labels in (
            ("cya/shell/tests.py", ("cya.shell.tests",)),
            ("cya/shell/tests/support.py", ("cya.shell.tests",)),
            ("cya/shell/test_home.py", ("cya.shell.test_home",)),
        ):
            with self.subTest(path=path):
                self.assertTrue(self.module_failures(source, path=path))
                self.assertEqual(self.module_failures(source, path=path, core_tests=labels), ())

    def test_transitional_exceptions_excuse_only_their_edge_and_are_reported_when_stale(self):
        used = {"source": "cya/shell/use.py", "target": "cya/checklists/"}
        unused = {"source": "cya/shell/use.py", "target": "cya/inventory/"}
        source = "from cya.checklists.models import Vehicle\n"
        path = "cya/shell/use.py"
        failures = self.module_failures(source, path=path)
        self.assertTrue(failures)
        self.assertEqual(self.module_failures(source, path=path, exceptions=(unused,)), failures)
        self.assertEqual(self.module_failures(source, path=path, exceptions=(used,)), ())
        self.assertEqual(stale_exceptions(failures, (used, unused)), (unused,))

    def test_full_suite_consumers_must_declare_module_dependencies(self):
        source = "from cya.inventory.models import InventoryGrant\n"
        write(self.root, "cya/checklists/full_scenario.py", source)
        edges = scan_edges(self.root, self.owners)
        manifests = [{"key": "inventory", "consumes": ()}]

        failures = check_edges(edges, self.owners, manifests, private_module_paths=True)
        self.assertTrue(
            any(edge.source == "cya/checklists/full_scenario.py" for edge, _ in failures)
        )

        declared = check_edges(
            edges,
            self.owners,
            manifests,
            full_consumes=("cya/inventory/",),
            private_module_paths=True,
        )
        self.assertEqual(declared, ())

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
