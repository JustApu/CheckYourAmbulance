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

    def failures(self, source, *, consumed=True):
        write(self.root, "cya/inventory/source.py", source)
        edges = scan_edges(self.root, self.owners)
        manifests = [
            {
                "key": "inventory",
                "consumes": (
                    {"path": "cya/checklists/", "tests": ("cya.inventory",)},
                )
                if consumed
                else (),
            }
        ]
        return check_edges(edges, self.owners, manifests, private_module_paths=True)

    def test_import_and_function_local_import_edges_are_found(self):
        failures = self.failures("def build():\n    from cya.checklists.models import Vehicle\n")
        self.assertEqual(failures, ())
        failures = self.failures("import cya.checklists.models\n", consumed=False)
        self.assertEqual(failures[0][0].kind, "import")

    def test_dotted_strings_and_private_core_imports(self):
        write(
            self.root,
            "cya/core/use.py",
            "from importlib import import_module\nimport_module('cya.inventory.facade')\n",
        )
        edges = scan_edges(self.root, self.owners)
        manifests = [{"key": "inventory", "consumes": ()}]
        self.assertFalse(check_edges(edges, self.owners, manifests, private_module_paths=True))
        write(
            self.root,
            "cya/core/use.py",
            "from importlib import import_module\nimport_module('cya.inventory.models')\n",
        )
        edges = scan_edges(self.root, self.owners)
        failures = check_edges(edges, self.owners, manifests, private_module_paths=True)
        self.assertTrue(
            any(
                reason == "core module import bypasses registry or facade"
                for _, reason in failures
            )
        )

    def test_model_string_and_apps_get_model_edges(self):
        source = (
            "from django.db import models\n"
            "class X(models.Model):\n"
            "    target = models.ForeignKey(\n"
            "        'cya_checklists.Vehicle', on_delete=models.CASCADE\n"
            "    )\n"
            "    def load(apps):\n"
            "        return apps.get_model('cya_checklists', 'Vehicle')\n"
        )
        self.assertFalse(self.failures(source))
        self.assertTrue(self.failures(source, consumed=False))

    def test_migration_dependencies_are_edges(self):
        migration = "dependencies = [('cya_checklists', '0001_initial')]\n"
        write(self.root, "cya/inventory/migrations/0001_initial.py", migration)
        edges = scan_edges(self.root, self.owners)
        self.assertTrue(any(edge.kind == "migration" for edge in edges))

    def test_template_extends_and_include_edges(self):
        write(
            self.root,
            "cya/inventory/templates/inventory/page.html",
            "{% extends 'checklists/base.html' %}{% include 'checklists/base.html' %}",
        )
        edges = scan_edges(self.root, self.owners)
        self.assertEqual(
            {edge.kind for edge in edges if edge.kind.startswith("template-")},
            {"template-extends", "template-include"},
        )
        self.assertTrue(check_edges(edges, self.owners, [{"key": "inventory", "consumes": ()}]))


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
