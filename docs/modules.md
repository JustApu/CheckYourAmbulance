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
guards, role bootstrap hooks, navigation access, after-command hooks, home panels, troubleshooting
sections, live-update authorizers, notification recipients, and zone changes. Values that need
application imports use dotted paths and are resolved only when the integration runs. Duplicate
keys or marks fail collection instead of silently overriding another module.

Inventory's `cya.inventory.facade` exposes grant, access, and role helpers to its registry and
to other modules. Core reaches Inventory only through the collected registry hooks. Inventory
migration dependencies and Django app installation remain intact; module ownership does not imply
optional installation.

## Manifests and ownership

Each module manifest is a literal `MANIFEST` dictionary at `cya/<key>/manifest.py`. The static
loader in `tools/module_contract.py` parses it with Python's AST and `ast.literal_eval`; it does
not execute module code. It validates paths, tests, documents, UI routes, migration inputs, host
checks, and declared consumes relationships. `tools/module_ownership.py` is also literal metadata:
it assigns repository paths to core, shared, tooling, neutral, full-suite, and module owners and
records permitted core and full-suite consumers and transitional dependencies.

The edge scanner checks Python imports, explicit dotted imports, Django model lookups and model
strings, migration dependencies, and template includes/extends. The rules for a runtime import are:

- Core imports only `cya.<key>.registry`. Everything else it needs from a module is a hook that
  the registry names and `cya.routing.registries` resolves.
- A module, or the shared stored-file code, imports another module only through
  `cya.<key>.facade` or `cya.<key>.registry`. A `consumes` entry does not excuse a private import.
- A registered hook points into its own module's facade.

Schema links (model strings and migration dependencies), template includes and test imports need a
declaration instead: the module's `consumes`, the core, shared, full-suite or tooling consumers in
`tools/module_ownership.py`, or, for a core test, its label in the `core_tests` of the module it
imports.

`TRANSITIONAL_EXCEPTIONS` lists the runtime imports that still break these rules while
[issue #724](https://github.com/JustApu/CheckYourAmbulance/issues/724) removes them. The list only
shrinks: a new private import fails the ownership tests, and so does an entry that no longer
excuses one. The ownership tests also check that each path has one most-specific owner, module
registries import without Django, and module app labels agree with the migration graph.

## Test routing

Module manifests are the source for focused module test labels, core integration tests, serial
host checks, UI harnesses, and migration test inputs. `tools/ci_lanes.py` consumes the Inventory
manifest to derive `INVENTORY_LABELS`, and tests assert the derived labels match the configured
Inventory lane. The lane selects tests only: all module apps remain installed in every agency's
Django project and migrations continue to run through the shared graph.

When adding a module, register its key in the catalogue and provide its literal manifest and
registry. Keep ownership declarations and consumers explicit, add focused boundary and routing
tests, and update this guide when the contract changes.
