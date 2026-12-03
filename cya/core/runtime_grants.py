"""The runtime account's table grants (SPEC 17.7 item 1).

An agency database: shared by audit_runtime_grants (an existing account) and provision_agency (a
new agency's own account, SPEC 9.0.0 TEN-10). The routing database: the runtime login the
application connects to it with (audit_runtime_grants --routing; issue #371). Every grant is
table-level and names the database literally: MariaDB treats "_" and "%" as wildcards only in
database-level grants (see cya.routing.provisioning.grant_database for those).
"""

from cya.core.audit_schema import inspect_audit_guards
from tools.audit_grants import feature_table_grants, quote_sql_string, runtime_grants
from tools.audit_runtime_verify import ROUTING_RUNTIME_PRIVILEGES, check_runtime_connection


def grant_statements(cursor, *, database, user, host):
    """The GRANT statements for the database the cursor is using, and the A tables present."""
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
    statements += [
        f"GRANT SELECT ON `{database}`.`organization` TO {account}",
        f"GRANT SELECT, INSERT, UPDATE ON `{database}`.`user` TO {account}",
    ]
    if "schedule_rule" in tables:
        statements.append(f"GRANT SELECT, INSERT ON `{database}`.`schedule_rule` TO {account}")
    return statements, present


def routing_grant_statements(*, database, user, host):
    """The GRANT statements of the routing runtime login (ROUTING_RUNTIME_PRIVILEGES)."""
    account = quote_sql_string(user) + "@" + quote_sql_string(host)
    return [
        f"GRANT {', '.join(sorted(privileges))} ON `{database}`.`{table}` TO {account}"
        for table, privileges in sorted(ROUTING_RUNTIME_PRIVILEGES.items())
    ]


def is_routing_database(name):
    """True when name is the routing database (the "routing" alias's, which under the test runner
    is its test database or a parallel worker's clone)."""
    from django.db import connections

    from cya.routing.context import ROUTING_ALIAS

    return bool(name) and name == connections[ROUTING_ALIAS].settings_dict["NAME"]


def check_runtime_privileges(wrapper, cursor):
    """Run the runtime privilege check that fits the database the connection names.

    The routing database gets the routing rules; every other database, the agency rules. Raises
    ValueError when the login's privileges do not fit.
    """
    database = wrapper.settings_dict["NAME"]
    check_runtime_connection(
        database=database, cursor=cursor, routing=is_routing_database(database)
    )
