#!/usr/bin/env python3
"""Print the host checks a change needs: advisory, offline, and never run by CI (issue #725).

Reads changed paths (both names of a rename) one per line on standard input, the way
tools/ci_lanes.py does, and prints a checklist for an operator or agent to run on a test host.
Nothing here connects to a host or changes one; no CI job calls it.

- A change inside one module's paths, or in several, needs that module's checks only: the Django
  checks, the migration check, a per-app migration round trip for changed migrations, the audit
  verification when a registry or a migration changed, and a serial run of the module's declared
  ``host_checks.serial`` labels (its lane labels when it declares none). Another module's apps and
  labels are listed only when that module declares it uses the changed provider.
- Core, shared, tooling, full-suite and unowned paths, deployment files, requirements, settings,
  a module manifest, an invalid module contract, a list that may be incomplete, and ``--release``
  need the full host validation.
- Documentation and repository metadata need no host check.

Usage: tools/host_check_plan.py [--release] [--changed-files N | --complete] [--query-failed]
       < paths

Without a trustworthy count (--changed-files, or --complete for a local `git diff --name-only`) the
plan is the full host validation, as the classifier fails closed for a list that may be truncated.
"""

import argparse
import re
import sys

if __package__:
    from . import ci_lanes
else:  # Executed directly as ``python tools/host_check_plan.py``.
    import ci_lanes

MANAGE = "local/venv/bin/python manage.py"
FULL_REFERENCE = "docs/deployment-runbook.md"
INSTALL_GRAPH_TEST = "cya.tests.test_module_installation_contract"
REGISTRY_PATH = re.compile(r"^cya/[A-Za-z_][A-Za-z0-9_]*/registry\.py$")


def _step(step_id, text, command=None):
    return {"id": step_id, "text": text, "command": command}


def _full_plan(reason):
    return {
        "scope": "full",
        "modules": (),
        "reason": reason,
        "steps": (
            _step(
                "full-validation",
                "Run the full host validation: every module's checks, the whole suite, every "
                f"migration round trip and the audit verification (see {FULL_REFERENCE}).",
                f"{MANAGE} test cya --noinput",
            ),
        ),
    }


def _none_plan(reason):
    return {"scope": "none", "modules": (), "reason": reason, "steps": ()}


def _app_label(path):
    match = ci_lanes.MIGRATION_APP.match(path)
    return f"cya_{match.group(1)}" if match else None


