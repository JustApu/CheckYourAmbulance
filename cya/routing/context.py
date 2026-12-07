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
  default settings. NAME becomes the checked agency database name (cyaa + the agency id in hex,
  TEN-4). In the runtime role, USER and PASSWORD also become that agency's own runtime login,
  read from its credentials file (runtime_credentials, TEN-10). The schema-owner role keeps its
  own login.
"""

import asyncio
import copy
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.utils import load_backend

from cya.routing import names

ROUTING_ALIAS = "routing"

_VIEW_AS_SQL_DML = re.compile(r"\b(?:DELETE|INSERT|REPLACE|UPDATE)\b", re.IGNORECASE)
_VIEW_AS_SQL_SELECT_EFFECT = re.compile(
    r"\b(?:INTO\s+(?:OUTFILE|DUMPFILE)|FOR\s+UPDATE|GET_LOCK|RELEASE_LOCK|"
    r"RELEASE_ALL_LOCKS|NEXT\s+VALUE\s+FOR|NEXTVAL\s*\()\b",
    re.IGNORECASE,
)


class AgencyNotSelected(RuntimeError):
    """Agency data was requested with no agency selected."""


class AgencyContextInAsync(RuntimeError):
    """use_agency was entered while an event loop runs in this thread."""


@dataclass(frozen=True)
class Selection:
    agency_id: str
    database_name: str
    # TEN-11 fence as read from the routing database for this request (cya.routing.schema).
    maintenance: bool = False
    schema_generation: int = 0
    # True when read from a routing row, which a request then leases (cya.routing.schema).
    # Only the test runner's agency has no routing row.
    routed: bool = False
    # The open offboarding record's id when the agency is offboarding (TEN-14): its requests
    # then reach the agency database read-only (cya.routing.middleware.agency_request).
    offboarding_id: str | None = None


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


def physical_name(name):
    """The server's name for an agency database: the checked TEN-4 name, or under the test
    runner the test database that stands for it."""
    return _physical(names.checked(name))


ROUTING, AGENCY = "routing", "agency"


class UnidentifiedDatabase(ValueError):
    """A connection names neither the routing database nor an agency database."""


def _routing_name():
    """The routing database's name, from the configured "routing" alias.

    Under the test runner that alias names the routing test database (its TEST NAME, or a
    parallel worker's clone of it); otherwise it must be CYA_ROUTING_DB_NAME. A routing name of
    the TEN-4 agency form is refused, so the two kinds can never be confused.
    """
    from django.conf import settings

    name = connections.settings[ROUTING_ALIAS].get("NAME")
    if _test_physical_name is None and name != settings.CYA_ROUTING_DB_NAME:
        raise UnidentifiedDatabase("the routing alias does not name CYA_ROUTING_DB_NAME")
    if not isinstance(name, str) or not name or names.PATTERN.fullmatch(name):
        raise UnidentifiedDatabase("the routing database name is not usable")
    return name


def _agency_name(name):
    """True if name is an agency database: TEN-4, or under the test runner its test database
    (the "default" test database itself, or "<default test name>_<TEN-4 name>")."""
    if not isinstance(name, str):
        return False
    if _test_physical_name is None:
        return bool(names.PATTERN.fullmatch(name))
    base = connections.settings[DEFAULT_DB_ALIAS].get("NAME")
    if name == base:
        return True
    rest = name.removeprefix(f"{base}_")
    return rest != name and bool(names.PATTERN.fullmatch(rest))


def database_kind(alias, name):
    """ROUTING or AGENCY for a connection with this alias naming this database (issue #371).

    The one decision used by the runtime privilege check, verify_audit_runtime and
    audit_runtime_grants, so they cannot disagree. Only the configured "routing" and "default"
    aliases are recognized; the routing alias must name the routing database, while the default
    alias may name that database or a known agency database. Every other alias fails closed.
    """
    routing = _routing_name()
    if alias not in {ROUTING_ALIAS, DEFAULT_DB_ALIAS}:
        raise UnidentifiedDatabase("unknown database alias")
    if alias == ROUTING_ALIAS:
        if name != routing:
            raise UnidentifiedDatabase("the routing alias names another database")
        return ROUTING
    if name == routing:
        return ROUTING
    if _agency_name(name):
        return AGENCY
    raise UnidentifiedDatabase("the database is neither the routing database nor an agency's")


class AgencyCredentialsMissing(RuntimeError):
    """The runtime credentials file for an agency database is missing or unsafe."""


# Set only by the test runner: tests connect with the test settings' own account.
_test_shared_credentials = False

CREDENTIAL_KEYS = frozenset({"CYA_DB_USER", "CYA_DB_PASSWORD"})


def runtime_credentials(name):
    """(user, password) of the agency database's own runtime account (SPEC 9.0.0 TEN-10).

    Each agency has its own runtime account, with privileges on its database only, so one
    login cannot serve two agencies. Its credentials live outside the repository and the routing
    database, in <CYA_AGENCY_CREDENTIALS_DIR>/<database name>.env, read directly by the
    application process. Required, or the connection is refused:
    - the directory is a real directory owned by root or the service user, and not writable by
      group or others;
    - the file is a regular file, not a symlink, owned by the service user (the process's
      effective uid), with no group or other permissions (0400 or 0600). A root process (the
      host-alert relay export, which writes a root-only host copy, #439) may read a file the
      service user owns: as root the directory must be root's own and writable by no one else,
      so only root can have placed the file;
    - it holds exactly CYA_DB_USER and CYA_DB_PASSWORD, once each.
    """
    import os
    import stat

    from django.conf import settings

    directory = getattr(settings, "CYA_AGENCY_CREDENTIALS_DIR", "")
    if not directory:
        raise AgencyCredentialsMissing("CYA_AGENCY_CREDENTIALS_DIR is not configured")
    service_uid = os.geteuid()
    try:
        folder = os.lstat(directory)
    except FileNotFoundError as error:
        raise AgencyCredentialsMissing("agency credentials directory is missing") from error
    if not stat.S_ISDIR(folder.st_mode):
        raise AgencyCredentialsMissing("agency credentials directory is not a directory")
    if folder.st_uid not in (0, service_uid) or folder.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise AgencyCredentialsMissing("agency credentials directory is not protected")
    path = os.path.join(directory, names.checked(name) + ".env")
    try:
        status = os.lstat(path)
    except FileNotFoundError as error:
        raise AgencyCredentialsMissing("no runtime credentials for this agency") from error
    if not stat.S_ISREG(status.st_mode):
        raise AgencyCredentialsMissing("agency credentials file is not a regular file")
    if status.st_uid != service_uid and service_uid != 0:
        raise AgencyCredentialsMissing("agency credentials file is not owned by the service")
    if status.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise AgencyCredentialsMissing("agency credentials file is readable by others")
    values = {}
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), encoding="utf-8") as handle:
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


def _agency_connection(name, *, read_only=False):
    settings_dict = _agency_settings(name)
    backend = load_backend(settings_dict["ENGINE"])
    connection = backend.DatabaseWrapper(settings_dict, DEFAULT_DB_ALIAS)
    if read_only:
        _make_read_only(connection)
    return connection


class ReadOnlyNotEnforced(RuntimeError):
    """The session did not report read-only after SET SESSION TRANSACTION READ ONLY."""


def _make_read_only(connection):
    """Every physical connection this wrapper opens is read-only in MariaDB (issue #369).

    The setting is applied when the connection is made, so a reconnect gets it too, and checked
    before the wrapper is used: any INSERT, UPDATE or DELETE then fails with error 1792.
    """
    initialize = connection.init_connection_state

    def init_connection_state():
        initialize()
        cursor = connection.connection.cursor()
        try:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            value = _session_read_only(cursor)
        finally:
            cursor.close()
        if int(value) != 1:
            raise ReadOnlyNotEnforced("the agency connection is not read-only")

    connection.init_connection_state = init_connection_state


def _session_read_only(cursor):
    """The session's read-only flag: transaction_read_only from MariaDB 11.1, else tx_read_only."""
    for variable in ("transaction_read_only", "tx_read_only"):
        try:
            cursor.execute(f"SELECT @@session.{variable}")
        except Exception as error:  # 1193: unknown system variable on this server version
            if getattr(error, "args", (None,))[0] == 1193:
                continue
            raise
        return cursor.fetchone()[0]
    raise ReadOnlyNotEnforced("the server reports no read-only session variable")


def _refuse_in_async():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AgencyContextInAsync(
        "use_agency is synchronous only; pass the agency id into the synchronous callback"
    )


def _view_as_read_only_execute(execute, sql, params, many, context):
    """Refuse database writes and changes that could weaken the read-only boundary."""
    statement = _view_as_sql_code(sql.lstrip())
    command = statement.split(None, 1)[0].upper() if statement else ""
    requests_read_write = re.search(r"\bTRANSACTION\s+READ\s+WRITE\b", statement, re.IGNORECASE)
    has_multiple_statements = any(part.strip() for part in statement.split(";")[1:])
    # MariaDB READ ONLY does not prevent writes to temporary tables or server-side files.
    writes_agency_state = (
        has_multiple_statements
        or command
        in {
            "ALTER",
            "ANALYZE",
            "CHANGE",
            "CALL",
            "CHECK",
            "CREATE",
            "DELETE",
            "DROP",
            "DO",
            "FLUSH",
            "GRANT",
            "HANDLER",
            "INSERT",
            "INSTALL",
            "KILL",
            "LOAD",
            "LOCK",
            "OPTIMIZE",
            "PURGE",
            "RENAME",
            "REPAIR",
            "REPLACE",
            "RESET",
            "REVOKE",
            "SHUTDOWN",
            "STOP",
            "TRUNCATE",
            "UNINSTALL",
            "UNLOCK",
            "UPDATE",
            "USE",
            "XA",
        }
        or (
            command == "WITH"
            and (_VIEW_AS_SQL_DML.search(statement) or _VIEW_AS_SQL_SELECT_EFFECT.search(statement))
        )
        or (command == "SELECT" and _VIEW_AS_SQL_SELECT_EFFECT.search(statement))
        or (
            command == "EXPLAIN"
            and re.search(
                r"\b(?:ANALYZE|CALL|DELETE|INSERT|REPLACE|UPDATE)\b",
                statement,
                re.IGNORECASE,
            )
        )
        or (command == "START" and not re.match(r"START\s+TRANSACTION\b", statement, re.IGNORECASE))
    )
    changes_session_policy = bool(
        (requests_read_write and command in {"SET", "START"})
        or (
            command == "SET"
            and re.search(
                r"\b(?:GLOBAL|PASSWORD|PERSIST(?:_ONLY)?|ROLE|"
                r"transaction_read_only|tx_read_only)\b",
                statement,
                re.IGNORECASE,
            )
        )
    )
    if writes_agency_state:
        from cya.view_as.context import guard_effect

        guard_effect("AGENCY_STATE_WRITE")
    if changes_session_policy:
        from cya.view_as.context import guard_effect

        guard_effect("AGENCY_SESSION_CHANGE")
    try:
        return execute(sql, params, many, context)
    except Exception as error:
        if error.args and error.args[0] == 1792:
            from cya.view_as.context import guard_effect

            guard_effect("AGENCY_STATE_WRITE")
        raise


def _view_as_sql_code(sql):
    """Keep executable SQL tokens while masking quoted values and ordinary comments."""
    result = []
    index = 0
    while index < len(sql):
        char = sql[index]
        if char in "'\"`":
            quote = char
            result.append(" ")
            index += 1
            while index < len(sql):
                if sql[index] == "\\" and quote != "`":
                    result.append(" ")
                    index += 2
                elif sql[index] == quote:
                    result.append(" ")
                    index += 1
                    if index < len(sql) and sql[index] == quote:
                        result.append(" ")
                        index += 1
                    else:
                        break
                else:
                    result.append(" " if sql[index] not in "\r\n" else sql[index])
                    index += 1
            continue
        if sql.startswith("/*", index):
            closing = sql.find("*/", index + 2)
            if closing < 0:
                result.append(" ")
                break
            body = sql[index + 2 : closing]
            if body.startswith("!") or body[:2].lower() == "m!":
                body = body[1:] if body.startswith("!") else body[2:]
                body = re.sub(r"^\s*\d{5,6}\s*", "", body, count=1)
                result.append(_view_as_sql_code(body))
            else:
                result.append(" ")
            index = closing + 2
            continue
        if sql.startswith("#", index) or (
            sql.startswith("--", index)
            and (index + 2 == len(sql) or sql[index + 2].isspace() or ord(sql[index + 2]) < 32)
        ):
            newline = sql.find("\n", index)
            result.append(" " if newline < 0 else "\n")
            index = len(sql) if newline < 0 else newline + 1
            continue
        result.append(char)
        index += 1
    return "".join(result)


@contextmanager
def use_agency(agency_id, database_name=None, *, read_only=False, guard_statements=False):
    """Run the block against the agency's database; restore the previous connection afterwards.

    database_name defaults to the name derived from agency_id; either way it must match the
    TEN-4 pattern. Selecting the agency that is already selected changes nothing, unless
    read_only is set: then the block always gets a new connection whose sessions are read-only
    (troubleshooting access, issue #369). guard_statements (with read_only) also screens each
    statement as view-as does, so a write is refused and recorded inside a read-only frame
    (an offboarding agency's Administrator, TEN-14).
    """
    if guard_statements and not read_only:
        raise ValueError("guard_statements needs read_only")
    _refuse_in_async()
    agency_id = str(agency_id)
    # View-as may use an agency connection only through the verified read-only boundary, and it
    # may never select a different agency than the one bound to the access.
    from cya.view_as.context import current as current_view_as

    view_as = current_view_as()
    if view_as is not None:
        from cya.view_as.context import guard_effect

        if agency_id != view_as.agency_id:
            guard_effect("AGENCY_SELECTION_MISMATCH")
            raise RuntimeError("view-as agency selection mismatch")
        read_only = True
    # The id and the name must be the deterministic TEN-4 pair, checked before any connection.
    name = names.matching(agency_id, database_name or names.database_name(agency_id))
    already = selected()
    if already is not None and already.agency_id == agency_id and not read_only:
        if already.database_name != name:
            raise names.InvalidDatabaseName("the selected agency has a different database name")
        yield already
        return
    previous = connections[DEFAULT_DB_ALIAS]
    if previous.in_atomic_block:
        raise RuntimeError("cannot switch agency inside a transaction")
    selection = Selection(agency_id, name)
    connection = _agency_connection(name, read_only=read_only)
    if read_only:
        try:
            connection.ensure_connection()  # fails here, before the block, if not read-only
        except BaseException:
            connection.close()
            raise
    connections[DEFAULT_DB_ALIAS] = connection
    token = _selected.set(selection)
    try:
        if view_as is None and not guard_statements:
            yield selection
        else:
            with connection.execute_wrapper(_view_as_read_only_execute):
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
