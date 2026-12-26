"""Compare the vehicle-checks extraction with a clean baseline ref.

Run from a complete checkout with project requirements installed:
    python tools/check_vehicle_checks_equivalence.py origin/main
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

PROBE = r"""
import ast, inspect, json
import django
django.setup()
from django.urls import URLPattern, URLResolver, get_resolver, resolve, reverse
from django.urls.exceptions import NoReverseMatch
from cya.routing import modules, registries
from cya.testing.truncation import TEST_TRUNCATE_TABLES
from cya.view_as import routes
from tools import audit_enforcement

def callback_name(callback):
    return callback.__module__ + "." + getattr(callback, "__qualname__", callback.__class__.__qualname__)

def url_patterns(patterns, prefix=""):
    found = {}
    for item in patterns:
        part = getattr(item.pattern, "_route", None) or str(item.pattern)
        path = prefix + part
        if isinstance(item, URLResolver):
            found.update(url_patterns(item.url_patterns, path))
        elif isinstance(item, URLPattern) and item.name:
            found[item.name] = (path, callback_name(item.callback))
    return found

def call_names(source):
    tree = ast.parse(source)
    return [
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id.startswith("ensure_default_")
    ]

patterns = url_patterns(get_resolver().url_patterns)
reverse_samples = {}
for name in sorted(patterns):
    try:
        path = reverse(name)
        match = resolve(path)
    except NoReverseMatch:
        continue
    reverse_samples[name] = (path, match.url_name, callback_name(match.func))

from cya.routing import provisioning
seed_order = call_names(inspect.getsource(provisioning))
for dotted_path in registries.ordered_values("ORGANIZATION_SEEDERS"):
    seeder = registries.resolve(dotted_path)
    nested_calls = call_names(inspect.getsource(seeder))
    seed_order.extend(nested_calls or [dotted_path.rsplit(".", 1)[-1]])

targets = {
    "USER": "cya.accounts.models.User",
    "ORGANIZATION": "cya.accounts.models.Organization",
    "COMMAND_RECEIPT": "cya.routing.models.CommandReceipt",
    **dict(registries.merged_mapping("AUDIT_TARGET_MODELS")),
}
for target, model in {
    "DEFICIENCY": "cya.deficiencies.models.Deficiency",
    "DEFICIENCY_PHOTO": "cya.deficiencies.models.DeficiencyPhoto",
    "STORED_FILE": "cya.deficiencies.models.StoredFile",
}.items():
    targets.setdefault(target, model)
