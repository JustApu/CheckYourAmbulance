"""Per-process cache of published checklist content that can never change (issue #278 Part K).

A published checklist version's item definitions and override entries, its kit placements, an
item row's requirement map row and a vehicle item requirement version row are frozen or
append-only once they exist (publication freeze triggers, checklists migration 0002 and kits
migration 0007; ItemRequirementMap and VehicleItemRequirementVersion are append-only). Their
content can be kept per process, keyed by row id, and reused by every later resolution.

Only that content is cached. What depends on an instant stays uncached: which version and
override govern, which requirement version is in force, vehicle slots, kits and deviations.
No resolved checklist is cached.

A value enters the shared cache only after the transaction that read it commits. Inside an
atomic block it is handed to transaction.on_commit, which Django discards when the block or
savepoint that registered it rolls back; a value read in a transaction is never reused before
that commit. A version published and then rolled back can therefore not leave content behind
that a later, different publication of the same id would be served. Values are immutable:
frozen dataclasses, tuples and read-only mappings.
"""

import threading
from collections import OrderedDict
from contextlib import contextmanager

from django.db import connection, transaction

_enabled = True


class _LRU:
    def __init__(self, maxsize):
        self.maxsize = maxsize
        self._data = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            try:
                value = self._data[key]
            except KeyError:
                return None
            self._data.move_to_end(key)
            return value

    def put_many(self, items):
        with self._lock:
            for key, value in items:
                self._data[key] = value
                self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self):
        with self._lock:
            self._data.clear()

    def __len__(self):
        return len(self._data)


# (template version id, override version id or "") -> tuple of Requirement, overlay applied.
version_requirements = _LRU(256)
# template version id -> tuple of (placement id, definition id, display order), display order.
version_placements = _LRU(256)
# item definition id -> its ItemRequirementMap requirement id ("" for a row of no requirement).
item_requirement_map = _LRU(65536)
# vehicle item requirement version id -> RequirementVersionContent.
requirement_versions = _LRU(65536)

_CACHES = (version_requirements, version_placements, item_requirement_map, requirement_versions)


def enabled():
    return _enabled


def _scoped(key):
    """Key an entry by the selected agency as well (TEN-3, issue #363): agency databases are
    separate, so the same identifier can name different rows in two agencies (a copied database
    keeps every identifier)."""
    from cya.routing.context import current

    return (current().agency_id, key)


def lookup(cache, key):
    """The cached value, or None when the cache is off or has no value."""
    return cache.get(_scoped(key)) if _enabled else None


def remember(cache, items):
    """Store (key, value) pairs once the reading transaction commits (at once in autocommit)."""
    from cya.view_as.context import current_frame, guard_effect

    # Published content is safe to read from an existing process cache, but a read-only
    # request must not populate the shared cache on a miss. The route can still render from
    # its database reads without turning a harmless miss into a refused view-as request.
    if current_frame() is not None:
        return
    guard_effect("SHARED_CACHE_WRITE")
    if not _enabled:
        return
    items = [(_scoped(key), value) for key, value in items]
    if not items:
        return
    if connection.in_atomic_block:
        transaction.on_commit(lambda: cache.put_many(items))
    else:
        cache.put_many(items)


def clear():
    for cache in _CACHES:
        cache.clear()


@contextmanager
def disabled():
    """Turn the cache off (tests and before/after measurement)."""
    global _enabled
    previous = _enabled
    _enabled = False
    try:
        yield
    finally:
        _enabled = previous


__all__ = [
    "clear",
    "disabled",
    "enabled",
    "item_requirement_map",
    "lookup",
    "remember",
    "requirement_versions",
    "version_placements",
    "version_requirements",
]
