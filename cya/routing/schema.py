"""Whether an agency's database is at the schema the running code expects (SPEC 9.0.0 TEN-11).

Two parts, both seen by every application process:
- **The fence.** Agency.maintenance in the routing database is on while that agency's migration
  or restore is in progress (set_maintenance; for_agencies does it around migrate). While it is
  on, the agency is refused. A failed migration leaves it on.
- **The record.** Lowering the fence (set_maintenance) first reads the migrations applied in the
  agency's database, as the schema owner, and stores them in its routing row
  (Agency.applied_migrations) in the same UPDATE that lowers the fence. for_agencies lowers it only
  after its migrate succeeds; provisioning writes the record with the routing row (issue #392).
- **The check.** With the fence off, an agency is "behind" when this code has a migration that the
  record lacks (a new release before migrate_agencies ran). The code's migrations come from its
  migration files, with no database connection, and the record from the routing row, so the
  runtime never reads django_migrations, which its login is not granted. A recorded migration the
  code lacks (a rollback release) does not make the agency behind. A missing or unreadable record
  counts as behind, so the agency is refused until its next schema-owner migrate. "Current" is
  cached per process, keyed by the agency and its schema_generation, which every fence change
  increments, so no process keeps a pass made before a migration or restore. "Behind" is never
  cached.
"""

import functools
import json
import threading
from contextlib import contextmanager

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models import F

from cya.routing.context import ROUTING_ALIAS, current, use_agency

_current = set()
_lock = threading.Lock()


class SchemaBehind(RuntimeError):
    """The selected agency is fenced, or its database has migrations still to apply."""


class MigrationRecordUnreadable(RuntimeError):
    """This login cannot read the agency database's django_migrations (only the schema owner can)."""


@functools.cache
def code_migrations():
    """(app_label, name) of every migration in this code, from its files; no database is read."""
    from django.db.migrations.loader import MigrationLoader

    return frozenset(MigrationLoader(None, ignore_no_migrations=True).graph.nodes)


def database_migrations():
    """The migrations applied in the selected agency's database, as a sorted [[app, name], ...].

    Read from its django_migrations table, so only the schema owner can: a runtime login does not
    see the table, and is refused here rather than recording nothing.
    """
    from django.db.migrations.loader import MigrationLoader
    from django.db.migrations.recorder import MigrationRecorder

    current()  # an agency must be selected; "default" is otherwise the routing database
    connection = connections[DEFAULT_DB_ALIAS]
    if not MigrationRecorder(connection).has_table():
        raise MigrationRecordUnreadable("the agency's migration record cannot be read")
    # The loader's view, so a squashed migration counts as applied once all it replaces are.
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    return sorted([app, name] for app, name in loader.applied_migrations)


def _parsed(value):
    """The stored record as a frozenset of (app, name); None if absent or malformed."""
    if value is None:
        return None
    try:
        pairs = json.loads(value) if isinstance(value, str | bytes) else value
        if not isinstance(pairs, list):
            return None
        recorded = frozenset((app, name) for app, name in pairs)
    except (TypeError, ValueError):
        return None
    if not all(isinstance(app, str) and isinstance(name, str) for app, name in recorded):
        return None
    return recorded


def recorded_migrations(agency_id, generation):
    """The agency's recorded migrations, read from its routing row at this schema_generation.

    None when the row has no record, the record is malformed, or the generation has moved on (the
    fence changed after the caller read it): each counts as behind. Needs only SELECT on
    routing_agency, the runtime routing login's one privilege.
    """
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT applied_migrations FROM routing_agency"
            " WHERE id = %s AND schema_generation = %s",
            [str(agency_id), generation],
        )
        row = cursor.fetchone()
    return _parsed(row[0]) if row else None


def schema_behind(recorded):
    """True unless every migration in this code is in the recorded set (None: no record)."""
    return recorded is None or not code_migrations() <= recorded


