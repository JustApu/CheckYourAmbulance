# CI routing measurements and policy

This is a non-normative record for the change-aware checks in `tools/ci_lanes.py` and `.github/workflows/checks.yml`. Read it when changing CI routing or CI-host validation policy. Issue #113 supplied the baseline and the initial design.

## Baseline measured before issue #113

Representative successful runs from GitHub Actions (job durations are runner time; matrix jobs run in parallel):

| Change class | Pull request or event | Workflow run | Database job durations | Runner minutes | Wall time |
|---|---|---:|---:|---:|---:|
| UI-only (inspection JavaScript, CSS and harness) | PR #93 | [42761520920](https://github.com/JustApu/CheckYourAmbulance/actions/runs/42761520920) | MariaDB 10.11: 3.4 min; 11.8: 3.4 min | 7.0 | 3.7 min |
| Server-only (migration, model and tests) | PR #82 | [42626968571](https://github.com/JustApu/CheckYourAmbulance/actions/runs/42626968571) | MariaDB 10.11: 17.3 min; 11.8: 14.1 min | 31.6 | 17.6 min |
| Mixed server and UI | PR #96 | [42932174920](https://github.com/JustApu/CheckYourAmbulance/actions/runs/42932174920) | MariaDB 10.11: 13.3 min; 11.8: 17.1 min | 30.7 | 17.3 min |
| Markdown-only | PR #98 | no run created by the path filter | none | 0 | 0 |
| Push to `main` | merge of PR #96 | [42944269218](https://github.com/JustApu/CheckYourAmbulance/actions/runs/42944269218) | MariaDB 10.11: 16.9 min; 11.8: 10.7 min | 27.8 | 17.1 min |

Runner minutes sum every non-skipped job, including checkout and shared checks. The shared `stack-neutral` job took 0.08–0.18 minutes, running the lane classifier, check-tool tests, Markdown links, scenario/contract validation and Gitleaks; the client harness job took 0.10–0.12 minutes when selected. The focused UI run spent 2.17 and 2.18 minutes in the focused Django test step, with about 0.9 minutes of setup/checks per database (container startup, checkout, MariaDB client install, pinned dependency install, lint and migrations). The full PR #82 test steps took 16.03 and 12.85 minutes. Ruff ran in both matrix jobs at the time, but each lint step rounded below the Actions API's 0.01-minute display resolution; moving that sub-minute work was not selected as a runtime target.

