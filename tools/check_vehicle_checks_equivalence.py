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
    return callback.__module__ + \".\" + getattr(callback, \"__qualname__\", callback.__class__.__qualname__)

def url_patterns(patterns, prefix=\"\"):
    found = {}
    for item in patterns:
        part = getattr(item.pattern, \"_route\", None) or str(item.pattern)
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
        and node.func.id.startswith(\"ensure_default_\")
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
for _module, seeder in registries.registered_objects(\"ORGANIZATION_SEEDERS\"):
    seed_order.extend(call_names(inspect.getsource(seeder)))

targets = dict(registries.merged_mapping(\"AUDIT_TARGET_MODELS\"))
if not targets:
    targets = {
        \"DEFICIENCY\": \"cya.deficiencies.models.Deficiency\",
        \"DEFICIENCY_PHOTO\": \"cya.deficiencies.models.DeficiencyPhoto\",
        \"STORED_FILE\": \"cya.deficiencies.models.StoredFile\",
    }
print(json.dumps({
    \"route_marks\": dict(routes.ROUTE_MARKS),
    \"module_route_marks\": dict(modules.ROUTE_MODULES),
    \"audit_targets\": targets,
    \"table_classes\": {
        \"append_only\": sorted(audit_enforcement.APPEND_ONLY),
        \"versioned\": sorted(audit_enforcement.VERSIONED),
        \"mutable\": sorted(audit_enforcement.MUTABLE),
    },
    \"truncate_order\": list(TEST_TRUNCATE_TABLES),
    \"seeder_order\": seed_order,
    \"url_patterns\": patterns,
    \"reverse_samples\": reverse_samples,
}, sort_keys=True))
"""

def probe(root: Path) -> dict:
    env = os.environ.copy()
    env.setdefault("CYA_SECRET_KEY", "vehicle-checks-equivalence-only")
    env["DJANGO_SETTINGS_MODULE"] = "cya.settings"
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_ref", nargs="?", default="origin/main")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    try:
        archive = subprocess.run(
            ["git", "archive", args.base_ref],
            cwd=repo,
            check=True,
            capture_output=True,
        ).stdout
    except subprocess.CalledProcessError:
        remote_ref = args.base_ref.removeprefix("origin/")
        subprocess.run(
            ["git", "fetch", "--no-tags", "--depth=1", "origin", remote_ref],
            cwd=repo,
            check=True,
        )
        archive = subprocess.run(
            ["git", "archive", "FETCH_HEAD"],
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
    checks = (
        ("view-as route marks", ("route_marks",)),
        ("HTTP URL route names", ("url_route_names",)),
        ("websocket route names", ("websocket_route_names",)),
        ("offboarding marks", ("offboarding_marks",)),
        ("module route marks", ("module_route_marks",)),
        ("audit targets", ("audit_targets",)),
        ("audit table classes", ("table_classes",)),
        ("ordered truncation list", ("truncate_order",)),
        ("organization seeder order", ("seeder_order",)),
        ("URL patterns and callbacks", ("url_patterns",)),
        ("reverse/resolve samples", ("reverse_samples",)),
    )
    failed = False
    for title, keys in checks:
        equal = all(before[key] == after[key] for key in keys)
        count = len(after[keys[0]])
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
