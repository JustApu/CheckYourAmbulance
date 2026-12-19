import os
import subprocess
import sys
import unittest
from pathlib import Path

from tools.module_contract import check_edges, owner_for_path, scan_edges, validate_manifests
from tools.module_ownership import (
    CONTRACT_TESTS,
    CORE_CONSUMES,
    CORE_LANE,
    CORE_PATHS,
    FULL_PATHS,
    MODULE_INSTALL_APPS,
    NEUTRAL_PATHS,
    SHARED_PATHS,
    TOOLING_PATHS,
    TRANSITIONAL_EXCEPTIONS,
)

ROOT = Path(__file__).resolve().parents[2]


def owners_for(manifests):
    owners = {
        "core": CORE_PATHS,
        "shared": SHARED_PATHS,
        "tooling": TOOLING_PATHS,
        "neutral": NEUTRAL_PATHS,
        "full": FULL_PATHS,
    }
    owners.update({manifest["key"]: manifest["paths"] for manifest in manifests})
    return owners


def repository_manifests():
    from cya.routing.catalog import MODULE_KEYS

    return validate_manifests(
        sorted((ROOT / "cya").glob("*/manifest.py")), root=ROOT, module_keys=MODULE_KEYS
    )


def git_paths():
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=False,
    )
    if result.returncode:
        raise AssertionError(
            f"git ls-files failed with {result.returncode}: {result.stderr.decode(errors='replace')}"
        )
    return tuple(path for path in result.stdout.decode("utf-8").split("\0") if path)


class ModuleOwnershipTests(unittest.TestCase):
    def test_every_tracked_path_has_exactly_one_owner(self):
        manifests = repository_manifests()
        owners = owners_for(manifests)
        failures = []
        for path in git_paths():
            try:
                owner = owner_for_path(path, owners)
            except ValueError as exc:
                failures.append(str(exc))
                continue
            if owner is None:
                failures.append(f"unowned tracked path: {path}")
        self.assertEqual(failures, [])

    def test_each_module_registry_imports_without_django(self):
        script = (
            "import sys; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "import cya.routing.registries; "
            "assert not any(name == 'django' or name.startswith('django.') for name in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", script],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_all_cross_owner_edges_are_declared_or_public_registry_edges(self):
        manifests = repository_manifests()
        owners = owners_for(manifests)
        edges = scan_edges(ROOT, owners)
        failures = check_edges(
            edges,
            owners,
            manifests,
            core_consumes=CORE_CONSUMES,
            transitional_exceptions=TRANSITIONAL_EXCEPTIONS,
        )
        summary = [
            (edge.source, edge.line, edge.kind, edge.import_path, reason)
            for edge, reason in failures[:100]
        ]
        self.assertEqual(summary, [], f"{len(failures)} undeclared edges; first findings: {summary}")

    def test_module_install_sets_match_migration_graph(self):
        script = (
            "import os, sys; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'cya.settings'); "
            "import django; django.setup(); "
            "from django.db.migrations.loader import MigrationLoader; "
            "apps = {app for app, _name in MigrationLoader(None, ignore_no_migrations=True).graph.nodes}; "
            f"expected = {MODULE_INSTALL_APPS!r}; "
            "assert {key: tuple(sorted(app for app in values if app in apps)) for key, values in expected.items()} "
            "== {key: tuple(sorted(values)) for key, values in expected.items()}"
        )
        environment = os.environ.copy()
        environment.setdefault("DJANGO_SETTINGS_MODULE", "cya.settings")
        result = subprocess.run(
            [sys.executable, "-I", "-c", script],
            cwd=ROOT,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
