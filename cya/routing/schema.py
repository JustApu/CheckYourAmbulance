"""Whether an agency's database is at the schema the running code expects (SPEC 9.0.0 TEN-11).

An agency is "behind" when Django's migration executor finds migrations in this code that its
database has not applied. Until its migration completes, that agency is refused; other agencies
keep working. The result "current" is cached per process (a deploy restarts the process); "behind"
is never cached, so an agency is served again as soon as its migration finishes.
"""

import threading

from django.db import DEFAULT_DB_ALIAS, connections

_current = set()
_lock = threading.Lock()


class SchemaBehind(RuntimeError):
    """The selected agency's database has migrations still to apply."""


def schema_behind():
    """True if the currently selected agency database has unapplied migrations."""
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connections[DEFAULT_DB_ALIAS])
    return bool(executor.migration_plan(executor.loader.graph.leaf_nodes()))


def require_current_schema(agency_id):
    """Raise SchemaBehind unless the selected agency's schema is current; cache a pass."""
    if agency_id in _current:
        return
    if schema_behind():
        raise SchemaBehind("agency database has migrations to apply")
    with _lock:
        _current.add(agency_id)


def forget():
    """Clear the cache (tests, and after migrating in this process)."""
    with _lock:
        _current.clear()
