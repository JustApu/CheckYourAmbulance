"""Select the agency whose database the current synchronous work uses (SPEC 9.0.0 TEN-4, TEN-11).

The connection named "default" is the routing database, which has no agency tables, so a query
that runs with no agency selected fails instead of reaching agency data. use_agency() installs,
for the current thread only, a new connection under the name "default" that points at the
agency's database, and restores the previous connection when the block ends.

Rules (issue #363, plan revision 3):
- use_agency is synchronous only. Django keeps connections in a thread-critical asgiref.Local, so
  a connection installed in async code is not seen by a sync_to_async worker, nor the reverse.
  It therefore refuses to run while the current thread has a running event loop, and it can
  never be held across an await. Async code passes the agency id into the synchronous callback,
  which enters use_agency itself.
- It refuses to switch while the current "default" connection is inside a transaction, so a
  transaction never spans two databases.
- The connection it installs is closed when the block ends, so open connections follow
  concurrent work, not the number of agencies (TEN-11).
- Nothing global is changed: each block builds its own connection object from a copy of the
  default settings, with only NAME changed to the checked agency database name.
"""

import asyncio
import copy
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.utils import load_backend

from cya.routing import names

ROUTING_ALIAS = "routing"


class AgencyNotSelected(RuntimeError):
    """Agency data was requested with no agency selected."""


class AgencyContextInAsync(RuntimeError):
    """use_agency was entered while an event loop runs in this thread."""


@dataclass(frozen=True)
class Selection:
    agency_id: str
    database_name: str


_selected = ContextVar("cya_agency", default=None)

# Set only by the test runner (cya.testing.runner): the agency whose database the test settings
# already name as "default", and how a logical agency database name maps to its test database.
_test_selection = None
_test_physical_name = None


def selected():
    """The current Selection, or None when no agency is selected."""
    current = _selected.get()
    return current if current is not None else _test_selection


def current():
    """The current Selection; raise AgencyNotSelected when there is none."""
    selection = selected()
    if selection is None:
        raise AgencyNotSelected("no agency is selected for this work")
    return selection


def _physical(name):
    return _test_physical_name(name) if _test_physical_name else name


def _agency_connection(name):
    settings_dict = copy.deepcopy(connections.settings[DEFAULT_DB_ALIAS])
    settings_dict["NAME"] = _physical(name)
    backend = load_backend(settings_dict["ENGINE"])
    return backend.DatabaseWrapper(settings_dict, DEFAULT_DB_ALIAS)


def _refuse_in_async():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AgencyContextInAsync(
        "use_agency is synchronous only; pass the agency id into the synchronous callback"
    )


@contextmanager
def use_agency(agency_id, database_name=None):
    """Run the block against the agency's database; restore the previous connection afterwards.

    database_name defaults to the name derived from agency_id; either way it must match the
    TEN-4 pattern. Selecting the agency that is already selected changes nothing.
    """
    _refuse_in_async()
    agency_id = str(agency_id)
    name = names.checked(database_name or names.database_name(agency_id))
    already = selected()
    if already is not None and already.agency_id == agency_id:
        if already.database_name != name:
            raise names.InvalidDatabaseName("the selected agency has a different database name")
        yield already
        return
    previous = connections[DEFAULT_DB_ALIAS]
    if previous.in_atomic_block:
        raise RuntimeError("cannot switch agency inside a transaction")
    selection = Selection(agency_id, name)
    connection = _agency_connection(name)
    connections[DEFAULT_DB_ALIAS] = connection
    token = _selected.set(selection)
    try:
        yield selection
    finally:
        _selected.reset(token)
        try:
            connection.close()
        finally:
            connections[DEFAULT_DB_ALIAS] = previous


@contextmanager
def no_agency():
    """Run the block with no agency selected and "default" pointing at the routing database.

    For tests and for code that must prove it touches only routing data. Outside tests nothing
    is selected by default, so this only matters where a test selection is active.
    """
    global _test_selection
    _refuse_in_async()
    previous = connections[DEFAULT_DB_ALIAS]
    if previous.in_atomic_block:
        raise RuntimeError("cannot switch agency inside a transaction")
    settings_dict = copy.deepcopy(connections.settings[ROUTING_ALIAS])
    settings_dict["NAME"] = connections[ROUTING_ALIAS].settings_dict["NAME"]
    connection = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(
        settings_dict, DEFAULT_DB_ALIAS
    )
    saved_test, _test_selection = _test_selection, None
    connections[DEFAULT_DB_ALIAS] = connection
    token = _selected.set(None)
    try:
        yield
    finally:
        _selected.reset(token)
        _test_selection = saved_test
        try:
            connection.close()
        finally:
            connections[DEFAULT_DB_ALIAS] = previous
