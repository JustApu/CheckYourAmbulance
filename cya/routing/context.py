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


class AgencyCredentialsMissing(RuntimeError):
    """The runtime credentials file for an agency database is missing or unsafe."""


# Set only by the test runner: tests connect with the test settings' own account.
_test_shared_credentials = False

CREDENTIAL_KEYS = frozenset({"CYA_DB_USER", "CYA_DB_PASSWORD"})


def runtime_credentials(name):
    """(user, password) of the agency database's own runtime account (SPEC 9.0.0 TEN-10).

    Each agency has its own runtime account, with privileges on its database only, so one
    login cannot serve two agencies. Its credentials live outside the repository and the routing
    database, in <CYA_AGENCY_CREDENTIALS_DIR>/<database name>.env. That file is owned by the
    service, not readable by others, and holds exactly CYA_DB_USER and CYA_DB_PASSWORD. Anything
    else fails closed.
    """
    import os
    import stat

    from django.conf import settings

    directory = getattr(settings, "CYA_AGENCY_CREDENTIALS_DIR", "")
    if not directory:
        raise AgencyCredentialsMissing("CYA_AGENCY_CREDENTIALS_DIR is not configured")
    path = os.path.join(directory, names.checked(name) + ".env")
    try:
        status = os.stat(path)
    except FileNotFoundError as error:
        raise AgencyCredentialsMissing("no runtime credentials for this agency") from error
    if status.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise AgencyCredentialsMissing("agency credentials file is readable by others")
    values = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or key not in CREDENTIAL_KEYS or key in values or not value:
                raise AgencyCredentialsMissing("agency credentials file is malformed")
            values[key] = value
    if set(values) != CREDENTIAL_KEYS:
        raise AgencyCredentialsMissing("agency credentials file is incomplete")
    return values["CYA_DB_USER"], values["CYA_DB_PASSWORD"]


def _agency_settings(name):
    """Connection settings for an agency database: its name and, at runtime, its own login."""
    from django.conf import settings

    settings_dict = copy.deepcopy(connections.settings[DEFAULT_DB_ALIAS])
    settings_dict["NAME"] = _physical(name)
    if settings.CYA_DATABASE_ROLE == "runtime" and not _test_shared_credentials:
        settings_dict["USER"], settings_dict["PASSWORD"] = runtime_credentials(name)
    return settings_dict


def _agency_connection(name):
    settings_dict = _agency_settings(name)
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
    # The id and the name must be the deterministic TEN-4 pair, checked before any connection.
    name = names.matching(agency_id, database_name or names.database_name(agency_id))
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
