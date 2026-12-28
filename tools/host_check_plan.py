#!/usr/bin/env python3
"""Print the host checks a change needs: advisory, offline, and never run by CI (issue #725).

Before a merge, a test host runs only what CI does not (issue #823, owner decision 2026-12-27).
CI runs the test suites, the module-alone runs, the static checks and the equivalence check on the
pull request's head, so this plan never repeats them.

Reads changed paths (both names of a rename) one per line on standard input, the way
tools/ci_lanes.py does, and prints a checklist for an operator or agent to run on a test host.
Nothing here connects to a host or changes one; no CI job calls it.

- A changed migration, code that a migration imports, the migrate command or a dependency needs
  the migration round trips and the audit verification after them.
- A module registry, the code that collects the registries, the audit enforcement tool or the
  schema inspector needs the audit verification.
- A changed deployment file needs a trial on a throwaway host before the release that ships it.
- Anything else needs no host check before a merge.
- A list that may be incomplete needs every step above.
- ``--release`` prints the full host validation, whatever changed.

Usage: tools/host_check_plan.py [--release] [--changed-files N | --complete] [--query-failed]
       < paths

A count is trustworthy with --changed-files, or --complete for a local `git diff --name-only`.
"""

import argparse
import re
import sys

if __package__:
    from . import ci_lanes
else:  # Executed directly as ``python tools/host_check_plan.py``.
    import ci_lanes

MANAGE = "local/venv/bin/python manage.py"
RUNBOOK = "docs/deployment-runbook.md"
MIGRATION_RUNNER = re.compile(
    r"^(?:cya/routing/migration_reset\.py|cya/routing/management/commands/migrate\.py"
    r"|cya/routing/management/commands/migrate_agencies\.py|cya/core/db\.py|requirements/.+)$"
)
AUDIT_PATH = re.compile(
    r"^(?:cya/[A-Za-z_][A-Za-z0-9_]*/registry\.py|cya/routing/registries\.py"
    r"|cya/core/audit_schema\.py|tools/audit_enforcement\.py)$"
)
DEPLOYMENT_PATH = re.compile(r"^deploy/.+")


def _step(step_id, text, command=None):
    return {"id": step_id, "text": text, "command": command}


ROUND_TRIPS = _step(
    "round-trips",
    "Migration round trips on synthetic databases: take every app to zero and forward again, and "
    "compare the schema digest with a fresh database. Reverse each changed migration with rows in "
    "the tables it changes.",
    f"{MANAGE} migrate <app> <previous migration>; {MANAGE} migrate <app>",
)
AUDIT = _step(
    "audit",
    "Audit verification, after any round trip.",
    f"{MANAGE} verify_audit_schema; {MANAGE} verify_audit_runtime",
)
DEPLOYMENT = _step(
    "deployment",
    "Try the changed deployment files on a throwaway host before the release that ships them "
    f"(see {RUNBOOK}). The merge need not wait for it.",
)


def _changes_migrations(path):
    return bool(
        ci_lanes.MIGRATION_PATH.match(path)
        or path in ci_lanes.MIGRATION_IMPORTS
        or MIGRATION_RUNNER.match(path)
    )


def _pre_merge(reason, steps):
    return {"scope": "pre-merge", "reason": reason, "steps": tuple(steps)}


def plan(paths, *, release=False, query_failed=False, changed_files=None):
    """Return {"scope", "reason", "steps"} for the changed paths."""
    paths = {path.strip() for path in paths if path.strip()}
    if release:
        return {
            "scope": "full",
            "reason": "a release candidate always gets the full host validation",
            "steps": (
                _step(
                    "full-validation",
                    "Run the full host validation: every module's checks, the whole suite, every "
                    f"migration round trip and the audit verification (see {RUNBOOK}).",
                    f"{MANAGE} test cya --noinput",
                ),
            ),
        }
    count = ci_lanes.parse_count(changed_files)
    # A changed file supplies one path, or two for a rename, so a count outside that range means that
    # the list and the count do not describe the same change.
    if (
        query_failed
        or not paths
        or count is None
        or not 0 <= count < ci_lanes.FILE_LIST_LIMIT
        or not count <= len(paths) <= 2 * count
    ):
        return _pre_merge(
            "the changed-file list may be missing or incomplete", (ROUND_TRIPS, AUDIT, DEPLOYMENT)
        )
    # Documentation and other neutral paths are not checked on a host, wherever they are.
    paths = {path for path in paths if not ci_lanes._neutral(path)}
    migrations = any(map(_changes_migrations, paths))
    steps, reasons = [], []
    if migrations:
        steps.append(ROUND_TRIPS)
        reasons.append("migrations or what they run with")
    if migrations or any(map(AUDIT_PATH.match, paths)):
        steps.append(AUDIT)
        if not migrations:
            reasons.append("an audit registration")
    if any(map(DEPLOYMENT_PATH.match, paths)):
        steps.append(DEPLOYMENT)
        reasons.append("deployment files")
    if not steps:
        return {"scope": "none", "reason": "CI covers every changed path", "steps": ()}
    return _pre_merge("changed: " + ", ".join(reasons), steps)


def render(result):
    lines = [f"Host check plan ({result['scope']}): {result['reason']}"]
    if not result["steps"]:
        lines.append("No host check is needed.")
    for number, step in enumerate(result["steps"], start=1):
        lines.append(f"{number}. [{step['id']}] {step['text']}")
        if step["command"]:
            lines.append(f"   {step['command']}")
    if result["scope"] != "full":
        lines.append("CI must have passed at the same head; this plan does not repeat its checks.")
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
