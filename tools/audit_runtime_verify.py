"""Fail-closed runtime privilege inspection for MariaDB (11.8, SPEC 17.5).

The check runs as the *runtime* account: SHOW GRANTS FOR CURRENT_USER
reports direct global/schema/table grants and assigned roles. Roles are not
expanded here: reject assigned or active roles rather than trusting
INFORMATION_SCHEMA.TABLE_PRIVILEGES alone.

An agency database and the routing database (SPEC 9.0.0 §17.9) have different rules:
validate_runtime_grants for an agency database, validate_routing_runtime_grants for the routing
database. Both refuse any grant on another database, so one login never serves both.
"""

from __future__ import annotations

import re

from django.db import connection

from tools.audit_enforcement import (
    APPEND_ONLY,
    IDENTITY_RUNTIME_PRIVILEGES,
    INSERT_ONLY_HEADERS,
    MUTABLE,
    VERSIONED,
    quote_identifier,
)

# The runtime login's privileges on the routing database (SPEC 9.0.0 TEN-2, TEN-4; §17.7 item 1).
# Runtime code reads agencies there: the request middleware, its TEN-11 lease
# (SELECT ... LOCK IN SHARE MODE) and the job runner's fence read. Every change to routing_agency
# is an operator command in the schema-owner role. A system administrator starts and cancels an
# agency's offboarding (SPEC 14.0.0 TEN-14; issue #335) by inserting append-only records, whose
# triggers (migration cya_routing 0015, run as their definer) move the agency's state; the runtime
# itself never updates routing_agency. The runtime only reads a drop record (cancelling is refused
# once the drop has begun, and the job runner skips that agency) and an undeliverable record
# (audit delivery skips that outbox row); the drop job, which writes them and confirms the drop,
# runs in the schema-owner role. The routing audit log, its outbox and the
# outbox's delivery records (TEN-9; issue #368) are append-only: runtime code may insert and read
# their rows (a refused sign-in, an agency change and its outbox row, a delivery) but never
# change them. Troubleshooting access grants, their ends (TEN-8; issue #369) and view-as
# requests (TEN-15; issue #415) are append-only too. Contact tickets (TEN-16; issue #425) are
# changed only through the audited ticket services: a ticket's content is emptied in place and its
# entries deleted when it is deleted or its retention period ends, and a retention period is only
# ever updated (its rows are seeded by migration). A system administrator's provisioning request
# (SPEC 15.0.0 TEN-10; issue #478) is inserted, cancelled and retried by runtime code; the
# trigger of migration cya_routing 0020 keeps its other columns fixed, allows only TEN-10's state
# transitions and refuses a delete. The job that runs requests is the schema owner, and so is the
# operator command that approves one (SPEC 15.3.0): the runtime only reads approvals, so it can
# never approve a request itself, and it holds nothing on routing_provisioning_job_change, the
# job's record of each change it makes, so it cannot make the job's transitions either. A routing
# table that runtime code needs later gets its entry here; anything not listed is refused.
ROUTING_RUNTIME_PRIVILEGES = {
    "routing_agency": frozenset({"SELECT"}),
    "routing_agency_offboarding": frozenset({"SELECT", "INSERT"}),
    "routing_agency_offboarding_end": frozenset({"SELECT", "INSERT"}),
    "routing_agency_drop": frozenset({"SELECT"}),
    "routing_audit_event": frozenset({"SELECT", "INSERT"}),
    "routing_audit_outbox": frozenset({"SELECT", "INSERT"}),
    "routing_audit_delivery": frozenset({"SELECT", "INSERT"}),
    "routing_audit_undeliverable": frozenset({"SELECT"}),
    "routing_system_administrator": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "routing_troubleshoot_access": frozenset({"SELECT", "INSERT"}),
    "routing_troubleshoot_end": frozenset({"SELECT", "INSERT"}),
    "routing_troubleshoot_request": frozenset({"SELECT", "INSERT"}),
    "routing_agency_domain": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "routing_server_relay": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "routing_contact_ticket": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "routing_contact_ticket_entry": frozenset({"SELECT", "INSERT", "DELETE"}),
    "routing_contact_retention": frozenset({"SELECT", "UPDATE"}),
    "routing_provisioning_request": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "routing_provisioning_approval": frozenset({"SELECT"}),
    # SPEC 16.0.0 TEN-7 (issue #541): each request reads its agency's modules.
    "routing_agency_module_change": frozenset({"SELECT", "INSERT"}),
    # The purge-record worker writes the routing marker; restore replay reads it.
    "routing_photo_purge": frozenset({"SELECT", "INSERT"}),
    "routing_photo_purge_archive_deletion": frozenset({"SELECT"}),
}

# An agency's own runtime account (SPEC 9.0.0 TEN-10; cya.routing.provisioning.runtime_username).
AGENCY_RUNTIME_ACCOUNT = re.compile(r"cyar[0-9a-f]{32}")


def is_agency_runtime_account(user) -> bool:
    """True for an agency's runtime account name, which must never be the routing login."""
    return isinstance(user, str) and AGENCY_RUNTIME_ACCOUNT.fullmatch(user) is not None


def _privileges(text: str) -> set[str]:
    """The privilege names of one grant, upper case.

    A column privilege, as MariaDB reports it on the table's line (UPDATE (`auto_enroll`)),
    becomes one name per column, "UPDATE(auto_enroll)". Commas inside the parentheses separate
    columns, not privileges.
    """
    names = set()
    for item in re.split(r",(?![^()]*\))", text):
        match = re.fullmatch(r"\s*([A-Za-z][A-Za-z ]*?)\s*(?:\(([^()]*)\))?\s*", item)
        if match is None:
            raise ValueError("unparseable runtime grant")
        name, columns = match.group(1).upper(), match.group(2)
        if columns is None:
            names.add(name)
            continue
        for column in columns.split(","):
            column = column.strip().strip("`").lower()
            if not re.fullmatch(r"[a-z][a-z0-9_]*", column):
                raise ValueError("unparseable runtime grant")
            names.add(f"{name}({column})")
    return names