def plan(paths, *, release=False, query_failed=False, changed_files=None, root=None):
    """Return {"scope", "modules", "reason", "steps"} for the changed paths."""
    paths = sorted({p.strip() for p in paths if p.strip()})
    if release:
        return _full_plan("a release candidate always gets the full host validation")
    count = ci_lanes.parse_count(changed_files)
    if query_failed or not paths or count is None or not 0 <= count < ci_lanes.FILE_LIST_LIMIT:
        return _full_plan("the changed-file list may be missing or incomplete")
    contract, error = ci_lanes.load_contract(root)
    if error is not None:
        return _full_plan(f"module contract invalid ({type(error).__name__})")
    try:
        owners = {path: contract.owner(path) for path in paths}
    except ci_lanes.ManifestError as error:
        return _full_plan(f"module ownership invalid ({type(error).__name__})")

    modules = []
    for path, owner in owners.items():
        if ci_lanes.MANIFEST_PATH.match(path):
            return _full_plan("a module manifest changed; its lane is not trusted from itself")
        if ci_lanes._neutral(path):
            continue
        if owner in contract.modules:
            modules.append(owner)
        else:
            return _full_plan(f"a path outside the modules changed (owner: {owner or 'none'})")
    modules = tuple(dict.fromkeys(modules))
    if not modules:
        return _none_plan("documentation and repository metadata only")

    module_paths = [path for path, owner in owners.items() if owner in contract.modules]
    migrations = [path for path in module_paths if ci_lanes.MIGRATION_PATH.match(path)]
    registries = [path for path in module_paths if REGISTRY_PATH.match(path)]
    steps = [
        _step("check", "Django system checks.", f"{MANAGE} check --fail-level WARNING"),
        _step(
            "makemigrations",
            "No model change is missing a migration.",
            f"{MANAGE} makemigrations --check --dry-run",
        ),
    ]
    apps = tuple(dict.fromkeys(filter(None, (_app_label(path) for path in migrations))))
    for app in apps:
        steps.append(
            _step(
                f"round-trip-{app}",
                f"Migration round trip for {app} only: migrate back to its previous migration "
                "and forward again, and compare the schema digest before and after.",
                f"{MANAGE} migrate {app} <previous migration>; {MANAGE} migrate {app}",
            )
        )
    dependents = []
    for path in migrations:
        for other in contract.dependent_modules(owners[path], _app_label(path)):
            labels = contract.migration_labels(other)
            if labels and other not in dependents:
                dependents.append(other)
                steps.append(
                    _step(
                        f"dependent-migrations-{other}",
                        f"A migration the {other} module's apps depend on changed: run only "
                        f"the {other} module's own migration tests, serially.",
                        f"{MANAGE} test {' '.join(labels)} --noinput",
                    )
                )
    if migrations:
        steps.append(
            _step(
                "install-graph-contract",
                "The module install sets still match the live migration graph (a changed "
                "migration can change which apps another module depends on).",
                f"{MANAGE} test {INSTALL_GRAPH_TEST} --noinput",
            )
        )
    if migrations or registries:
        steps.append(
            _step(
                "audit",
                "Audit verification: a registry's audit tables or a migration changed.",
                f"{MANAGE} verify_audit_schema; {MANAGE} verify_audit_runtime",
            )
        )
    for key in modules:
        manifest = contract.modules[key]
        labels = manifest["host_checks"]["serial"] or contract.lane_labels(key)
        steps.append(
            _step(
                f"serial-{key}",
                f"Run the {key} module's host checks serially (no --parallel).",
                f"{MANAGE} test {' '.join(labels)} --noinput",
            )
        )
    for key, manifest in contract.modules.items():
        if key in modules:
            continue
        declared = tuple(
            label for provider in modules for label in manifest["uses"].get(provider, ())
        )
        if declared:
            steps.append(
                _step(
                    f"uses-{key}",
                    f"The {key} module declares that it uses a changed module; run only the "
                    "tests it declares for it.",
                    f"{MANAGE} test {' '.join(dict.fromkeys(declared))} --noinput",
                )
            )
    return {
        "scope": "module",
        "modules": modules,
        "reason": "changes are inside " + ", ".join(modules),
        "steps": tuple(steps),
    }


def render(result):
    lines = [f"Host check plan ({result['scope']}): {result['reason']}"]
    if not result["steps"]:
        lines.append("No host check is needed.")
    for number, step in enumerate(result["steps"], start=1):
        lines.append(f"{number}. [{step['id']}] {step['text']}")
        if step["command"]:
            lines.append(f"   {step['command']}")
    lines.append("This plan is advisory: it runs nothing and no CI job calls it.")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--release", action="store_true", help="a release candidate: full plan")
    parser.add_argument("--query-failed", action="store_true")
    parser.add_argument("--changed-files", help="the PR's total changed-file count")
    parser.add_argument(
        "--complete",
        action="store_true",
        help="the list is the whole change, as from a local `git diff --name-only`",
    )
    args = parser.parse_args(argv)
    paths = [] if args.query_failed else sys.stdin.read().splitlines()
    if args.complete and args.changed_files is None:
        args.changed_files = len([path for path in paths if path.strip()])
    result = plan(
        paths,
        release=args.release,
        query_failed=args.query_failed,
        changed_files=args.changed_files,
    )
    sys.stdout.write(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
