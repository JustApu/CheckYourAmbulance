"""Whether an agency's database is at the schema the running code expects (SPEC 9.0.0 TEN-11).

Two parts, both seen by every application process:
- **The fence.** Agency.maintenance in the routing database is on while that agency's migration
  or restore is in progress (set_maintenance; for_agencies does it around migrate). While it is
  on, the agency is refused. A failed migration leaves it on.
- **The check.** With the fence off, an agency is "behind" when Django's migration executor finds
  migrations in this code that its database has not applied (a new release before migrate_agencies
  ran). "Current" is cached per process, keyed by the agency and its schema_generation, which every
  fence change increments, so no process keeps a pass made before a migration or restore. "Behind"
  is never cached.
"""

import threading
from contextlib import contextmanager

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models import F

from cya.routing.context import ROUTING_ALIAS

_current = set()
_lock = threading.Lock()


class SchemaBehind(RuntimeError):
    """The selected agency is fenced, or its database has migrations still to apply."""


def schema_behind():
    """True if the currently selected agency database has unapplied migrations."""
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connections[DEFAULT_DB_ALIAS])
    return bool(executor.migration_plan(executor.loader.graph.leaf_nodes()))


def require_current_schema(agency_id, maintenance=False, generation=0):
    """Raise SchemaBehind if the agency is fenced or behind; cache a pass for this generation."""
    if maintenance:
        raise SchemaBehind("agency is in maintenance")
    key = (agency_id, generation)
    if key in _current:
        return
    if schema_behind():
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
    """
    from django.db import transaction

    from cya.routing.models import Agency

    with transaction.atomic(using=ROUTING_ALIAS):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [FENCE_LOCK_WAIT_SECONDS])
        try:
            updated = Agency.objects.filter(pk=agency_id).update(
                maintenance=on, schema_generation=F("schema_generation") + 1
            )
        finally:
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = DEFAULT")
    if updated != 1:
        raise LookupError("no such agency")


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


def fenced(agency_id):
    """True if the agency is in maintenance now, read from the routing database (no cache)."""
    from cya.routing.models import Agency

    return Agency.objects.filter(pk=agency_id, maintenance=True).exists()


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
