# Module boundaries and registries

This document describes the repository's current module contract. The catalogue in
`cya/routing/catalog.py` defines stable module keys, labels, inventory metadata, and route marks
without importing Django. Each installed module may expose a Django-free `cya.<key>.registry`.
Core collects those registries in catalogue order through `cya.routing.registries`; registry
imports are checked not to load Django. Optional modules without a registry are skipped.

## Registration surfaces

Registries expose plain data for routes, view-as access, actions, notification events, command
apps and jobs, combined-module marks, audit target models and table classifications, test
truncation order, URL configurations, organization seeders, route fixtures, schema links, role
guards, role bootstrap hooks, and navigation access. Values that need application imports use
dotted paths and are resolved only when the integration runs. Duplicate keys or marks fail
collection instead of silently overriding another module.

Inventory's `cya.inventory.facade` exposes grant, access, and role helpers to its registry and
to other modules. Core reaches Inventory only through the collected registry hooks. Inventory
migration dependencies and Django app installation remain intact; module ownership does not imply
optional installation.

## Test support

Each module exposes a `cya.<key>.testing` module that re-exports test fixtures and helpers
that other modules' tests may import. This is a public surface; test files should import from
`cya.<key>.testing` rather than from `cya.<key>.tests.support` or other test-specific paths.

Test files owned by modules may import from the public test-support surface of any module.
They may not import from private paths (e.g., `cya.<key>.tests.support`, `cya.<key>.tests.test_*`)
of other modules.

Production code may not import from any module's `testing` module. The edge scanner enforces
this by rejecting imports from test paths into the testing module.

## Manifests and ownership

Each module manifest is a literal `MANIFEST` dictionary at `cya/<key>/manifest.py`. The static
loader in `tools/module_contract.py` parses it with Python's AST and `ast.literal_eval`; it does
not execute module code. It validates paths, tests, documents, UI routes, migration inputs, host
checks, and declared consumes relationships. `tools/module_ownership.py` is also literal metadata:
it assigns repository paths to core, shared, tooling, neutral, full-suite, and module owners and
records permitted core consumers and transitional dependencies.

The edge scanner checks Python imports, explicit dotted imports, Django model lookups and model
strings, migration dependencies, and template includes/extends. Cross-owner dependencies must
be represented by a module's `consumes` entry or an explicit transitional exception. Core imports
from core into a module must use its registry; module-to-module calls use the provider facade or
registry. The ownership tests also check each path has one
most-specific owner, module registries import without Django, and module app labels agree with
the migration graph.

## Test routing

Module manifests are the source for focused module test labels, core integration tests, serial
host checks, UI harnesses, and migration test inputs. `tools/ci_lanes.py` consumes the Inventory
manifest to derive `INVENTORY_LABELS`, and tests assert the derived labels match the configured
Inventory lane. The lane selects tests only: all module apps remain installed in every agency's
Django project and migrations continue to run through the shared graph.

When adding a module, register its key in the catalogue and provide its literal manifest and
registry. Keep ownership declarations and consumers explicit, add focused boundary and routing
tests, and update this guide when the contract changes.
