import subprocess
import sys
import unittest
from pathlib import Path

from tools.module_contract import (
    check_edges,
    load_schema_links,
    owner_for_path,
    scan_edges,
    stale_exceptions,
    stale_schema_links,
    validate_manifests,
)
from tools.module_ownership import (
    CORE_CONSUMES,
    CORE_PATHS,
    FULL_CONSUMES,
    FULL_PATHS,
    MODULE_APP_ROOTS,
    MODULE_FULL_USES,
    NEUTRAL_PATHS,
    SHARED_CONSUMES,
    SHARED_PATHS,
    TOOLING_CONSUMES,
    TOOLING_PATHS,
    TRANSITIONAL_EXCEPTIONS,
)

ROOT = Path(__file__).resolve().parents[2]

# Registry names whose values are dotted paths that core resolves and calls.
HOOK_NAMES = (
    "ORGANIZATION_SEEDERS",
    "ROLE_GUARDS",
    "ROLE_BOOTSTRAP",
    "WORKSPACE_NAVIGATION",
    "ADMINISTRATION_OFFERED",
    "ADMINISTRATION_PAGES",
    "AFTER_COMMAND",
    "HOME_PANELS",
    "TROUBLESHOOT_SECTIONS",
    "LIVE_UPDATE_AUTHORIZERS",
    "NOTIFICATION_RECIPIENTS",
    "NOTIFICATION_VISIBILITY",
    "NOTIFICATION_VISIBILITY_BATCH",
    "ZONE_CHANGE",
    "VEHICLE_RECORDS",
    "ASSET_RECORDS",
)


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
            f"git ls-files failed with {result.returncode}: "
            f"{result.stderr.decode(errors='replace')}"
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

    def undeclared_edges(self, **kwargs):
        manifests = repository_manifests()
        owners = owners_for(manifests)
        return check_edges(
            scan_edges(ROOT, owners),
            owners,
            manifests,
            core_consumes=CORE_CONSUMES,
            module_full_uses=MODULE_FULL_USES,
            schema_links=load_schema_links(ROOT, [m["key"] for m in manifests]),
            full_consumes=FULL_CONSUMES,
            tooling_consumes=TOOLING_CONSUMES,
            shared_consumes=SHARED_CONSUMES,
            **kwargs,
        )

    def test_every_schema_link_is_used_by_a_scanned_edge(self):
        manifests = repository_manifests()
        owners = owners_for(manifests)
        links = load_schema_links(ROOT, [manifest["key"] for manifest in manifests])
        self.assertEqual(stale_schema_links(scan_edges(ROOT, owners), owners, links), ())

    def test_all_cross_owner_edges_are_declared_or_use_a_public_face(self):
        failures = self.undeclared_edges(transitional_exceptions=TRANSITIONAL_EXCEPTIONS)
        summary = [
            (edge.source, edge.line, edge.kind, edge.import_path, reason)
            for edge, reason in failures[:100]
        ]
        self.assertEqual(
            summary, [], f"{len(failures)} undeclared edges; first findings: {summary}"
        )

    def test_the_transitional_exception_list_is_empty(self):
        self.assertEqual(TRANSITIONAL_EXCEPTIONS, ())

    def test_every_transitional_exception_still_excuses_an_import(self):
        self.assertEqual(
            stale_exceptions(self.undeclared_edges(), TRANSITIONAL_EXCEPTIONS),
            (),
            "remove these entries from TRANSITIONAL_EXCEPTIONS",
        )

    def test_the_ambulance_checks_apps_belong_to_their_module(self):
        owners = owners_for(repository_manifests())
        for app in MODULE_APP_ROOTS["vehicle_checks"]:
            with self.subTest(app=app):
                path = f"cya/{app.removeprefix('cya_')}/apps.py"
                self.assertEqual(owner_for_path(path, owners), "vehicle_checks")

    def test_registered_hooks_point_into_their_own_facade(self):
        from cya.routing.registries import collect

        for name in HOOK_NAMES:
            for key, value in collect(name):
                if hasattr(value, "values"):
                    paths = tuple(value.values())
                else:
                    paths = (value,) if isinstance(value, str) else tuple(value)
                for path in paths:
                    with self.subTest(hook=name, path=path):
                        self.assertTrue(path.startswith(f"cya.{key}.facade."), path)


if __name__ == "__main__":
    unittest.main()