print(json.dumps({
    "route_marks": dict(routes.ROUTE_MARKS),
    "url_route_names": sorted(routes.URL_ROUTE_NAMES),
    "websocket_route_names": sorted(routes.WEBSOCKET_ROUTE_NAMES),
    "offboarding_marks": sorted(routes.READABLE_WHILE_OFFBOARDING),
    "module_route_marks": dict(modules.ROUTE_MODULES),
    # A baseline from before issue #805 has no shared marks.
    "shared_marks": {
        mark: sorted(keys) for mark, keys in getattr(modules, "SHARED", {}).items()
    },
    "audit_targets": targets,
    "table_classes": {
        "append_only": sorted(audit_enforcement.APPEND_ONLY),
        "versioned": sorted(audit_enforcement.VERSIONED),
        "mutable": sorted(audit_enforcement.MUTABLE),
    },
    "truncate_order": list(TEST_TRUNCATE_TABLES),
    "seeder_order": seed_order,
    "url_patterns": patterns,
    "reverse_samples": reverse_samples,
}, sort_keys=True))
"""


def probe(root: Path) -> dict:
    env = os.environ.copy()
    env.setdefault("CYA_SECRET_KEY", "vehicle-checks-equivalence-only")
    env.setdefault("CYA_DB_USER", "equivalence")
    env.setdefault("CYA_DB_PASSWORD", "equivalence")
    data_root = os.path.abspath(os.path.join(tempfile.gettempdir(), "cya-equivalence"))
    env.setdefault("CYA_PHOTO_STORE_ROOT", os.path.join(data_root, "store"))
    env.setdefault("CYA_PHOTO_ARCHIVE_CONFIG", os.path.join(data_root, "rclone.conf"))
    env.setdefault("CYA_PHOTO_RCLONE_BINARY", os.path.join(data_root, "rclone"))
    env.setdefault("CYA_PHOTO_PURGE_SPOOL_ROOT", os.path.join(data_root, "purge"))
    env.setdefault("CYA_PHOTO_RESTORE_STATE_ROOT", os.path.join(data_root, "restore"))
    env["DJANGO_SETTINGS_MODULE"] = "cya.settings"
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


def route_marks_kept(before: dict, after: dict, shared: dict) -> bool:
    """Every baseline route keeps its mark, or has a shared mark that still includes that module.

    A record that other modules also use gets a shared mark (issue #805). Whoever had the route
    before has it still; any other change of a mark is a difference.
    """
    return all(
        route in after and (after[route] == mark or mark in shared.get(after[route], ()))
        for route, mark in before.items()
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_ref", nargs="?", default="origin/main")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    try:
        archive = subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "archive", args.base_ref],
            cwd=repo,
            check=True,
            capture_output=True,
        ).stdout
    except subprocess.CalledProcessError:
        remote_ref = args.base_ref.removeprefix("origin/")
        subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={repo}",
                "fetch",
                "--no-tags",
                "--depth=1",
                "origin",
                remote_ref,
            ],
            cwd=repo,
            check=True,
        )
        archive = subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "archive", "FETCH_HEAD"],
            cwd=repo,
            check=True,
            capture_output=True,
        ).stdout
    with tempfile.TemporaryDirectory(prefix="cya-equivalence-") as temporary:
        baseline_root = Path(temporary)
        with tarfile.open(fileobj=BytesIO(archive), mode="r:") as bundle:
            bundle.extractall(baseline_root, filter="data")
        before = probe(baseline_root)
        after = probe(repo)

    def baseline_mapping(left, right):
        """Every baseline key keeps its value; a feature may add new module keys."""
        return all(key in right and right[key] == value for key, value in left.items())

    def baseline_set(left, right):
        """Every baseline member is still present; a feature may add module members."""
        return set(left) <= set(right)

    def baseline_order(left, right):
        """Baseline members keep their relative order; additions may appear anywhere."""
        remaining = iter(right)
        return all(any(candidate == item for candidate in remaining) for item in left)

    checks = (
        ("view-as route marks", "route_marks", baseline_mapping),
        ("HTTP URL route names", "url_route_names", baseline_set),
        ("websocket route names", "websocket_route_names", baseline_set),
        ("offboarding marks", "offboarding_marks", baseline_set),
        (
            "module route marks",
            "module_route_marks",
            lambda old, new: route_marks_kept(old, new, after["shared_marks"]),
        ),
        ("audit targets", "audit_targets", baseline_mapping),
        (
            "audit table classes",
            "table_classes",
            lambda old, new: all(baseline_set(old[kind], new[kind]) for kind in old),
        ),
        ("ordered truncation list", "truncate_order", baseline_order),
        ("organization seeder order", "seeder_order", baseline_order),
        ("URL patterns and callbacks", "url_patterns", baseline_mapping),
        ("reverse/resolve samples", "reverse_samples", baseline_mapping),
    )
    failed = False
    for title, key, preserved in checks:
        equal = preserved(before[key], after[key])
        count = len(after[key])
        print(f"{title}: {'no difference' if equal else 'DIFFERENCE'} ({count})")
        failed |= not equal
    if failed:
        print("equivalence check failed", file=sys.stderr)
        return 1
    print(
        f"URL patterns checked: {len(after['url_patterns'])}; "
        f"reverse/resolve samples: {len(after['reverse_samples'])}"
    )
    print("all equivalence checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