def _table_grants(grant_lines: list[str], *, database: str):
    """Yield (table, privileges) for each table-level grant on the database.

    Refuses an empty inventory, grant delegation, role grants, any privilege but USAGE granted
    globally or database-wide, and any grant on another database.
    """
    if not grant_lines:
        raise ValueError("runtime grant inventory is empty")
    quote_identifier(database)
    for line in grant_lines:
        upper = line.upper()
        if "WITH GRANT OPTION" in upper:
            raise ValueError("runtime grant delegation is forbidden")
        if not upper.startswith("GRANT ") or " ON " not in upper:
            # MariaDB can emit a role grant without ON; do not accept it.
            raise ValueError("unexpanded runtime role or unexpected grant")
        match = re.fullmatch(
            r"GRANT (.+?) ON (.+?) TO (.+?)(?: WITH .+)?", line, flags=re.IGNORECASE
        )
        if match is None:
            raise ValueError("unparseable runtime grant")
        privileges, scope, _principal = match.groups()
        names = _privileges(privileges)
        if scope.strip() in ("*.*", f"`{database}`.*", f"{database}.*"):
            if names != {"USAGE"}:
                raise ValueError("broad runtime grant")
            continue
        prefix = f"`{database}`."
        if not scope.startswith(prefix):
            raise ValueError("unexpected database in runtime grants")
        yield scope[len(prefix) :].strip("`"), names


def validate_runtime_grants(
    grant_lines: list[str],
    *,
    database: str,
    required_tables=frozenset({"command_receipt", "audit_event"}),
) -> None:
    """Reject broad permissions and role grants; require A-table SELECT/INSERT.

    Only exact table-level grants are accepted for append-only tables.
    The account may hold additional grants for M/V tables; those grants must
    never be global or database-wide. The identity anchors allow at most
    IDENTITY_RUNTIME_PRIVILEGES: on organization, no UPDATE but of its
    auto-enrollment column (issue #365). Any other column privilege is refused.
    """
    allowed = set()
    for table, names in _table_grants(grant_lines, database=database):
        if table in IDENTITY_RUNTIME_PRIVILEGES:
            if not names <= IDENTITY_RUNTIME_PRIVILEGES[table]:
                raise ValueError("forbidden or unclassified runtime table privilege")
            continue
        limits = {"SELECT", "INSERT"}
        if table in MUTABLE - INSERT_ONLY_HEADERS:
            limits.add("UPDATE")
        if table not in APPEND_ONLY | MUTABLE | VERSIONED or not names <= limits:
            raise ValueError("forbidden or unclassified runtime table privilege")
        if table in APPEND_ONLY:
            if not names <= {"SELECT", "INSERT"}:
                raise ValueError("invalid append-only table privileges")
            allowed.update((table, name) for name in names)
    missing = {
        (table, privilege) for table in required_tables for privilege in ("SELECT", "INSERT")
    } - allowed
    if missing:
        raise ValueError("missing required runtime A-table grants: " + repr(sorted(missing)))


def validate_routing_runtime_grants(
    grant_lines: list[str], *, database: str, require_all: bool = True
) -> None:
    """The routing database's rules: at most the privileges in ROUTING_RUNTIME_PRIVILEGES.

    Refuses everything _table_grants refuses and any table or privilege not listed. With
    require_all (the default; False only before the grants are installed) every listed privilege
    must be held, so a login that could not read the agency fails here rather than on its first
    request.
    """
    held = set()
    for table, names in _table_grants(grant_lines, database=database):
        if not names <= ROUTING_RUNTIME_PRIVILEGES.get(table, frozenset()):
            raise ValueError("forbidden or unclassified routing runtime privilege")
        held.update((table, name) for name in names)
    expected = {
        (table, name) for table, names in ROUTING_RUNTIME_PRIVILEGES.items() for name in names
    }
    missing = expected - held
    if require_all and missing:
        raise ValueError("missing required routing runtime grants: " + repr(sorted(missing)))


def check_runtime_connection(
    *,
    database: str,
    cursor=None,
    required_tables=frozenset({"command_receipt", "audit_event"}),
    routing: bool = False,
) -> None:
    """Check the current MariaDB connection; never use schema-owner credentials.

    routing=True applies the routing database's rules (validate_routing_runtime_grants) instead
    of an agency database's; required_tables is then unused.
    """
    if cursor is None:
        with connection.cursor() as owned:
            return check_runtime_connection(
                database=database, cursor=owned, required_tables=required_tables, routing=routing
            )
    else:
        cursor.execute("SELECT CURRENT_ROLE()")
        if cursor.fetchone()[0] not in (None, "NULL"):
            raise ValueError("runtime roles must be disabled")
        if routing:
            cursor.execute("SELECT CURRENT_USER()")
            if is_agency_runtime_account(str(cursor.fetchone()[0]).rpartition("@")[0]):
                raise ValueError("an agency's runtime account cannot be the routing login")
            cursor.execute("SHOW GRANTS FOR CURRENT_USER")
            validate_routing_runtime_grants(
                [row[0] for row in cursor.fetchall()], database=database
            )
            return
        cursor.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'"
        )
        required_tables = set(required_tables) | (
            {row[0] for row in cursor.fetchall()} & APPEND_ONLY
        )
        cursor.execute("SHOW GRANTS FOR CURRENT_USER")
        validate_runtime_grants(
            [row[0] for row in cursor.fetchall()],
            database=database,
            required_tables=required_tables,
        )
