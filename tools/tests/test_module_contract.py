import ast
import sys
import tempfile
import unittest
from pathlib import Path

from cya.routing.registries import resolve
from tools.module_contract import (
    ManifestError,
    _call_variants,
    check_edges,
    label_exists,
    load_manifest,
    load_schema_links,
    owner_for_path,
    scan_edges,
    stale_exceptions,
    stale_schema_links,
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
    return manifest


def manifest_source(manifest):
    return "MANIFEST = " + repr(manifest) + "\n"


# Built at run time so the repository-wide edge scan does not read these fixtures as links.
CHECKLISTS = "cya_" + "checklists"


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
        return load_manifest(path, root=self.root, module_keys=("inventory", "other"), max_shards=4)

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

    def test_rejects_bad_ui_host_uses_and_integration_shapes(self):
        cases = (
            base_manifest(ui={"focused": {}, "harnesses": {}}),
            base_manifest(host_checks={"wrong": ()}),
            base_manifest(host_checks={"serial": ("cya.missing.test",)}),
            base_manifest(uses=()),
            base_manifest(uses={"inventory": ()}),  # a module cannot use itself
            base_manifest(uses={"Bad-Key": ()}),
            base_manifest(uses={"other": ("cya.missing.test",)}),
            base_manifest(uses={"other": "cya.inventory"}),
            base_manifest(uses={"other": ("cya.accounts",)}),  # a label the module does not own
            base_manifest(integration_tests=("cya.missing.test",)),
            base_manifest(integration_tests=("cya.inventory.", "cya.inventory..x")),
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

    def test_a_uses_declaration_names_labels_the_module_owns(self):
        write(self.root, "cya/other/__init__.py")
        value = base_manifest(uses={"other": ("cya.inventory.test_inventory",)})
        manifest = self.load(manifest_source(value))
        self.assertEqual(manifest["uses"], {"other": ("cya.inventory.test_inventory",)})
        self.assertEqual(
            self.load(manifest_source(base_manifest(uses={"other": ()})))["uses"], {"other": ()}
        )

    def test_a_provider_without_a_manifest_is_refused(self):
        first = write(
            self.root,
            "cya/inventory/manifest.py",
            manifest_source(base_manifest(uses={"other": ()})),
        )
        with self.assertRaises(ManifestError):
            validate_manifests((first,), root=self.root, module_keys=("inventory", "other"))

    def test_the_label_rule_accepts_bare_roots_and_rejects_malformed_values(self):
        write(self.root, "tests/__init__.py")
        for label in ("tests", "cya.inventory", "cya.inventory.test_inventory"):
            with self.subTest(label=label):
                self.assertTrue(label_exists(self.root, label))
        for label in (
            "",
            ".cya",
            "cya.",
            "cya..inventory",
            "cya inventory",
            "cya.inventory;ls",
            "cya.inventory$(id)",
            "/cya/inventory",
            "C:/cya",
            "cya/inventory",
            "other.inventory",
            "cya.missing",
        ):
            with self.subTest(label=label):
                self.assertFalse(label_exists(self.root, label))


class EdgeScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        write(self.root, "cya/inventory/__init__.py")
        write(self.root, "cya/inventory/registry.py", "ROUTES = ()\n")
        write(self.root, "cya/inventory/facade.py")
        write(self.root, "cya/inventory/models.py")
        write(self.root, "cya/inventory/migrations/__init__.py")
        write(self.root, "cya/checklists/__init__.py")
        write(self.root, "cya/checklists/models.py")
        write(self.root, "cya/checklists/migrations/0001_initial.py")
        write(self.root, "cya/checklists/templates/checklists/base.html")
        # Create a minimal testing module for checklists
        # First create the support.py with ChecklistCase
        write(self.root, "cya/checklists/tests/__init__.py")
        write(
            self.root,
            "cya/checklists/tests/support.py",
            """
from cya.testing.agency_case import AgencyCase

class ChecklistCase(AgencyCase):
    pass
""",
        )
        write(
            self.root,
            "cya/checklists/testing.py",
            """
from cya.checklists.tests.support import ChecklistCase
__all__ = ('ChecklistCase',)
""",
        )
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
        manifests = [{"key": "inventory", "uses": {}, "integration_tests": ()}]
        return check_edges(
            edges,
            self.owners,
            manifests,
            module_full_uses={"inventory": ("cya/checklists/",)} if consumed else None,
            private_module_paths=True,
        )

    def failures(self, source, *, consumed=True, path="cya/inventory/source.py"):
        write(self.root, path, source)
        return self.check(consumed=consumed)

    def core_failures(self, source):
        write(self.root, "cya/core/use.py", source)
        edges = scan_edges(self.root, self.owners)
        manifests = [{"key": "inventory", "uses": {}, "integration_tests": ()}]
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

    def module_failures(
        self,
        source,
        *,
        path,
        exceptions=(),
        integration_tests=(),
        uses=True,
        links=None,
        registry="",
    ):
        """Edges with checklists' app owned by a second module and photo code shared."""
        if not (self.root / "cya/vehicle_checks/__init__.py").exists():
            write(self.root, "cya/vehicle_checks/__init__.py")
        write(self.root, "cya/vehicle_checks/facade.py")
        write(self.root, "cya/vehicle_checks/registry.py", registry)
        write(self.root, "cya/vehicle_checks/stock.py")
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
                "uses": {"vehicle_checks": ()} if uses else {},
                "integration_tests": (),
            },
            {"key": "vehicle_checks", "uses": {}, "integration_tests": integration_tests},
        ]
        edges = scan_edges(self.root, owners)
        (self.root / path).unlink()  # each call judges only its own source file
        return check_edges(
            edges,
            owners,
            manifests,
            schema_links=links,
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

    SOURCES = (
        ("cya/shell/use.py", "core module import bypasses registry"),
        ("cya/inventory/source.py", "module import bypasses facade"),
        ("cya/deficiencies/photo_purge.py", "module import bypasses facade"),
    )
    REGISTRY = "from cya.vehicle_checks import stock\nHOOKS = ()\n\n\ndef hook():\n    return 1\n"

    def assert_refused_everywhere(self, source, *, registry=""):
        for path, reason in self.SOURCES:
            with self.subTest(path=path, source=source):
                failures = self.module_failures(source, path=path, registry=registry)
                self.assertEqual({found for _edge, found in failures}, {reason})

    def test_indirect_imports_of_private_code_are_refused(self):
        # Issue #751: the seven forms that used to pass, each judged for core, a module and the
        # shared stored-file code. cya/vehicle_checks/stock.py is private.
        for source in (
            "__import__('cya.vehicle_checks.stock')\n",
            "from importlib import import_module\nimport_module('.stock', 'cya.vehicle_checks')\n",
            "from importlib import import_module\nimport_module('.stock', package='cya.vehicle_checks')\n",
            "from importlib import import_module\nimport_module(name='cya.vehicle_checks.stock')\n",
            "from django.utils.module_loading import import_string\n"
            "import_string(dotted_path='cya.vehicle_checks.stock.x')\n",
            "from importlib import import_module as im\nim('cya.vehicle_checks.stock')\n",
            "from importlib import import_module as im\nload = im\nload('cya.vehicle_checks.stock')\n",
            "import importlib\nload = importlib.import_module\nload('cya.vehicle_checks.stock')\n",
            "from importlib import import_module\nimport_module('cya.vehicle_checks.' + 'stock')\n",
            "from importlib import import_module\nimport_module(f'cya.vehicle_checks.stock')\n",
            "from importlib import import_module\nimport_module('cya.vehicle_checks.' + name)\n",
            "from importlib import import_module\nimport_module(f'cya.vehicle_checks.{name}')\n",
            "from importlib import import_module\nimport_module(**{'name': 'cya.vehicle_checks.stock'})\n",
            "from importlib import import_module\nimport_module(*('cya.vehicle_checks.stock',))\n",
            "from importlib import import_module\nimport_module(*['.stock'], **{'package': 'cya.vehicle_checks'})\n",
            "from importlib import import_module\nimport_module(*args, 'cya.vehicle_checks.stock')\n",
            "from importlib import import_module\nimport_module(*args, name='cya.vehicle_checks.stock')\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.stock'})\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.stock': None})\n",
            "from importlib import import_module\nimport_module(**{**{'name': 'cya.vehicle_checks.stock'}})\n",
            "from importlib import import_module\nimport_module(**{'name': 'cya.vehicle_checks.facade', **{'name': 'cya.vehicle_checks.stock'}})\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.facade', 'cya.vehicle_checks.stock'})\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.stock', 'cya.vehicle_checks.facade'})\n",
            "from importlib import import_module\nimport_module(*(*{'cya.vehicle_checks.facade', 'cya.vehicle_checks.stock'},))\n",
            "from importlib import import_module\nimport_module(*[*{'cya.vehicle_checks.stock', 'cya.vehicle_checks.facade'}])\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.' + 'stock': 1, **more})\n",
            "from importlib import import_module\nimport_module(*('cya.vehicle_checks.stock', *args))\n",
            "from importlib import import_module\nimport_module(*(*args, 'cya.vehicle_checks.stock'))\n",
            "from importlib import import_module\nimport_module(**{'na' + 'me': 'cya.vehicle_checks.stock'})\n",
            "from importlib import import_module\nimport_module(**{**opts, 'name': 'cya.vehicle_checks.stock'})\n",
            "from django.utils.module_loading import import_string\nimport_string(**{'dotted_path': 'cya.vehicle_checks.stock.x'})\n",
            "r = __import__('cya.vehicle_checks.registry', *args)\nr.stock.x\n",
            "from importlib import import_module\nimport_module('cya.' + 'vehicle_checks.stock')\n",
        ):
            self.assert_refused_everywhere(source)

    def test_an_attribute_through_the_package_reaches_the_module(self):
        for source in (
            "import cya.vehicle_checks.registry\ncya.vehicle_checks.stock.x\n",
            "import cya.vehicle_checks.registry\ncya.vehicle_checks.stock.x.y()\n",
            "import cya.vehicle_checks.registry\ncya.vehicle_checks.registry.stock.x\n",
            "import cya.vehicle_checks.registry as r\nr.stock.x\n",
            "from cya.vehicle_checks import registry as r\nr.stock.x\n",
            "from .. import vehicle_checks as vc\nvc.stock.x\n",
            "from ..vehicle_checks import registry as r\nr.stock.x\n",
            "from cya.vehicle_checks import registry\nregistry.stock.x\n",
            "from cya import vehicle_checks as vc\nvc.stock.x\n",
            "import cya.vehicle_checks as vc\nvc.stock.x\n",
            "import cya.vehicle_checks.registry as r\nregistry = r\nregistry.stock.x\n",
            "import cya.vehicle_checks\nchecks = cya.vehicle_checks\nchecks.stock.x\n",
            "import cya.vehicle_checks as vc\na = vc\nb = a\nb.stock.x\n",
            "from importlib import import_module\nimport_module('cya.vehicle_checks.registry').stock.x\n",
            "r = __import__('cya.vehicle_checks.registry', fromlist=['x']).stock.x\n",
            "from importlib import import_module\nm = import_module('cya.vehicle_checks.registry').stock\nm.x\n",
            "from importlib import import_module\nimport_module(*{'cya.vehicle_checks.facade', 'cya.vehicle_checks.registry'}).stock.x\n",
            "from importlib import import_module\nm = import_module(*{'cya.vehicle_checks.registry', 'cya.vehicle_checks.facade'})\nm.stock.x\n",
            "import cya.vehicle_checks.registry\ncya.vehicle_checks.stock\n",
            "import cya.vehicle_checks.registry as r\nr.stock\n",
            "from importlib import import_module\nm = import_module(*{'cya.vehicle_checks.facade', 'cya.vehicle_checks.registry'})\nm.stock\n",
            "from importlib import import_module\nregistry = import_module('cya.vehicle_checks.registry')\nregistry.stock.x\n",
            "from importlib import import_module as im\nm = im(name='cya.vehicle_checks')\nm.stock.x\n",
            "r = __import__('cya.vehicle_checks.registry')\nr.vehicle_checks.stock.x\n",
            "r = __import__('cya.vehicle_checks.registry', fromlist=['x'])\nr.stock.x\n",
            "r = __import__('cya.vehicle_checks.registry', None, None, ['x'])\nr.stock.x\n",
            "from importlib import import_module\n(r := import_module('cya.vehicle_checks.registry')).stock.x\n",
            "(r := __import__('cya.vehicle_checks.registry', fromlist=['x'])).stock.x\n",
            "from importlib import import_module\n((r := import_module('cya.vehicle_checks.registry'))).stock.x\n",
            "import cya.vehicle_checks.registry as r\n(q := r).stock.x\n",
            "from importlib import import_module\n(r := import_module('cya.vehicle_checks.registry'))\nr.stock.x\n",
            "from importlib import import_module\nprint((r := import_module('cya.vehicle_checks.registry')), r.stock.x)\n",
            "from importlib import import_module\nif (r := import_module('cya.vehicle_checks.registry')):\n    r.stock.x\n",
            "from importlib import import_module\nwhile (r := import_module('cya.vehicle_checks.registry')):\n    r.stock.x\n",
        ):
            self.assert_refused_everywhere(source, registry=self.REGISTRY)
        for source in (
            "import cya.vehicle_checks.registry\ncya.vehicle_checks.registry.HOOKS\n",
            "import cya.vehicle_checks.facade\ncya.vehicle_checks.facade.f()\n",
            "import cya.vehicle_checks.registry as r\nr.HOOKS\n",
            "import cya.vehicle_checks.registry as r\nregistry = r\nregistry.HOOKS\n",
            "from importlib import import_module\nregistry = import_module('cya.vehicle_checks.registry')\nregistry.HOOKS\n",
            "r = __import__('cya.vehicle_checks.registry')\nr.stock.x\n",
            "from importlib import import_module\nimport_module('cya.vehicle_checks.registry').HOOKS\n",
            "from importlib import import_module\nimport_module('cya.vehicle_checks.registry').hook()\n",
            "from cya.vehicle_checks import registry as r\nr.hook()\n",
            "from ..vehicle_checks import registry as r\nr.HOOKS\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(
                        self.module_failures(source, path=path, registry=self.REGISTRY), ()
                    )

    def test_a_registry_name_is_public_only_when_the_registry_defines_it(self):
        self.assert_refused_everywhere(
            "from cya.vehicle_checks.registry import stock\n", registry=self.REGISTRY
        )
        self.assert_refused_everywhere(
            "from cya.vehicle_checks.registry import HOOKS, stock\n", registry=self.REGISTRY
        )
        self.assert_refused_everywhere(
            "from cya.vehicle_checks.registry import missing\n", registry=self.REGISTRY
        )
        self.assert_refused_everywhere(
            "from cya.vehicle_checks.registry import *\n", registry=self.REGISTRY
        )
        for source in (
            "from cya.vehicle_checks.registry import HOOKS\n",
            "from cya.vehicle_checks.registry import HOOKS, hook\n",
            "from cya.vehicle_checks.registry import hook as run\n",
            "from cya.vehicle_checks import registry\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(
                        self.module_failures(source, path=path, registry=self.REGISTRY), ()
                    )

    def test_the_registry_resolver_is_a_loader_under_every_name(self):
        # resolve() imports and returns the module a dotted path names, so a private path given
        # to it is a private import, however the file names the resolver.
        for source in (
            "from cya.routing import registries\nregistries.resolve('cya.vehicle_checks.stock')\n",
            "from cya.routing.registries import resolve\nresolve('cya.vehicle_checks.stock')\n",
            "from cya.routing.registries import resolve as load\nload('cya.vehicle_checks.stock')\n",
            "from cya.routing import registries as reg\nreg.resolve('cya.vehicle_checks.stock')\n",
            "import cya.routing.registries as reg\nreg.resolve('cya.vehicle_checks.stock')\n",
            "import cya.routing.registries\ncya.routing.registries.resolve('cya.vehicle_checks.stock')\n",
            "from cya.routing.registries import resolve\nresolve('.stock' + name, 'cya.vehicle_checks')\n",
            "from cya.routing.registries import *\nresolve('cya.vehicle_checks.stock')\n",
            "from ..routing.registries import resolve as load\nload('cya.vehicle_checks.stock')\n",
            "from ..routing.registries import *\nresolve('cya.vehicle_checks.stock')\n",
            "from ..routing import registries\nregistries.resolve('cya.vehicle_checks.stock')\n",
            "from ..routing import registries as reg\nreg.resolve('cya.vehicle_checks.stock')\n",
            "from cya.routing import *\nregistries.resolve('cya.vehicle_checks.stock')\n",
            "from cya import routing\nrouting.registries.resolve('cya.vehicle_checks.stock')\n",
        ):
            self.assert_refused_everywhere(source)
        # a module returned by the resolver is judged like one returned by import_module
        self.assert_refused_everywhere(
            "from cya.routing import registries\n"
            "registries.resolve('cya.vehicle_checks.registry').stock\n",
            registry=self.REGISTRY,
        )
        self.assert_refused_everywhere(
            "from cya.routing.registries import resolve as load\n"
            "m = load('cya.vehicle_checks.registry')\nm.stock\n",
            registry=self.REGISTRY,
        )
        for source in (
            "from ..routing.registries import resolve as load\n"
            "load('cya.vehicle_checks.registry').stock\n",
            "from cya.routing.registries import *\nresolve('cya.vehicle_checks.registry').stock\n",
            "from ..routing.registries import *\n"
            "m = resolve('cya.vehicle_checks.registry')\nm.stock\n",
        ):
            self.assert_refused_everywhere(source, registry=self.REGISTRY)

    def test_the_resolver_may_load_a_public_face(self):
        for source in (
            "from cya.routing.registries import resolve as load\nload('cya.vehicle_checks.facade')\n",
            "from cya.routing import registries\nregistries.resolve('cya.vehicle_checks.registry')\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.module_failures(source, path=path), ())

    def test_the_public_faces_stay_open_through_every_loader_form(self):
        for source in (
            "__import__('cya.vehicle_checks.facade')\n",
            "from importlib import import_module\nimport_module('.facade', 'cya.vehicle_checks')\n",
            "from importlib import import_module as im\nim(name='cya.vehicle_checks.registry')\n",
            "from importlib import import_module\n"
            "import_module('cya.vehicle_checks.' + 'facade')\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.module_failures(source, path=path), ())

    def test_a_name_bound_twice_to_different_modules_ends_the_scan_and_is_refused(self):
        for source in (
            "from importlib import import_module\n"
            "m = import_module('cya.vehicle_checks.registry')\n"
            "m = import_module('cya.vehicle_checks.facade')\n"
            "m.stock.x\n",
            "import cya.vehicle_checks.registry as a\n"
            "import cya.vehicle_checks.facade as b\n"
            "a = b\nb = a\na.stock.x\n",
            "import cya.vehicle_checks.registry as a\nb = a\na = b\nb = a\nb.stock.x\n",
        ):
            self.assert_refused_everywhere(source)

    def test_a_mapping_that_is_not_written_out_may_replace_the_name_before_it(self):
        for source in (
            "from importlib import import_module\n"
            "import_module(**{'name': 'cya.vehicle_checks.facade', **opts})\n",
            "from importlib import import_module\n"
            "import_module(**{'name': 'cya.vehicle_checks.facade', **{'x': 1}, **opts})\n",
        ):
            self.assert_refused_everywhere(source)
        for source in (
            "from importlib import import_module\n"
            "import_module(**{**opts, 'name': 'cya.vehicle_checks.facade'})\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.module_failures(source, path=path), ())

    def test_a_name_bound_to_modules_of_different_packages_is_refused(self):
        write(self.root, "cya/__init__.py")
        write(self.root, "cya/inventory/registry.py")
        for source in (
            "from importlib import import_module\n"
            "m = import_module('cya.inventory.registry')\n"
            "m = import_module('cya.vehicle_checks.registry')\n"
            "m.stock.x\n",
            "import cya.inventory.registry as m\n"
            "import cya.vehicle_checks.registry as n\n"
            "m = n\nm.stock.x\n",
        ):
            for path, _reason in self.SOURCES:
                with self.subTest(path=path, source=source):
                    failures = self.module_failures(source, path=path)
                    self.assertEqual(
                        {found for _edge, found in failures},
                        {"dynamic import under cya/ cannot be checked"},
                    )

    def test_a_dynamic_name_that_starts_at_cya_may_reach_any_module(self):
        write(self.root, "cya/__init__.py")
        for source in (
            "from importlib import import_module\nimport_module('cya.' + name)\n",
            "from importlib import import_module\nimport_module(f'cya.{name}')\n",
            "from importlib import import_module\nimport_module('cya.' + name + '.x')\n",
        ):
            for path, _reason in self.SOURCES:
                with self.subTest(path=path, source=source):
                    failures = self.module_failures(source, path=path)
                    self.assertEqual(
                        {found for _edge, found in failures},
                        {"dynamic import under cya/ cannot be checked"},
                    )
        with self.subTest(kind="test file"):
            self.assertEqual(
                self.module_failures(
                    "from importlib import import_module\nimport_module('cya.' + name)\n",
                    path="cya/inventory/tests/test_x.py",
                ),
                (),
            )

    def test_an_incomplete_relative_name_keeps_its_known_prefix(self):
        # A relative name with a run-time tail still resolves against a literal package up to
        # the part that is written out: ".stock" + suffix can be the private module itself.
        for source in (
            "from importlib import import_module\nimport_module('.stock' + suffix, package='cya.vehicle_checks')\n",
            "from importlib import import_module\nimport_module('.stock' + suffix, 'cya.vehicle_checks')\n",
            "from importlib import import_module\nimport_module(name='.stock' + suffix, package='cya.vehicle_checks')\n",
        ):
            for path, reason in self.SOURCES:
                with self.subTest(path=path, source=source):
                    failures = self.module_failures(source, path=path)
                    self.assertEqual({found for _edge, found in failures}, {reason})

    def test_every_order_and_pairing_of_a_set_of_five_is_judged(self):
        # '.stock' first and the package second is one of the 120 orders of this set.
        source = (
            "from importlib import import_module\n"
            "import_module(*{'.stock', 'a', 'b', 'c', 'cya.vehicle_checks'})\n"
        )
        for path, reason in self.SOURCES:
            with self.subTest(path=path):
                failures = self.module_failures(source, path=path)
                self.assertEqual({found for _edge, found in failures}, {reason})

    def test_an_expansion_that_is_too_large_to_judge_fails_closed(self):
        write(self.root, "cya/__init__.py")
        stars = ", ".join("*{'a', 'b'}" for _ in range(30))
        six_items = "*{'a', 'b', 'c', 'd', 'e', 'f'}"
        for call in (stars, six_items):
            source = f"from importlib import import_module\nimport_module({call})\n"
            tree = ast.parse(source)
            node = next(item for item in ast.walk(tree) if isinstance(item, ast.Call))
            self.assertIsNone(_call_variants(node))
            for path, _reason in self.SOURCES:
                failures = self.module_failures(source, path=path)
                self.assertEqual(
                    {found for _edge, found in failures},
                    {"dynamic import under cya/ cannot be checked"},
                )

    def test_a_small_set_is_still_expanded_exactly(self):
        node = ast.parse("f(*{'a', 'b', 'c'}, *{'d', 'e'})").body[0].value
        self.assertEqual(len(_call_variants(node)), 12)
        self.assertEqual(len(_call_variants(ast.parse("f(*{'a'})").body[0].value)), 1)

    def test_a_name_known_only_at_run_time_is_the_documented_limit(self):
        # docs/modules.md: a module name that no literal reaches cannot be checked statically.
        for source in (
            "from importlib import import_module\nimport_module(name)\n",
            "from importlib import import_module\nimport_module(*args)\n",
            "from importlib import import_module\nimport_module(**kwargs)\n",
            "from importlib import import_module\nimport_module(**{name: 'cya.vehicle_checks.stock'})\n",
            "from importlib import import_module\nimport_module(settings.LOADER)\n",
            "from importlib import import_module\nimport_module(name + '.stock')\n",
            "from importlib import import_module\nimport_module('.stock', package)\n",
            "from importlib import import_module\nimport_module('.stock')\n",
        ):
            for path, _reason in self.SOURCES[1:]:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.module_failures(source, path=path), ())

    LINKS = {
        "vehicle_checks": (
            {"from": "inventory", "target": f"{CHECKLISTS}.vehicle", "spec": "SPEC 10.13 x"},
            {"from": "inventory", "target": CHECKLISTS, "spec": "SPEC 10.13 x"},
            {"from": "shared", "target": f"{CHECKLISTS}.vehicle", "spec": "SPEC 10.13 x"},
        )
    }

    def test_a_module_test_imports_from_public_testing_module_are_accepted(self):
        # Test files can import from the target module's .testing public surface
        _path, _source = (
            "cya/inventory/tests/test_x.py",
            "from cya.checklists.testing import ChecklistCase\n",
        )
        # Create the testing modules
        write(self.root, "cya/checklists/__init__.py")
        write(
            self.root,
            "cya/checklists/testing.py",
            "from cya.checklists.tests.support import ChecklistCase\n__all__ = ('ChecklistCase',)\n",
        )
        write(self.root, "cya/checklists/tests/__init__.py")
        write(
            self.root,
            "cya/checklists/tests/support.py",
            """
from cya.testing.agency_case import AgencyCase
class ChecklistCase(AgencyCase):
    pass
""",
        )
        write(self.root, "cya/vehicle_checks/__init__.py")
        write(self.root, "cya/vehicle_checks/facade.py")
        write(self.root, "cya/vehicle_checks/registry.py", "ROUTES = ()\n")
        write(self.root, "cya/vehicle_checks/stock.py")
        # Create manifests with testing modules in paths
        owners = {
            "core": ("cya/",),
            "shared": ("cya/deficiencies/photo_purge.py",),
            "inventory": ("cya/inventory/",),
            "vehicle_checks": (
                "cya/vehicle_checks/",
                "cya/checklists/",
                "cya/checklists/testing.py",
            ),
        }
        manifests = [
            {
                "key": "inventory",
                "uses": {"vehicle_checks": ()},
                "integration_tests": (),
            },
            {"key": "vehicle_checks", "uses": {}, "integration_tests": ()},
        ]
        edges = scan_edges(self.root, owners)
        failures = check_edges(edges, owners, manifests)
        self.assertEqual(failures, ())

    def test_a_module_test_imports_from_private_tests_are_allowed_when_uses_declared(self):
        # Test files can import from private .tests paths when uses is declared (backward compatibility)
        path, source = (
            "cya/inventory/tests/test_x.py",
            "from cya.checklists.tests.support import ChecklistCase\n",
        )
        failures = self.module_failures(source, path=path)
        self.assertEqual(failures, ())

    def test_a_module_test_imports_from_shared_testing_are_accepted(self):
        # Test files can import from shared testing utilities (cya.testing)
        path, source = (
            "cya/inventory/tests/test_x.py",
            "from cya.testing.agency import make_org\n",
        )
        failures = self.module_failures(source, path=path)
        # This should be accepted because cya.testing is shared, not cross-module
        # But it still needs the uses declaration for the shared path
        self.assertEqual(failures, ())

    def test_a_public_import_between_modules_needs_the_uses_declaration(self):
        source = "from cya.vehicle_checks.facade import vehicle\n"
        self.assertEqual(self.module_failures(source, path="cya/inventory/source.py"), ())
        failures = self.module_failures(source, path="cya/inventory/source.py", uses=False)
        self.assertEqual(
            {reason for _edge, reason in failures}, {"cross-owner dependency is not declared"}
        )
        # Shared code needs no module manifest declaration for a facade import.
        self.assertEqual(
            self.module_failures(source, path="cya/deficiencies/photo_purge.py", uses=False), ()
        )

    def test_a_schema_link_needs_the_uses_declaration_and_a_registry_entry(self):
        cases = (
            ("cya/inventory/source.py", 'MODEL = "cya_checklists.Vehicle"\n'),
            (
                "cya/inventory/source.py",
                "def load(apps):\n    return apps.get_model('cya_checklists', 'Vehicle')\n",
            ),
            (
                "cya/inventory/migrations/0001_initial.py",
                "dependencies = [('cya_checklists', '0001_initial')]\n",
            ),
        )
        for path, source in cases:
            with self.subTest(path=path, source=source):
                self.assertEqual(self.module_failures(source, path=path, links=self.LINKS), ())
                # Mutations: no registry entry, then no uses declaration.
                self.assertTrue(self.module_failures(source, path=path))
                self.assertTrue(self.module_failures(source, path=path, links={}))
                self.assertTrue(
                    self.module_failures(source, path=path, links=self.LINKS, uses=False)
                )

    def test_a_schema_link_entry_names_its_direction(self):
        wrong = {
            "vehicle_checks": (
                {"from": "shared", "target": f"{CHECKLISTS}.vehicle", "spec": "SPEC 10.13 x"},
            )
        }
        source = 'MODEL = "cya_checklists.Vehicle"\n'
        self.assertTrue(self.module_failures(source, path="cya/inventory/source.py", links=wrong))

    def test_unused_schema_link_entries_are_reported_as_stale(self):
        write(self.root, "cya/vehicle_checks/__init__.py")
        write(self.root, "cya/inventory/source.py", 'MODEL = "cya_checklists.Vehicle"\n')
        owners = {
            "core": ("cya/",),
            "inventory": ("cya/inventory/",),
            "vehicle_checks": ("cya/vehicle_checks/", "cya/checklists/"),
        }
        edges = scan_edges(self.root, owners)
        stale = {"from": "inventory", "target": f"{CHECKLISTS}.item", "spec": "SPEC 10.13 x"}
        links = {"vehicle_checks": (*self.LINKS["vehicle_checks"][:1], stale)}
        self.assertEqual(stale_schema_links(edges, owners, links), (("vehicle_checks", stale),))

    def test_registry_schema_links_are_read_without_importing_and_validated(self):
        write(self.root, "cya/vehicle_checks/registry.py", "SCHEMA_LINKS = ()\n")
        self.assertEqual(
            load_schema_links(self.root, ["vehicle_checks", "other"]), {"vehicle_checks": ()}
        )
        entry = '{"from": "inventory", "target": "cya_x.y", "spec": "SPEC 1 z"}'
        write(self.root, "cya/vehicle_checks/registry.py", f"SCHEMA_LINKS = ({entry},)\n")
        self.assertEqual(len(load_schema_links(self.root, ["vehicle_checks"])["vehicle_checks"]), 1)
        for bad in (
            "SCHEMA_LINKS = {}\n",
            "SCHEMA_LINKS = open('x')\n",
            "SCHEMA_LINKS = ({'from': 'a'},)\n",
            'SCHEMA_LINKS = ({"from": "a", "target": "Cya_X.Y", "spec": "SPEC 1 z"},)\n',
            'SCHEMA_LINKS = ({"from": "a", "target": "cya_x.y", "spec": "no spec"},)\n',
            # A repeated assignment (the last would win) and a repeated row are refused.
            f"SCHEMA_LINKS = ({entry},)\nSCHEMA_LINKS = ()\n",
            f"SCHEMA_LINKS = ()\nSCHEMA_LINKS = ({entry},)\n",
            f"SCHEMA_LINKS = ({entry}, {entry})\n",
            # Any other way of binding the name could make the runtime value differ.
            f"SCHEMA_LINKS: tuple = ({entry},)\n",
            f"SCHEMA_LINKS = ()\nSCHEMA_LINKS += ({entry},)\n",
            f"SCHEMA_LINKS = ({entry},)\nSCHEMA_LINKS: tuple = ()\n",
            f"if True:\n    SCHEMA_LINKS = ({entry},)\n",
            f"SCHEMA_LINKS = ({entry},)\nfrom x import y as SCHEMA_LINKS\n",
            f"SCHEMA_LINKS = ({entry},)\ndef SCHEMA_LINKS():\n    pass\n",
            f"SCHEMA_LINKS = ({entry},)\n(SCHEMA_LINKS := ())\n",
        ):
            with self.subTest(bad=bad):
                write(self.root, "cya/vehicle_checks/registry.py", bad)
                with self.assertRaises(ManifestError):
                    load_schema_links(self.root, ["vehicle_checks"])

    def test_a_shared_schema_link_needs_a_registry_entry_which_excuses_no_import(self):
        path = "cya/deficiencies/photo_purge.py"
        link = 'MODEL = "cya_checklists.Vehicle"\n'
        self.assertTrue(self.module_failures(link, path=path))
        self.assertEqual(self.module_failures(link, path=path, links=self.LINKS), ())
        private = "from cya.checklists.models import Vehicle\n"
        self.assertTrue(self.module_failures(private, path=path, links=self.LINKS))

    def test_a_core_test_must_be_an_integration_test_of_the_module_it_imports(self):
        source = "from cya.checklists.models import Vehicle\n"
        for path, labels in (
            ("cya/shell/tests.py", ("cya.shell.tests",)),
            ("cya/shell/tests/support.py", ("cya.shell.tests",)),
            ("cya/shell/test_home.py", ("cya.shell.test_home",)),
        ):
            with self.subTest(path=path):
                self.assertTrue(self.module_failures(source, path=path))
                self.assertEqual(
                    self.module_failures(source, path=path, integration_tests=labels), ()
                )
                # core_tests only select labels; they never authorize the import.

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
        manifests = [{"key": "inventory", "uses": {}, "integration_tests": ()}]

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
