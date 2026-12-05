"""The runtime account's table grants (SPEC 17.7 item 1).

An agency database: shared by audit_runtime_grants (an existing account) and provision_agency (a
new agency's own account, SPEC 9.0.0 TEN-10). The routing database: the runtime login the
application connects to it with (audit_runtime_grants --routing; issue #371). Every grant is
table-level and names the database literally: MariaDB treats "_" and "%" as wildcards only in
database-level grants (see cya.routing.provisioning.grant_database for those).
"""

from cya.core.audit_schema import inspect_audit_guards
from tools.audit_enforcement import quote_identifier
from tools.audit_grants import (
    feature_table_grants,
    identity_table_grants,
    quote_sql_string,
    runtime_grants,
)
from tools.audit_runtime_verify import (
    ROUTING_RUNTIME_PRIVILEGES,
    check_runtime_connection,
    is_agency_runtime_account,
)


def grant_statements(cursor, *, database, user, host):
    """The GRANT statements for the database the cursor is using, and the A tables present.

    Raises ValueError, before reading anything, when the database name is not a safe identifier.
    """
    db = quote_identifier(database)
    present = inspect_audit_guards(cursor)
    statements = runtime_grants(
        database=database,
        username=user,
        host=host,
        existing_tables=present | {"organization", "user"},
    )
    cursor.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"
    )
    tables = {row[0] for row in cursor.fetchall()}
    statements += feature_table_grants(
        database=database, username=user, host=host, existing_tables=tables
    )
    account = quote_sql_string(user) + "@" + quote_sql_string(host)
    # The organization row is read, and only its auto-enrollment setting changed (issue #365).
    statements += identity_table_grants(database=database, username=user, host=host)
    if "schedule_rule" in tables:
        statements.append(f"GRANT SELECT, INSERT ON {db}.`schedule_rule` TO {account}")
    return statements, present


def routing_grant_statements(*, database, user, host):
    """The GRANT statements of the routing runtime login (ROUTING_RUNTIME_PRIVILEGES).

    An agency's runtime account (cyar + 32 hex, TEN-10) is refused: one login never serves both.
    A database name that is not a safe identifier raises ValueError.
    """
    if is_agency_runtime_account(user):
        raise ValueError("an agency's runtime account cannot be the routing login")
    db = quote_identifier(database)
    account = quote_sql_string(user) + "@" + quote_sql_string(host)
    return [
        f"GRANT {', '.join(sorted(privileges))} ON {db}.{quote_identifier(table)} TO {account}"
        for table, privileges in sorted(ROUTING_RUNTIME_PRIVILEGES.items())
    ]


def check_runtime_privileges(wrapper, cursor):
    """Run the runtime privilege check that fits the database the connection names.

    cya.routing.context.database_kind decides from the connection's alias and database: the
    routing database gets the routing rules, an agency database the agency rules, and anything
    else is refused. Raises ValueError when the database is unidentified or the login's
    privileges do not fit.
    """
    from cya.routing.context import ROUTING, database_kind

    database = wrapper.settings_dict["NAME"]
    kind = database_kind(wrapper.alias, database)
    check_runtime_connection(database=database, cursor=cursor, routing=kind == ROUTING)
