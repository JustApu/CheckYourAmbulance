# Routing concurrency: leases, locks and the fence

**Non-normative.** This page gathers in one place how requests, jobs, migrations and lifecycle
changes of an agency avoid one another. It summarizes rules whose normative home is
[SPEC.md](../SPEC.md) §17.9 (TEN-4, TEN-10, TEN-11, TEN-14, TEN-15; TIME-5 for zone changes), and
whose detailed statement is the docstring of the code named in each section. **Where this page
and SPEC.md differ, SPEC.md wins; where it and the code differ, fix this page.** It adds no rule
of its own.

Read it before changing `cya/routing/middleware.py`, `cya/routing/schema.py`,
`cya/routing/troubleshoot_read.py` or `cya/view_as/`, or when reviewing such a change.

## The three mechanisms

| Mechanism | What it is | Who takes it | What it excludes |
|---|---|---|---|
| **Request lease** (`schema.request_lease`) | A shared row lock (`LOCK IN SHARE MODE`) on the agency's `routing_agency` row, held in a routing-database transaction for the whole request | Every routed request (`middleware.agency_request`), the troubleshooting and view-as reader (`troubleshoot_read.agency_reader`) | Any change that UPDATEs the agency's routing row: raising or lowering the fence, and starting, cancelling or ending an offboarding (each changes `routing_agency.state`). Those wait until every lease is released. Leases do not exclude one another. |
| **Agency lock** (`schema.agency_lock`) | A MariaDB named lock (`GET_LOCK`) per agency, on the routing connection, named by `schema.lock_name` (which hashes in the routing database's name, so two deployments on one server never share a lock) | Recurring jobs run through `for_agencies`, a migration (after it raises the fence), the offboarding drop, audit delivery, a restore's fence takeover, zone changes (`zone_changes`) | Another holder of the same agency's lock. Requests never take it. |
| **The fence** (`routing_agency.maintenance` with `maintenance_reason`, `maintenance_operation` and `schema_generation`) | A flag in the routing row, held by one holder: `MIGRATE`, `MANUAL` (an operator), `RESTORE` or `ZONE` (a time-zone change) | `for_agencies -- migrate` (`begin_migration`, `finish_migration`), `agency_maintenance`, a restore, `zone_changes` (`raise_zone_fence`, `lower_zone_fence`) | While it is up, every request, reader and job of the agency is refused. Every change to it increments `schema_generation`. |

SPEC basis: TEN-11 ("Until an agency's database is at the expected schema version, that agency is
refused; other agencies keep working"). The holder rules came from reviews on PR #395 and PR #496;
the `schema.py` docstrings record them.

## What a request lease guarantees

- **Fence and lease.** Raising the fence is an UPDATE of the leased row, so it waits for every
  request that holds a lease (up to `FENCE_LOCK_WAIT_SECONDS`, 900 s; if that wait times out,
  the fence is not changed and the error propagates, so a migration never starts). When it
  returns, no request that passed the fence check is still running. A request that takes its
  lease afterwards reads `maintenance` under the lease and is refused (503, "Agency being
  upgraded").
- **State and lease.** Starting, cancelling and ending an offboarding change `routing_agency.state`
  and wait for leases the same way, so the state that `middleware._selection_current` reads under
  the lease holds until the request ends.
- **Drop and lease.** The offboarding job commits its drop-begun record under the agency row's lock
  before it takes the agency lock and drops the database. `request_lease` treats an agency
  whose drop has begun as having no routing row (`schema.drop_begun`), so no request selected
  earlier reaches a database that is being dropped.
- **Schema check.** Under the lease, `require_current_schema` refuses an agency whose recorded
  migrations (`routing_agency.applied_migrations`, written when the fence is lowered and by
  provisioning) lack one of this code's migrations. A pass is cached per process by
  `(agency, schema_generation)`; a failure is never cached. Because every fence change moves the
  generation, no process keeps a pass from before a migration or restore.

## What the agency lock guards

- **Jobs among themselves.** Recurring jobs run each agency under its lock (`for_agencies`,
  `JOB_LOCK_TIMEOUT` 60 s). Under the lock, each re-reads the fence (`fence_of`) and the drop
  (`drop_begun`) before it touches the database, so it sees a fence raised or a drop begun while
  it waited.
- **Migration after jobs.** A migration raises the fence first, waits the drain
  (`schema.drain_seconds()`: at least the configured drain and one live-update reauthorization
  interval plus 5 s, so every open socket rechecks the fence), then takes the agency lock
  (`MIGRATE_LOCK_TIMEOUT` 900 s). A job that was running finishes first. No new job starts,
  because the fence refuses it.
- **Fence changed while waiting.** Under the lock, a migration runs nothing until `fence_of`
  shows the fence still up at the generation it drained. If another migration lowered the fence,
  an operator's `--off` did, or a restore claimed it, the generation has moved: the migration
  raises (or keeps) the fence again and drains again.
- **Lowering under the lock.** `finish_migration` records the applied migrations and lowers the
  fence before the lock is released, so no other migration of the agency runs between that read
  and the UPDATE.
- **The drop.** It waits for the agency lock (and for the agency's full backup, by its file lock)
  before it drops the database.

## Who may lower the fence

| Holder | A migration under it | `agency_maintenance --off` | Lowered by |
|---|---|---|---|
| `MIGRATE` | Migrates and lowers it (a retry after a failed migration finishes and lowers it) | Lowers it | The migration, or `--off` |
| `MANUAL` | Migrates and records, leaves it up | Lowers it | `--off` |
| `RESTORE` | Refuses and runs nothing (`RestoreInProgress`) | Refused (`RestoreInProgress`) | `--restore-done` makes it `MANUAL`, then `--off` |
| `ZONE` | Migrates and records, leaves it up | Lowers it only while the change's agency transaction has not committed (`ZoneChangeCommitted` otherwise) | `apply_zone_changes` (`lower_zone_fence`) |

Lowering always reads the agency database's applied migrations first, as the schema owner, while
the fence is still up, and stores them in the same UPDATE. If they cannot be read, the fence stays
up. A failed migration leaves the fence up.

## The `SelectionChanged` retry in `AgencyMiddleware`

A request selects its agency from the session (`agency_for_session`) before it takes its lease.
Between the two, the agency's state may change. Under the lease, `agency_request` checks that the
state still matches the selection:

- an **active** selection needs `routing_agency.state` to be ACTIVE;
- an **offboarding** selection needs the same open offboarding, not yet due.

If not, it raises `SelectionChanged` **before the view runs**. The middleware then selects once
more from the session and retries, at most once (two attempts in all). The second selection gets
the agency's new state: an agency that started offboarding is selected read-only with TEN-14's
rules, and one whose offboarding was cancelled is selected active again. If the second attempt
also fails, or the view had already started, the request gets 503.

**A raised fence is not a `SelectionChanged`.** A fence seen at selection, or under the lease,
raises `AgencyUnavailable`. The request is refused (503) and not retried; it waits for the
migration. The scenario tests check both paths (`cya/routing/test_lifecycle_scenario.py`).

## Offboarding connections

An offboarding selection (TEN-14) reaches the agency database only through a read-only connection
that screens each statement (`use_agency(read_only=True, guard_statements=True)`). That includes
sign-in and sign-out, which record themselves in the routing audit log instead
(`cya.accounts.signin.record_offboarding`). `cya.view_as.offboarding` admits only the agency's
Administrators and frames their requests read-only. Sign-out (`POST /auth/logout/`) is admitted
without a frame, but its connection is still read-only. From the drop's due instant, the
selection is refused whether or not the drop has run.

## View-as and the troubleshooting reader

A system administrator's view-as request (TEN-15) and the scoped troubleshooting pages (TEN-8) do
not use the session's agency. View-as ignores any agency id in the administrator's session.
`AgencyMiddleware` hands the request to `troubleshoot_read.agency_reader` with the agency named
by the view-as context. The reader:

- takes only an **ACTIVE** agency whose routing name matches its id (TEN-14: troubleshooting stays
  limited to active agencies);
- holds the same request lease, and refuses (as "upgrading") while the fence is up, the drop has
  begun or the schema is behind;
- reads the state **again under the lease** (`troubleshoot_read._still_active`, issue #509). An
  offboarding started or a suspension committed after the lookup refuses the read before any agency
  data is read, as `_selection_current` does for ordinary requests. There is no retry: the
  troubleshooting page or view-as request is refused;
- always opens a new, read-only connection (`use_agency(read_only=True)`); for view-as, statements
  are screened by the view-as frame.

It bypasses the normal selection because the administrator is not one of the agency's users and
has no agency in their session. The agency comes from the audited view-as or troubleshooting
grant, never from the session. Starting offboarding also rechecks open view-as connections of the
agency (`view_as.closing.recheck_agency`).

## Lifecycle at a glance

```text
provisioned ──► ACTIVE ──start──► OFFBOARDING ──drop due, drop job──► CLOSED
   (TEN-10)       ▲                    │
                  └─────cancel─────────┘   (refused once the drop has begun)

ACTIVE with the fence up: refused (503) until the holder lowers it.
```

The scenario tests in `cya/routing/test_lifecycle_scenario.py` take one agency through these
states in order. Each step's own tests are listed in that file's docstring.
