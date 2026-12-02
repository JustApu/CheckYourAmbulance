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


def set_maintenance(agency_id, on):
    """Turn an agency's fence on or off in the routing database; every change bumps the generation."""
    from cya.routing.models import Agency

    updated = Agency.objects.filter(pk=agency_id).update(
        maintenance=on, schema_generation=F("schema_generation") + 1
    )
    if updated != 1:
        raise LookupError("no such agency")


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