def require_current_schema(agency_id, maintenance=False, generation=0):
    """Raise SchemaBehind if the agency is fenced or behind; cache a pass for this generation."""
    if maintenance:
        raise SchemaBehind("agency is in maintenance")
    key = (agency_id, generation)
    if key in _current:
        return
    if schema_behind(recorded_migrations(agency_id, generation)):
        raise SchemaBehind("agency database has migrations to apply")
    with _lock:
        _current.add(key)


# How long raising or lowering the fence waits for in-flight requests to release their leases.
FENCE_LOCK_WAIT_SECONDS = 900


def set_maintenance(agency_id, on):
    """Turn an agency's fence on or off in the routing database; every change bumps the generation.

    The UPDATE needs the agency row's exclusive lock, so it waits until every in-flight request of
    that agency has released its shared lease (request_lease): when it returns, no request that
    passed the fence check before it is still running. If the wait times out, the fence is not
    changed and the error propagates, so a migration never starts.

    Lowering it first reads the agency database's applied migrations (database_migrations, schema
    owner only) while the fence is still up, and the same UPDATE stores them as the agency's record
    (issue #392). If they cannot be read, the error propagates and the fence stays up.
    """
    from django.db import transaction

    from cya.routing.models import Agency

    values = {"maintenance": on, "schema_generation": F("schema_generation") + 1}
    if not on:
        values["applied_migrations"] = _read_record(agency_id)
    with transaction.atomic(using=ROUTING_ALIAS):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [FENCE_LOCK_WAIT_SECONDS])
        try:
            updated = Agency.objects.filter(pk=agency_id).update(**values)
        finally:
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = DEFAULT")
    if updated != 1:
        raise LookupError("no such agency")


def _read_record(agency_id):
    """database_migrations() of the agency named by its routing row."""
    from cya.routing.models import Agency

    row = Agency.objects.filter(pk=agency_id).values_list("database_name", flat=True).first()
    if row is None:
        raise LookupError("no such agency")
    with use_agency(agency_id, row):
        return database_migrations()


@contextmanager
def request_lease(agency_id):
    """Hold a shared lock on the agency's routing row for one request (TEN-11).

    Yields (maintenance, schema_generation) read under the lock, or None when the agency has no
    routing row (only the test runner's agency). Raising the fence waits for every such lease, so
    a migration never overlaps a request that was already running; a request that takes its lease
    after the fence went up reads it and is refused.
    """
    from django.db import transaction

    with transaction.atomic(using=ROUTING_ALIAS):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "SELECT maintenance, schema_generation FROM routing_agency WHERE id = %s"
                " LOCK IN SHARE MODE",
                [str(agency_id)],
            )
            row = cursor.fetchone()
        yield (bool(row[0]), int(row[1])) if row else None


class AgencyBusy(RuntimeError):
    """Another job or migration holds the agency's lock."""


@contextmanager
def agency_lock(agency_id, timeout):
    """Hold the agency's MariaDB named lock (on the routing connection) for the block.

    Wrapped jobs hold it while they run and a migration waits for it after raising the fence, so a
    migration never starts while a job is still working in that agency. MariaDB frees the lock if
    the connection ends.
    """
    name = "cya:agency:" + str(agency_id)
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, timeout])
        (got,) = cursor.fetchone()
    if got != 1:
        raise AgencyBusy("agency is busy with another job or migration")
    try:
        yield
    finally:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def drain_seconds():
    """How long a migration waits after raising the fence (TEN-11).

    At least the configured drain (which covers proxied requests) and at least one live-update
    reauthorization interval plus a margin, so every open socket rechecks the fence first. It
    cannot be configured away.
    """
    from django.conf import settings

    return max(settings.CYA_MIGRATION_DRAIN_SECONDS, settings.CYA_LIVE_AUTH_RECHECK_SECONDS + 5)


def fence_of(agency_id):
    """(maintenance, schema_generation), read now from the routing database."""
    from cya.routing.models import Agency

    return Agency.objects.values_list("maintenance", "schema_generation").get(pk=agency_id)


def forget():
    """Clear this process's cache (tests)."""
    with _lock:
        _current.clear()
