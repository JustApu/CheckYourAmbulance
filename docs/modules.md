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
sections, live-update authorizers, notification recipients, notification visibility hooks (which let core ask an event's owner whether a held digest row is still visible to its recipient), zone changes, the vehicles and readings that the maintenance records use (`VEHICLE_RECORDS`), the service vendors that they name (`VENDOR_RECORDS`), and a module's tab in the app navigation with the hook that says who sees it (`WORKSPACE_TABS`). Values that need
application imports use dotted paths and are resolved only when the integration runs. Duplicate
keys or marks fail collection instead of silently overriding another module.

Inventory's `cya.inventory.facade` exposes grant, access, and role helpers to its registry and
to other modules. Core reaches Inventory only through the collected registry hooks. Every service
installs every module; module ownership does not imply optional installation.

## Shared records and links between modules

Two apps let each module's tables be built without the other's
([issue #720](https://github.com/JustApu/CheckYourAmbulance/issues/720)):

- `cya_stored_files` (`cya/stored_files/`, shared) owns the records both modules use:
  `stored_file`, `stored_file_event` and `photo_purge_outbox`. It depends on core only.
  `cya.deficiencies.models` still exports the three models.
- `property_asset` and `property_asset_event` remain in Inventory's app and migration graph, and
  keep the existing property identity and one place history. The `ASSET_RECORDS` shared mark makes
  that same row available to Inventory and Equipment maintenance without an Inventory subscription.
  Equipment maintenance uses only the public asset-record hooks and never reads Inventory-only
  custody, responsibility, cost or home-location fields when Inventory is unavailable.
- `cya_module_links` (`cya/module_links/`) has no models. It depends on both modules and holds every
  foreign key from one module's table, a shared table or core's maintenance rules to another module's, and the full text
  of the four triggers that read another module's table.

A module's model names another module's row by a plain identifier (`vehicle_id`, `deficiency_id`,
`inspection_item_id`, `photo_id`, `incident_file_id`), never by a relation, so the ORM neither
follows nor checks it. The command that writes the row checks it, and in the database the
`cya_module_links` keys do. A new link between modules is a key or trigger in a `cya_module_links`
migration that depends on both.

A trigger that reads another module's table has two forms, because MariaDB refuses an insert when the
trigger's condition names a missing table, even if that part of the condition is not needed. The
owning app installs a narrower form that refuses the cross-module case: a withdrawal linked to a
problem, and the purge of an incident file. `cya_module_links` replaces it with the full text. Both
apps are in every service, so every service runs the full text.

`cya.testing.scoped_settings` installs core, `cya_stored_files` and the one module named by
`CYA_SCOPED_MODULE`, taken from the manifests' `install` lists. It is for tests: it needs
`CYA_DEBUG=1`, and `cya.settings` refuses to start when the variable is set. In such an install
Inventory's lookups on `cya.vehicle_checks.facade` find nothing, and a purge of an incident file
does not work, because `photo_purge_delivery` belongs to Ambulance checks.

Comments, documents and release notes that name a `cya_inventory` or `cya_deficiencies` migration by
its number, such as `0047_item_catalog_map_rules`, mean the migrations before issue #720 replaced
them. Their rules are now in each app's `0002_database_rules_reset`, and their text is in the
repository history before that change.

### Tests in a module-alone run

CI runs each selected module's lane twice: with every app, and with these settings (see
[CI routing](ci-routing.md#issue-720-module-alone-runs)). A test that needs the other module says
so through `cya.testing.installed`, and then runs only in the full install:

- `@requires_module("<key>")` on a test class or method, with that test's imports of the other
  module inside the method or under `installed("<key>")`;
- `require_module_for_tests("<key>")` at the top of a test module that needs the other module
  throughout;
- `@requires_full_install`, or `require_full_install_for_tests()` for a whole module, for a test of
  the whole product: its route list, navigation, audit manifest or migration history.

A test agency in these runs subscribes only to what is installed, as a real agency must. The shared
`STORED_FILE` audit target is registered by core, so an Inventory-alone install can audit its
stored files.

Tests that need only an agency and its users extend `cya.testing.agency_case.AgencyCase`, not the
checklist tests' `ChecklistCase`, which adds vehicles and checklist items. Skip only what needs the
other module's tables, routes or code: a skipped test proves nothing about the module alone. Most
core tests of agency routes (cross-organization isolation, view-as, the troubleshooting pages)
build Ambulance checks records, so an Inventory-alone run skips them.

## Records several modules share

A shared record stays in the table and the app where it was first built. What changes is who has it
([issue #805](https://github.com/JustApu/CheckYourAmbulance/issues/805), SPEC 19.0.0 TEN-7, MNT-9,
MNT-10). `SHARED` in `cya/routing/modules.py` names each kind of shared record with the modules that
use it; an agency has the mark while it has at least one of them:

| Mark | Modules | Tables |
|---|---|---|
| `VEHICLE_RECORDS` | Ambulance checks, Vehicle maintenance, Equipment maintenance | `vehicle`, `vehicle_activity_event` |
| `METER_READINGS` | Ambulance checks, Vehicle maintenance | `odometer_entry`, `engine_hours_entry` and their corrections |
| `SUPPLIER_DIRECTORY` | Inventory, Vehicle maintenance, Equipment maintenance | `supplier`, `supplier_event` |
| `ASSET_RECORDS` | Inventory, Equipment maintenance | `property_asset`, `property_asset_event` |
| `MAINTENANCE` | Vehicle maintenance, Equipment maintenance | the tables of `cya/maintenance/` |
| `CHECK_SETTINGS` | Ambulance checks, Equipment maintenance | the shared organization-level check settings |

- The module that owns the code still registers the route or action. `SHARED_ROUTES` and
  `SHARED_ACTIONS` in `cya/routing/modules.py` replace its mark.
- A command on a shared record sets `cya_module` on its `prepare` function to the mark.
- Code behind a shared mark must work for an agency without the module that owns it. It asks
  `agency_modules` or `module_is_subscribed` before it touches anything else of that module, as
  `cya/operations/vehicles.py` does before it reconciles inspections.
- A module that later uses a shared record is added to the mark's set. No table moves.

`CHECK_SETTINGS` keeps one set of categories, severities, acknowledgement and age limits, and
session resume limit for agencies with either module. It marks the existing settings pages, their
API routes and their commands. Vehicle checks keeps access as today. An Equipment-only agency gets
the same settings while the Equipment checks release gate is open, which issue #845 does after the
last part is delivered. The mark checks that gate centrally so pages, actions and commands agree.

`cya/maintenance/` is core's: both maintenance modules use the same grants, rules and work records
(MNT-9). `cya/vehicle_maintenance/` and `cya/equipment_maintenance/` hold only what each registers.
What they do is in [Maintenance rules and due state](maintenance.md). Neither is a separate install. "Alone" for them means an agency that subscribes to that module only,
in a service that has every app.

The shared `notify_maintenance_due_alerts` job is marked `maintenance`, so `for_agencies` runs it
for an agency with either maintenance module. The worker checks each subscribed scope separately
and obtains that module's resume boundary independently.

The shared check subject descriptor lives in `cya.vehicle_checks.subjects`. Other modules build it
only through `cya.vehicle_checks.facade.vehicle_check_subject` or
`cya.vehicle_checks.facade.equipment_check_subject`, from a trusted route or job. It carries a
canonical subject identity; it does not authorize access or replace organization-scoped lookup.
A change of the agency's time zone (`cya/schedules/zone_change.py`) asks each module for the
schedules it keeps itself through the `ZONE_SCHEDULES` registry mapping, a name and a function each.
The function reads what the change would do; the command writes that in its own transaction (issue
#839). It is asked whether or not the agency has the module now.
Commands on an asset's sessions, checks and problems (issues #836 and #837) ask Equipment maintenance
through the `ASSET_PROBLEMS` registry mapping: who may do what, the asset's lock and recorded place,
the checklist version and items in force, an item as a version has it, who is told and the page's
address. `cya/deficiencies/subjects.py` is the only caller in Vehicle checks; core
reads the same mapping for the links of maintenance work. The pages of Equipment maintenance reach the
shared problem code only through `cya.vehicle_checks.facade`, which also renders the parts both kinds
of page share (`asset_problem_parts`), as a template never includes another module's. Whether a command is about an asset comes
from the route or job, never from a posted value.
The default managers of shared subject-owning check records and their projections are vehicle-only.
A shared command that must read either subject uses the explicit `all_subjects` manager, then
applies the trusted descriptor and organization-scoped authorization. Home, inspection history and
search, overdue processing, and the vehicle photo API therefore exclude asset-owned sessions,
checks and problems.

`cya/purchasing/` is the Purchasing module
([issue #622](https://github.com/JustApu/CheckYourAmbulance/issues/622), SPEC 20.0.0 §11a). Its code
and tables are its own, and what it does is in [Purchasing](purchasing.md). It reaches Inventory
only through that module's facade, and asks which modules the agency has first. Like the maintenance
modules it is not a separate install, because the catalog and the suppliers that it will share are
Inventory's tables (PUR-2). No agency can subscribe to it before issue #623 records its starting
permissions.

## Manifests and ownership

Each module manifest is a literal `MANIFEST` dictionary at `cya/<key>/manifest.py`. The static
loader in `tools/module_contract.py` parses it with Python's AST and `ast.literal_eval`; it does
not execute module code. It validates paths, tests, documents, UI routes, migration inputs, host
checks, the module's `INSTALLED_APPS` entries (`install`), and the declared `uses` providers and `integration_tests`. `tools/module_ownership.py` is also literal metadata:
it assigns repository paths to core, shared, tooling, neutral, full-suite, and module owners and
records permitted core and full-suite consumers.

The edge scanner checks Python imports, explicit dotted imports, Django model lookups and model
strings, migration dependencies, and template includes/extends. The rules for a runtime import are:

- Core imports only `cya.<key>.registry`. Everything else it needs from a module is a hook that
  the registry names and `cya.routing.registries` resolves.
- A module, or the shared stored-file code, imports another module only through
  `cya.<key>.facade` or `cya.<key>.registry`. A `uses` declaration does not excuse a private import.
  A test of one module may also import the other module's
  [public test support](#public-test-support-surface), `cya.<key>.testing`, when the first module
  declares `uses` for it. Its other imports follow the same rule as runtime code.
- A registered hook points into its own module's facade.

The scanner reads these forms of a runtime import, each judged by the same rules (and, outside
test files, refused with the same reasons):

- `import` and `from ... import`, relative or absolute;
- a call to `import_module`, `import_string`, `__import__` or the registry resolver (`registries.resolve`, or `resolve` imported from `cya.routing.registries`, by `import *` or by a relative import, under any name), with the module
  name as the first argument or as the `name=` or `dotted_path=` keyword, and a relative name
  resolved against a literal `package` argument; literal `*(...)`, `*[...]`, `*{...}` and
  `**{...}` expansions of the
  arguments are read through (a later key wins, as at run time; a multi-item set has no order, so
  every item is tried as the first argument, and a name or attribute chain taken from such a call
  is read from the common package of the possible modules, so private names are refused. A set of
  more than five items, or a call whose set orders multiply past 256, is not expanded one order at
  a time: it is refused like a name that starts at `cya.`, and the work stays bounded);
- the same call under another name: `from importlib import import_module as load`, or
  `load = importlib.import_module`;
- a name built from literals (`"cya.inventory." + "stock"`, an f-string without a placeholder).
  A literal prefix followed by a run-time part (`"cya.inventory." + name`, or a relative `".stock" + name` with a literal `package`) is read as far as it
  goes, and what it can reach is the module's package, which is never a public face, so it is
  refused. A prefix that is only `"cya."` can reach any module (its package is core's), so it is refused
  for every source outside tests. A name written as a literal in a `**{...}` mapping that is
  followed by a mapping update that is not a literal (`**{"name": "cya.x.facade", **opts}`) may
  have been replaced, so it is read as the package it points into and refused. A name bound to
  modules of different packages (`m = import_module("cya.a.registry")`, later
  `m = import_module("cya.b.registry")`) is refused when an attribute is taken from it, as which
  module it is at run time is unknown;
- an attribute chain through the package (`cya.inventory.stock.x`, or the bare `cya.inventory.stock`, after `import
  cya.inventory.registry`): the module it reaches is the import;
- a name taken from a registry (`from cya.<key>.registry import NAME`, or `cya.<key>.registry.NAME`)
  counts as the registry's public hook only when the registry itself defines `NAME` at its top
  level. A name the registry merely imports is the module's private code and is refused, and so is
  a star import from a registry (it would bring those names in). A name bound by `import ... as`
  or `from ... import ... as`, assigned from such a name (`checks = cya.x`) or returned by a loader
  call with a literal name (`r = import_module("cya.x.registry")`, or the call itself followed by
  `.stock.x`), stands for its
  module in an attribute chain; a module passed through a container, argument or return value is
  not followed. Registries
  do not re-export.

Known limits. The scanner reads source, it does not run it. A module name that no literal reaches
is not checked: `import_module(name)`, a name read from a setting or a variable, `getattr` on a
module, `exec`, and a dotted string that is only configuration (for example `CSRF_FAILURE_VIEW` in
settings). The settings-driven loaders in `cya/` (`import_string(path)` on a configured path) are
accepted on purpose; a new loader of that kind needs a reviewer to confirm that its path names a
public face. A relative name without a literal `package`, an expansion that is not a literal
(`import_module(*args)`, `**kwargs`; a literal that follows one is read as if the expansion were
empty), and a loader passed around as a value
(`handlers = [import_module]`), are likewise not followed.

Every other dependency needs a declaration, and a module-to-module dependency needs two:

- A module that reaches another module names it in `uses`, a mapping from the provider's key to the
  test labels that run when the provider's Python code changes. The labels belong to the module that
  declares them (the manifest validator refuses a label outside its `tests` or `integration_tests`)
  and may be empty. They name the consumer's own tests that import the provider, never whole apps
  of the other module, so a change in one module runs none of the other's tests unless it declares
  them. The `uses` of Inventory and Ambulance checks for each other are empty today.
- A model string, `apps.get_model` call or migration dependency that crosses owners must also be
  listed in the provider registry's `SCHEMA_LINKS`, a literal tuple of `{"from", "target", "spec"}`
  entries: `from` is the linking module, `shared`, or `full` for `cya/module_links/`, `target` is the lower-case model string or
  app label, and `spec` names the SPEC feature that needs the link. The loader reads it with the
  AST, and a test fails for an entry that no scanned edge uses.
- A core test that imports module code is listed in that module's `integration_tests`; CI runs it
  in the module's lane. `core_tests` only adds core labels to a lane and never excuses an import.
- Template includes and imports of full-suite or tooling files use the consumers in
  `tools/module_ownership.py` (`MODULE_FULL_USES` for a module's use of full-suite support files).

`TRANSITIONAL_EXCEPTIONS` in `tools/module_ownership.py` is empty, and a test asserts it: no runtime
import is excused ([issue #724](https://github.com/JustApu/CheckYourAmbulance/issues/724) removed the
last ones). A new private import fails the ownership tests, and the tuple must stay empty. The
ownership tests also check that each path has one most-specific owner, module registries import
without Django, and module app labels agree with the migration graph.

### Public test-support surface

`cya/<key>/testing.py` is the one place where a module offers code to another module's tests
(issue #759). It re-exports the test cases, models and views that those tests need, and nothing
else: add a name only when a test in another module uses it.

- A test of module A imports module B only from `cya.B.testing`, `cya.B.facade` or
  `cya.B.registry`, and A's manifest declares `uses` for B. A private import is refused with
  "test import bypasses the public test support", even with the declaration.
- Runtime code never imports a `testing` module: core still needs the registry, and another module
  the facade or registry.
- The surface calls `require_module_for_tests` before its imports when it needs a module that
  may not be installed. A test that imports it at the top of the file calls the same function first; a
  test that needs it in one method uses `requires_module`.
- Core tests that need a module's code are listed in that module's `integration_tests` instead.
- A patch target written as a string (`mock.patch("cya.inventory.withdrawals.x")`) is not an
  import, so the scanner does not judge it.

## Audit targets

`cya/core/audit_targets.py` is the one list of audit target types (issue #767). Each entry names the
target type, its table and alias, and its owner: `core`, `shared` (the stored-file records) or a
module key. `render_check` and `render_guard` return the `audit_event.audit_target` CHECK clause
and the `cya_audit_attribution_bi` statement for core, shared and a set of modules, so the render
for one module never names another module's table. A test compares the full render with the stored
text, and another fails when the list and the module registries' `AUDIT_TARGET_MODELS` disagree.

A new audit target is a list entry plus one `SyncAuditTargetGuard` operation
(`cya/core/audit_guard_operation.py`) in the migration that creates its table. The operation
renders for the modules whose tables exist, compares the result with the stored CHECK and trigger
text, and replaces only what differs; on a database that already matches it runs no DDL. Its
reverse takes `reverse_modules`.

## Test routing

Module manifests are the source for module test labels, core integration tests, serial host
checks, focused UI suites, client-script harnesses, browser-smoke scripts and styles, and
migration test inputs. `tools/ci_lanes.py` reads every `cya/*/manifest.py` and builds each module's
lane (tests, serial host checks, core tests, integration tests and the contract tests). A module
needs no classifier change to get a lane, and tests build a synthetic module to prove it. A pull
request that touches one module runs only that module's lane; several modules run the union; a
provider's change adds only the labels its users declare in `uses`. Core, shared, tooling,
full-suite and unowned paths, a changed manifest and an invalid contract run the full suite. See
[CI routing](ci-routing.md#issue-725-module-lanes). `tools/module_lane.py --labels <key|core>`
prints a lane's labels for a local run, and `tools/host_check_plan.py` prints the advisory
host checks, which hold only what CI does not cover. The lane selects tests only: all module apps remain installed in every
agency's Django project and migrations continue to run through the shared graph.

When adding a module, register its key in the catalogue and provide its literal manifest and
registry. Keep ownership declarations and consumers explicit, add focused boundary and routing
tests, and update this guide when the contract changes.