The same job details show pinned Python dependency installation at 0.13–0.20 minutes (about 8–12 seconds) and MariaDB container initialization at 0.38–0.60 minutes. Pip caching was evaluated but not added: the measured install is short, each database job has its own runner, and a cross-job cache would add restore/save work and invalidation state. At the time, the matrix started the two MariaDB services in parallel and stored their data on a 1 GiB tmpfs; sharing a database or removing a supported version would have weakened the required coverage, so startup was retained. SPEC amendment 8.8.0 ([issue #352](https://github.com/JustApu/CheckYourAmbulance/issues/352)) later retired MariaDB 10.11, so CI now runs one MariaDB 11.8 service per job. The suite itself dominates full runs.

A Markdown-only run has no Actions job duration to measure: GitHub filtered the workflow before creating a run. The recorded zero is therefore the configured runner cost, not a measured job.

## Test-host validation policy

`.github/workflows/checks.yml` is the repository's only workflow. It does not deploy to or run smoke tests on a rehearsal host. The Rocky Linux and Ubuntu procedures in `docs/deployment-runbook.md`, and the load rehearsal in issue #10, are operator-run and separately scheduled. CI must not mutate a rehearsal or production host.

The vehicle-checks equivalence check preserves baseline behavior while allowing additive module work. It requires every route, mark, audit target, table classification, URL pattern and reverse sample present on the base branch to keep its value, and preserves the relative order of baseline truncation and seeder entries. New Inventory (or other module) routes and tables may therefore be added without editing a frozen baseline, while changing or removing an existing baseline entry still fails. The check is a regression guard for the vehicle-checks extraction, not a ban on new module surface.

The path-trigger policy is:

- CSS-only changes in a manifest's `ui.browser_css` or in `CORE_BROWSER_CSS` use the deterministic browser smoke. The stack-neutral classifier tests reject Django template delimiters (`{%`, `{{`, `{#`) in each raw CSS source; because the files contain no template tags, the browser receives the same CSS that Django would render. A future template token fails the stack-neutral check, so it cannot bypass Django rendering coverage. The readiness stylesheet is included in the same smoke with synthetic readiness cards. Server-rendered HTML still uses focused Django tests and the browser smoke; only shell leaf templates are focused, while shared `base.html`, `save_state.html`, and unmapped shell templates run the full suite because other apps extend/include them. Client scripts use their mapped offline Node harness and focused owning Django suite. Scripts explicitly registered in a manifest's `ui.browser_scripts` or in `CORE_BROWSER_SCRIPTS` are instead executed by the Chromium smoke and run their owning focused Django tests. These UI changes do not deploy to a host.
- Issue and pull request templates are repository metadata, not CI configuration (issue #574). Markdown templates were already neutral, like all Markdown. Everything under `.github/ISSUE_TEMPLATE/` is neutral too, including issue template configuration and issue forms (`*.yml` or `*.yaml`). A non-Markdown template file still creates a workflow run, because the `pull_request.paths` filter skips only Markdown, but the classifier then starts no Django, client-script or browser lane. Any other `.github/` path, including workflows and `dependabot.yml`, still runs every lane.
- Python, migrations, dependencies, CI/deploy configuration, unknown paths, and changed-file lookup failures run the full server matrix, except that a pull request whose changes are all inside one or more modules runs only those modules' lanes (issues #692 and #725, below). This is required CI coverage; it does not automatically install or deploy to a host.
- A change to `deploy/**`, runtime/server settings, dependencies, migrations, or the release build is assessed for a throwaway-host check under issue #6 and its runbook before the corresponding release/rehearsal is accepted. Issue #6 requires a deployable build and an owner/operator-provided host.
- Issue #10 lists issue #6 (host) and issue #7 Part A (restore timing) as dependencies, and its load criteria also require a deployable build and host. Follow the current issue status/dependency record when scheduling its rehearsal. The current-read rehearsal in issue #70 also needs the issue #67 projection and must be scheduled with the issue #10 host owner; do not overlap measurements on the same host/history.
- Before pilot/full M5 exit, the owner must record completion or an accepted exception for the host/runbook, restore, monitoring and load-verification child issues on M5 tracking issue #2. These are milestone gates; this policy creates no automatic or periodic host run.
- Host install, deployment, or load rehearsal is an explicit operator action with synthetic data and owner authorization for host changes. There is no CI flag to bypass those gates. `workflow_dispatch` is a full-CI override for a PR head, not a host-validation override; compare its SHA with the PR head before using it as evidence.

Pushes to `main` and `workflow_dispatch` continue to run the full Django matrix, client harnesses and browser smoke. A manually dispatched run is the full-CI override for a PR head; compare its SHA with the PR head before using it as evidence.

The browser-smoke job keeps Playwright 1.65.0 and its matching Chromium revision. Each browser job configures the runner's existing apt mirrors at priority 1 and `archive.ubuntu.com` at priority 2 before Playwright installs system dependencies. A manual `workflow_dispatch` run additionally probes failover by replacing each existing primary with a reserved unresolvable hostname and checking only the Ubuntu Noble `main` component through that mirror list. The diagnostic disables language indexes and APT retries and has a two-minute timeout. Its failure emits a warning and restores the runner's mirror list; it does not block a run when the normal primary is available. Normal mirror configuration and dependency installation remain fail-closed. Playwright's dependency installation gets at most two attempts, each limited to three minutes; the browser smoke itself is not retried. This setup touches only the ephemeral GitHub runner and leaves test routing and coverage unchanged. Run 43067234935 recorded a 31-second browser-smoke job, including the successful fallback probe, install and cross-device smoke; the earlier PR #114 browser job took about 35 seconds. This is one observation, about four seconds lower, and does not establish a repeatable runtime improvement.

## Issue #113 design and expected savings

The PR proposes three conservative routing changes:

1. Route only shell leaf templates (`home.html`, `forbidden.html`, `placeholder.html`, and `administration.html`) to the existing `cya.tests.test_shell` suite, which checks role-based navigation, server-side denials, signed-out pages, accessibility markers, save-state text, and shared responsive CSS. The shared `base.html` and `save_state.html` templates, plus unmapped shell templates, retain the full suite because application templates extend/include them. Previously the missing `shell` map entry failed closed to the full suite.
2. Route only the existing inspection and shell CSS files to a deterministic Chromium smoke test that reads the real CSS and shell JavaScript and uses synthetic page markup. It checks phone, tablet portrait/landscape, and desktop widths, horizontal overflow, navigation/accessibility labels, visible action/status distinctions, touch targets and the offline banner/save-state behavior. CSS-only changes do not need Django or MariaDB; a stack-neutral test rejects Django template delimiters in these CSS source files, preserving equivalence between raw and rendered CSS. An unknown UI path remains full-suite.
   Issue #103 extends the same smoke to run the real checklist script with a synthetic checklist API at the same viewport sizes: compartment progress and kit-instance grouping, the flat and attention-filter views, touch targets/overflow, and per-user/session resume isolation. The script records no real user or vehicle data.
   Issue #101 adds `tools/vehicle_landing_smoke.mjs` for the inspection landing page and registers it in `BROWSER_TEST_PATHS`; a change to that test source runs both the full Django suite and browser smoke.
   Issue #107 extends the same cross-device smoke with the deficiency detail summary, visible next action, initially collapsed secondary actions, keyboard expansion/collapse, and the disclosure touch target.
   The role-administration browser journey reads and executes `cya/authorization/templates/authorization/roles.js`; it checks the staged checkbox change, keyboard review/confirmation, responsive layout and forced-colors styling. This script is listed in `CORE_BROWSER_SCRIPTS` and routed to the focused authorization tests plus browser smoke.
3. Keep HTML and context-bearing client-script changes on the owning focused Django tests. Client scripts use their explicit Node harness or browser-smoke route. Unknown, server, migration, security, authorization, inspection/deficiency, and CI-config paths keep their existing full routing unless a path has a focused route above.

At the time, a CSS-only change started both MariaDB jobs and accounted for 6.8 of the 7.0 runner-minutes in the sampled focused UI workflow. The browser-only route removes those database jobs. The browser job on PR #114 full-check run 42958166677 took 35 seconds (about 0.6 runner-minutes), so the estimated net saving for a CSS-only change is about 6.2 runner-minutes. This estimate subtracts the measured browser cost from the prior UI-run database cost; an actual CSS-only lane total has not yet been observed. Playwright 1.65.0 installs its matching Chromium revision; the downloaded browser archive is not separately verified against a pinned digest. Shared shell templates use the full suite, while the four shell leaf pages use `cya.tests.test_shell`; savings for those leaf pages are estimated pending a representative shell-leaf PR. These are estimates, not promised percentages. Compare new action job durations before claiming observed lane savings.

## Issue #158: migration test tags

Tests that reverse or reapply migrations carry the Django test tag `migration_rollback`, and `tools/migration_test_tags.py` (run with the tool tests) fails if a migrating test class is missing it. Since item 4 option 2 (below), CI uses the tag to leave these tests out of pull requests that cannot affect them.

Measured on the Rocky 9 / MariaDB 10.11 test host on 2026-11-15 (NFS-backed storage, synthetic data):
- `AuditSchemaLifecycleTests.test_integrity_migrations_reverse_and_reapply_on_empty_disposable_schema`: 410 s;
- nine deficiency migration rollback tests: 59 to 144 s each.

Those ten tests took about 22 of the 22.5 minutes of a 26-test run. These are test-host timings; compare GitHub job durations before claiming CI savings.

### Item 4, option 1: one test process per CPU

The owner approved option 1 of the item 4 proposal on 2026-11-15 ([issue #158](https://github.com/JustApu/CheckYourAmbulance/issues/158)). The Django test step now runs one process per runner CPU, at most 4, and prints both numbers; previously it ran 2. Coverage is unchanged.

Before the change, from PR runs 43675239946 and 43674589307:
- Django jobs took 19 to 27 minutes, and the test step 1119 to 1507 s (about 94% of the job). Container start, dependency install and migrations together took about 1.5 minutes.
- The tagged migration tests took roughly 214 to 242 s of the test step (15 to 18%). This was estimated from per-class result timestamps with 2 processes, so it is approximate. They are cheaper in CI than on the test hosts because the CI database runs on tmpfs with flushes off.

Each process gets its own copy of the test database, about 15 MB each in a local run, on the service's 1 GiB tmpfs. After the change, the test step took 884 s (MariaDB 11.8) and 1073 s (10.11).

On 2026-12-24 a full run of PR #773 filled that tmpfs (MariaDB error 1114, run 51573809900, shard 1). A copy had grown to about 34 MB, and classes that build a second agency database add another per process, so the tmpfs was raised to 2 GiB.

On 2026-12-27 shard 1 of a full run of PR #816 filled the 2 GiB as well (error 1114, run 52030473008). A copy is now about 55 MB, so the full-suite service has 4 GiB. Copies alone do not account for 2 GiB; what else grows during the shard is being measured in that PR. The module lanes keep 2 GiB.

### Item 4, options 2 and 3: route the migration tests and shard the suite

The owner deferred options 2 and 3 on 2026-11-16 and asked to revisit them on 2026-11-19. Before this change, on 2026-11-19, full Django jobs took 17 to 19 minutes, of which the test step took 15.5 to 17.5 minutes (PR runs [44581299409](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44581299409), [44574198877](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44574198877) and [44569928424](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44569928424), and push run [44581105734](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44581105734)). Two runs measured the change on 2026-11-19, both green with 3 shards:

| Run | Migration tests | Django jobs (6) | Test steps | Runner minutes, Django jobs | Wall time |
|---|---|---|---|---:|---:|
| Before: 4 runs above (2 jobs each) | included | 17 to 19 min | 15.5 to 17.5 min | 34 to 38 | 17 to 19 min |
| PR #232 handoff, [44590447850](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44590447850) | included (the PR changes the classifier) | 6.8 to 12.5 min | 333 to 647 s | 53.1 | 12.7 min |
| Measurement PR #233, [44590519874](https://github.com/JustApu/CheckYourAmbulance/actions/runs/44590519874) (one non-migration Python file) | excluded | 5.3 to 8.8 min | 247 to 430 s | 38.7 | 9.1 min |

- Wall time falls by a quarter to a third for a run that includes the migration tests, and by about half for an ordinary PR. Runner minutes rise by about half when the migration tests run, because each extra job repeats about 1.5 minutes of setup and creates its own test database; an ordinary PR uses about the same runner minutes as before.
- The shards are uneven when the migration tests run: the class hash put 13 of the 22 tagged tests in shard 1, whose MariaDB 11.8 job was the slowest at 12.5 minutes. Its `--durations` list was led by the audit lifecycle test (154 s), eight migration-reversal tests (47 to 95 s each) and four seeded projection-history tests (36 to 61 s). Without them the shards are within 3.5 minutes of each other. A change of `DJANGO_SHARDS` moves classes between shards; it should be measured the same way before it is adopted.

**Option 3, sharding.** A full run splits the Django suite into `DJANGO_SHARDS` jobs (4 since 2026-12-17; 3 before). While two MariaDB versions were tested that was 6 jobs instead of 2; since SPEC amendment 8.8.0 it is one job per shard on MariaDB 11.8 (4 since 2026-12-17). Each job passes `--shard K/N` to the project test runner (`cya/testing/runner.py`), which keeps only the test classes whose SHA-256 hash of module and class name falls in shard K (`cya/testing/sharding.py`). Every job computes the same split independently, and a class always stays whole in one shard, so class-level setup and Django's per-class process split are unchanged. A test module that fails to import is reported in every shard. A shard that selects no tests from a non-empty suite stops the run instead of passing.

- `cya/tests/test_test_sharding.py` loads the whole suite and checks that the configured shard count, run through the real runner, puts every test and every class in exactly one non-empty shard; it checks other counts with the same function.
- Lint, the audit helper tests in `tests/` and the authorization policy tests run once, in shard 1.
- Focused (template) runs stay in one job. Each extra job repeats the container start, dependency install, migrations and test-database creation, about 2 to 3 minutes of runner time, so sharding uses more runner minutes in exchange for shorter wall time.
- In each shard, the test runner starts the classes tagged `migration_rollback` right after the `TestCase` classes. On 2026-12-29 shard 3 of PR #859 (run 52505533499) reached its 45-minute cap, because such a class started last and then ran alone for about 10 minutes (issue #838).
- The test step prints the 15 slowest tests (`--durations 15`), so an unbalanced shard can be seen and the count or split revisited.

**Option 2, routing the migration tests.** On a pull request, a full run passes `--exclude-tag migration_rollback` unless the PR changes one of these inputs (`is_migration_input` in `tools/ci_lanes.py`):

- any file in an app's `migrations/` package;
- an application module a migration imports (`MIGRATION_IMPORTS`);
- a test module with a tagged class, or a test-support module those modules import, directly or through each other (`MIGRATION_TEST_INPUTS`);
- the shared test package `cya/testing/`, settings, the database session checks in `cya/core/db.py`, the reset record switch and its `migrate` command (`cya/routing/migration_reset.py`, issue #772), `manage.py`, `pyproject.toml`, dependencies, the tag check, and the classifier and its tests.

The tool tests fail if a tagged module, a test-support module it imports, or a module a migration imports is missing from these lists, and check that no UI focused label reaches a tagged module (a module lane's labels do, and a lane passes the tag itself; issues #692 and #725). Every fail-closed route also runs the tagged tests: a failed, empty or possibly truncated changed-file query, CI configuration, an unclassified path, and a UI path without focused coverage. A PR that changes migrations therefore keeps the same handoff coverage as before ([issue #158](https://github.com/JustApu/CheckYourAmbulance/issues/158) acceptance criteria).

Pushes to `main`, manual dispatches and a new nightly scheduled run (10:23 UTC, `main` only) run the whole suite, including the tagged tests. The trade-off, which is the owner's decision in approving this option: a PR that changes application code without touching any migration input, but still breaks a migration test (for example through a model or service the test uses after reapplying migrations), is caught by the `main` push run or the nightly run after merge, not before. GitHub notifies the author of the most recent change to the schedule when a scheduled run fails, and disables schedules in a public repository after 60 days without repository activity.

## 2026-12-17: four Django shards

The full Django job has a 30-minute cap. On 2026-12-17 PR #707's ready-head run [50154367771](https://github.com/JustApu/CheckYourAmbulance/actions/runs/50154367771) reached it: shards 2 and 3 passed after about 27 and 30 minutes, and shard 1 was cancelled at 30 minutes while still testing. Setup and migrations took about 8 of those minutes. The owner chose a fourth shard over a longer cap, so `DJANGO_SHARDS` is now 4. That means 4 full jobs instead of 3. This PR's own full run is the measurement; its shard times are recorded in its pull request.

## Issue #692: the inventory lane

Issue #725 generalized this lane to every module with a manifest. This section records how the Inventory lane worked when it was introduced; where it differs, for example in its table's last row (a PR touching Inventory and another module now runs the union of only those modules' lanes) and in the statement that an Inventory path without focused coverage runs every lane, [Issue #725: module lanes](#issue-725-module-lanes) supersedes it.

Which suite runs when:

| Event or change | Django job |
|---|---|
| Push to `main`, manual dispatch, nightly schedule | Full suite, every shard, migration tests included. |
| Pull request whose every path is under `cya/inventory/` (code, tests, templates, static files, migrations), `docs/data-model-contracts.md`, or neutral (documentation such as `docs/inventory-*.md`, issue templates) | Inventory lane: one focused job. |
| Pull request with documentation only, `docs/inventory-*.md` included | No Django job. |
| Pull request with any other path as well, core or another module | Superseded by issue #725: the union of the touched modules' lanes, or the full suite when any path is core, shared, tooling or unowned. |

The inventory lane runs the `cya.inventory` tests and these contract tests, which collect what the module registers: `cya.tests.test_audit_integrity_db`, `cya.tests.test_audit_schema`, `cya.tests.test_cross_organization_isolation`, `cya.tests.test_later_reset` (the migration reset, issue #720), `cya.tests.test_scoped_install` (each module installs without the other, issue #720), `cya.tests.test_shell`, `cya.routing.tests`, `cya.routing.test_modules` and `cya.view_as.test_routes`; the core tests of the code that uses inventory, `cya.authorization.test_custom_role_module`, `cya.authorization.test_custom_roles` and `cya.routing.test_module_console`; and the audit helper tests `tests.test_contract_manifest`, `tests.test_audit_enforcement` and `tests.test_audit_grants`, which read the audit table lists that now include the inventory module's own (`lane_labels("inventory")` in `tools/ci_lanes.py`). They run as labels of the lane's Django job; the workflow's separate `tests/` step still runs only in full mode. Shard 1's other steps run as in every Django job: lint and format, the system checks, the missing-migration check and the migrations.

- **Migration tests.** The audit lifecycle tests in `cya.tests.test_audit_integrity_db` and the migration reset and scoped install tests in `cya.tests.test_later_reset` and `cya.tests.test_scoped_install` (issue #720) carry the `migration_rollback` tag. The lane leaves them out unless the pull request changes a migration input (`is_migration_input`), for example a file in `cya/inventory/migrations/`. The tool tests check that every tagged test module is inside the lane's labels, so an inventory migration reaches every tagged test, as a full run would.
- **Templates and client files.** Inventory UI paths follow the UI rules above, with the lane's labels as the app's focused set: an HTML template adds the browser smoke; a script or style file without a harness or browser route runs every lane. Superseded by issue #725: a module page without a focused suite uses that module's lane labels.
- **The contracts document.** Nearly every inventory feature adds a table and its row in `docs/data-model-contracts.md`, a document a server test reads. With inventory paths it stays in the lane, whose labels include its reader, `tests.test_contract_manifest` (the manifest's `documents`; the tool tests check that every reader is in the labels). Alone, or with any path outside the lane, it still runs the full suite, and the other server documents always do.
- **Safety net.** Core tests not in the labels run on `main` and nightly only, for example tests of other core code that imports inventory modules.

Inventory registers itself, so a typical inventory pull request touches no core path:

- URLs: `cya/inventory/urls.py`, included under `inventory/` by `cya/urls.py`. The landing page view and dashboard template are in the module too (`cya/inventory/home_views.py`, `inventory/dashboard.html`).
- Route, view-as and offboarding marks, audit target types, the audit table classification and the test truncation list: `cya/inventory/registry.py`, collected by `cya/routing/modules.py`, `cya/view_as/routes.py`, `cya/core/audit_repository.py`, `tools/audit_enforcement.py` and the core tests. The registry is plain data and loads no model.
- Route fixtures for the cross-organization isolation and view-as route tests: `cya/inventory/tests/route_fixtures.py`.

The database audit checks and attribution triggers stay migration-owned in `cya/inventory/migrations`.

## Issue #720: module-alone runs

The `django-scoped` job runs a module's lane labels (`tools/module_lane.py --labels <key>`) with
`cya.testing.scoped_settings`: core, the shared stored files and that module only. The classifier
prints its matrix as `django-scoped`: the selected lanes' modules, every module on a full run
(including pushes to `main`, manual dispatch and the nightly run), and none otherwise. Each module
uses its manifest's shard count, and the run excludes the same tags as the `django` job. Tests that
need the other module are skipped there and run in the `django` job
([module boundaries](modules.md#tests-in-a-module-alone-run)).

This repeats tests on purpose and is temporary: the owner decided (2026-12-23, issue #720) that both
runs continue only until the reset release is installed on the go-live host. Removing the job, the
classifier output and its test ends it.

Measured on 2026-12-24 at head `17aabd0b`, on a 24-CPU test host, serial and unsharded, with no
tags excluded:

| Run | Tests | Skipped | Wall time |
|---|---|---|---|
| Full suite, every app installed | 5,956 | 145 | 4,646 s |
| `inventory` alone | 1,197 | 81 | 578 s |
| `vehicle_checks` alone | 3,583 | 181 | 2,622 s |

The two module-alone runs together took about 69 percent of the full run's time. These are host
timings, not GitHub runner timings: the job splits a module into its manifest's shards and runs
each with up to four workers.

## Schema fingerprint tool

A read-only, deterministic fingerprint of a database's schema is generated by `tools/schema_fingerprint.py` and the `schema_fingerprint` management command (issue #766). This fingerprint is used to verify that an old-chain database after the planned record switch is identical to a fresh install.

### Usage

Generate a fingerprint for the default database:

```sh
local/venv/bin/python manage.py schema_fingerprint
```

Generate a fingerprint for the routing database:

```sh
local/venv/bin/python manage.py schema_fingerprint --routing
```

Generate a fingerprint for an agency database by its UUID (the command reads routing
and opens that agency read-only):

```sh
local/venv/bin/python manage.py schema_fingerprint --agency <agency_id>
```

Generate a fingerprint and output only the hash:

```sh
local/venv/bin/python manage.py schema_fingerprint --hash-only
```

`--json` emits a complete fingerprint object (`schema` and `hash`) suitable for
`--compare`. Generate one and compare it with a later fingerprint:

```sh
# Save a fingerprint
local/venv/bin/python manage.py schema_fingerprint --json > baseline.json

# Compare later; differences are reported from the baseline to the current database
local/venv/bin/python manage.py schema_fingerprint --compare baseline.json
```

With `--json` or `--hash-only`, comparison reports are written to stderr so stdout stays
machine-readable.

### Output

The fingerprint includes:
- Tables with columns (type, character set, collation, nullability, default, extra), sorted by name
- Indexes (primary, unique, and other)
- Primary, unique, check, and foreign key constraints
- Triggers (table, timing, event, ACTION_ORDER, and whitespace-normalized statement)

Column position is deliberately excluded: columns are compared by name and attributes, so the
column order in an old table does not affect the fingerprint. The output is sorted JSON with a
SHA-256 hash. Comparison reports each difference from the saved baseline to the current database.
The transformation functions in `tools/schema_fingerprint.py` are pure functions over
`information_schema` rows; only the management command reads the database.

The fingerprint does not capture table engine/default collation, generated-column expressions,
index direction/comments, or trigger SQL_MODE. Whitespace normalization also collapses whitespace
inside string literals in trigger and check text.

## Issue #721: module contract

The Inventory lane's owned paths, test labels, migration inputs, documents, UI checks and host
checks now come from the literal `cya/inventory/manifest.py`; `tools/ci_lanes.py` derives the
lane labels from it. `tools/module_ownership.py` declares the ownership map, core consumers and
bounded transitional cross-owner edges. `tools/module_contract.py` validates those declarations
without executing manifest code and checks imports, model references, migration dependencies and
template references at module boundaries. See [module boundaries and registries](modules.md) for
the complete contract and extension guidance.

Core collects module integration data in stable `MODULE_KEYS` order through
`cya.routing.registries`. Each `cya.<key>.registry` contains plain data and dotted paths, while
Inventory's `cya.inventory.facade` supplies the core-facing grant and access operations. The
project keeps every installed application and migration in its shared Django graph; only selected
test labels are module-specific.

## Issue #725: module lanes

`tools/ci_lanes.py` reads each module's literal manifest (`cya/<key>/manifest.py`) and the
ownership literals in `tools/module_ownership.py`, with `ast.literal_eval` and without importing
either, so it runs on plain `python3`. A new module gets its own lane by adding a manifest; the
classifier needs no change. The rules, in order:

1. A failed or empty file query, a missing, malformed or possibly truncated changed-file count
   (3,000 or more, or absent), an invalid module contract (reason "module contract invalid") and
   an ownership error run the full suite and every lane.
2. Each path has one owner. A path owned by core, shared, tooling, the full suite or nobody, a
   changed manifest (`cya/<key>/manifest.py`, whoever owns it), CI configuration and the other
   fail-closed paths of the earlier rules run the full suite, as before.
3. For each module with a changed path, the lane's labels are its `tests`, `host_checks.serial`,
   `core_tests`, `integration_tests` and the contract tests (`CONTRACT_TESTS`). Several modules run
   the union. The shard count is the largest `shards` among the selected modules (1 to
   `DJANGO_SHARDS`).
4. A changed Python path of a provider adds the labels each other module declares for it in
   `uses`, and nothing else of that module. An Ambulance-checks-only change runs no Inventory test,
   and an Inventory-only change runs no Ambulance-checks test. Each module's `uses` entry for the
   other is empty today, so the tests that import across the two run on `main` and nightly and
   with a core change.
5. UI paths follow the earlier rules using the merged maps: a module's `ui.focused` (by app),
   `ui.harnesses`, `ui.browser_scripts` and `ui.browser_css`, and the core maps that remain in
   `tools/ci_lanes.py`. A module page with no focused suite of its own uses the module's lane
   labels; a script or style without a route runs every lane.
6. A migration keeps the `migration_rollback` tests in the run. A migration that another module's
   apps depend on (the closure in `MODULE_INSTALL_APPS`) also adds the dependent module's own
   migration tests, taken from its `migration_test_inputs`, not its whole lane. Neither module's
   migrations depend on the other's since issue #720. Links between them are in
   `cya/module_links/`, and a change there, or in the shared `cya/stored_files/`, runs the full
   suite.
7. Documents a test reads stay in a lane only when the touched module lists them in `documents`;
   other server documents run the full suite; other documentation runs nothing.

Every value the classifier prints is a validated identifier: a test label must match
`^(cya|tests)(\.[A-Za-z_][A-Za-z0-9_]*)*$` and name an existing package or module file (so the
bare `tests` and `cya` labels pass), a lane key `^[a-z][a-z0-9_]*$`, and a shard count an integer
from 1 to `DJANGO_SHARDS`. A decision with any other value is replaced by the full run. The new
`django-lanes` output lists the selected lanes, and `--summary` writes the decision to the job's
step summary.

`checks.yml` repeats the check before it builds the test command: each label and lane key is
matched against the same patterns, and a rejected value is not echoed into the log. Lane runs use
the shard count the classifier selects (more than one for Ambulance checks). Pushes to `main`,
manual dispatch, the nightly schedule and the full-mode steps (the `tests/` helper step and the
authorization policy step) are unchanged.

### Measurement PRs

Two throwaway PRs, approved by the owner on issue #725, measured the lanes under real GitHub
events. Each is based on the issue #725 branch at head `8b0122aa`, so its diff is one comment line
in a model file, and each was closed unmerged. Neither ran the full suite.

| PR | Change | Run | Lane decision | Django jobs | Tests |
|---|---|---|---|---|---|
| 760 | `cya/checks/models.py` (Ambulance checks only) | 51249191429 | `vehicle_checks` lane; focused; `migration_rollback` excluded | 4 shards, 15 to 17 minutes each | 941, 833, 709 and 1,081 (3,564 in all); no Inventory label |
| 761 | `cya/inventory/models.py` (Inventory only) | 51252224085 | `inventory` lane; focused; `migration_rollback` excluded | 1 shard, 27 minutes | 1,278; no Ambulance-checks label |

Both runs: `stack-neutral` passed in under a minute with `run-client-scripts=false` and
`run-browser-smoke=false`, so the `client-scripts` and `browser-smoke` jobs and `handoff-guard`
were skipped. The full suite on the same base ran 5,886 tests (host, 1,681 seconds), so the lane
runs executed about 61 percent and 22 percent of the tests.
The exact routing fields of each run are recorded below with the job IDs.

Job IDs (GitHub Actions job numbers):

- PR 760, run 51249191429: `stack-neutral` 158304142507; Django shards 1/4 158304428708, 2/4
  158304428676, 3/4 158304428623, 4/4 158304428625; `handoff-guard` 158304145018, `client-scripts`
  158304431637 and `browser-smoke` 158304430910 skipped.
- PR 761, run 51252224085: `stack-neutral` 158314099702; Django shard 1/1 158314314232;
  `handoff-guard` 158314101567, `browser-smoke` 158314316966 and `client-scripts` 158314317903
  skipped.

Routing fields printed by each `stack-neutral` job ("Check changed files and choose lanes"):

PR 760 (job 158304142507):

```
Lane decision: lanes vehicle_checks: cya/checks/models.py: vehicle_checks module only; vehicle_checks lane; no migration test input changed; migration_rollback tests excluded
run-django=true
django-mode=focused
django-labels=cya.attention cya.checklists cya.checks cya.conditions cya.deficiencies cya.inspections cya.kits cya.obligations cya.odometer cya.operations cya.paper cya.schedules cya.seals cya.vehicle_checks.tests cya.tests.test_audit_integrity_db cya.tests.test_audit_schema cya.tests.test_cross_organization_isolation cya.tests.test_shell cya.routing.tests cya.routing.test_modules cya.view_as.test_routes cya.authorization.test_custom_role_module cya.authorization.test_custom_roles cya.live_updates.test_groups cya.live_updates.tests cya.notifications.tests cya.routing.test_module_console cya.routing.test_troubleshoot_scope cya.routing.test_troubleshoot_sections cya.routing.test_zone_changes cya.tests.test_asgi_server cya.tests.test_background_refresh cya.tests.test_core_helper_moves cya.tests.test_cross_organization_jobs cya.tests.test_cross_organization_paper cya.tests.test_home cya.tests.test_https_settings cya.tests.test_load_prepare cya.tests.test_ordered_ids cya.tests.test_rehearsal_history cya.tests.test_scenarios cya.tests.test_signin_rate_limit cya.view_as.test_live cya.view_as.tests cya.tests.test_module_installation_contract tests.test_contract_manifest tests.test_audit_enforcement tests.test_audit_grants
django-exclude-tags=migration_rollback
django-shard-count=4
django-shards=[1,2,3,4]
django-lanes=vehicle_checks
run-client-scripts=false
run-browser-smoke=false
```

PR 761 (job 158314099702):

```
Lane decision: lanes inventory: cya/inventory/models.py: inventory module only; inventory lane; no migration test input changed; migration_rollback tests excluded
run-django=true
django-mode=focused
django-labels=cya.inventory cya.tests.test_audit_integrity_db cya.tests.test_audit_schema cya.tests.test_cross_organization_isolation cya.tests.test_shell cya.routing.tests cya.routing.test_modules cya.view_as.test_routes cya.authorization.test_custom_role_module cya.authorization.test_custom_roles cya.routing.test_module_console cya.tests.test_module_installation_contract tests.test_contract_manifest tests.test_audit_enforcement tests.test_audit_grants
django-exclude-tags=migration_rollback
django-shard-count=1
django-shards=[1]
django-lanes=inventory
run-client-scripts=false
run-browser-smoke=false
```

Findings from the first PR, kept because they affect how to open such a PR:

- The first run (51246239025) stopped at the lint step. The comment line was at module level
  directly after a method, which `ruff format` rewrites; indenting it inside the method fixed it.
  Run 51246239025 was on the superseded head and finished on its own; the token could not cancel it.
- Pushing to a PR that was already marked ready failed `handoff-guard` (run 51247719455). Return
  the PR to draft before pushing, post the owner check for the exact head, then mark it ready.

### The maintenance modules

Vehicle maintenance and Equipment maintenance (issue #806) have lanes like the other modules. Both
lanes include `cya.maintenance`, the core-owned code they share, so a change to that code is a core
change and runs the full suite. Their module-alone run keeps every app installed, because the
vehicle, reading, supplier and asset tables they use belong to other apps (issue #805); it
subscribes the test agency to that module only.

| Modules the agency has | Where it is tested |
|---|---|
| Vehicle maintenance only | `CYA_SCOPED_MODULE=vehicle_maintenance` with that lane's labels |
| Equipment maintenance only | `CYA_SCOPED_MODULE=equipment_maintenance` with that lane's labels |
| Both; each with Ambulance checks; each with Inventory; every other combination | the lanes with every app: `cya.maintenance` tests its pages in all 16 combinations of the first four modules, and `cya.routing.test_modules` tests every mark in them |
| Ambulance checks only, Inventory only | their own module-alone runs, unchanged |
| Purchasing only | `CYA_SCOPED_MODULE=purchasing` with that lane's labels; every app stays installed, as for maintenance |
| Purchasing with other modules | that lane with every app: `cya.purchasing.tests.test_references` |

CI runs each module alone and the full suite for a change to this code.
Tests of a feature that behaves differently with another module choose the agency's modules with
`test_agency_modules`, so one full run covers those combinations.

### Host checks before a merge

Before a merge, a test host runs only what CI does not cover (issue #823, owner decision
2026-12-27). CI already runs the test suites with the database security tests, each module alone,
the migration reset, the static checks and the equivalence check on the pull request's head, so a
host run does not repeat them. Ask for the host run when CI is green at the head and the review has
no open finding, so that a fix does not restart it.

`tools/host_check_plan.py` prints the list from the changed paths. It is advisory: it runs nothing,
and no CI job calls it.

| Changed | Host check |
|---|---|
| A migration, code that a migration imports (`MIGRATION_IMPORTS`), the migrate commands, the migration reset, the database session checks, or `requirements/**` | Every app to zero and forward again, compared with a fresh database; each changed migration reversed with rows; then `verify_audit_schema` and `verify_audit_runtime` |
| A module registry, `cya/routing/registries.py`, `cya/core/audit_schema.py` or `tools/audit_enforcement.py` | `verify_audit_schema` and `verify_audit_runtime` |
| `deploy/**` | A trial on a throwaway host before the release that ships it; the merge need not wait |
| Anything else | None |

A list without `--complete`, the caller's statement that it holds the whole change, gets every
row. List the change with `git diff --no-renames --name-only`, so that a rename shows both names. A
release candidate always gets the full host validation
([deployment runbook](deployment-runbook.md#post-deploy-checks)), which `--release` prints.

`tools/module_lane.py --labels <key|core>` prints a lane's labels for a local run.

