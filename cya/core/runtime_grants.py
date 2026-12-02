"""The runtime account's table grants on one agency database (SPEC 17.7 item 1).

Shared by audit_runtime_grants (an existing account) and provision_agency (a new agency's own
account, SPEC 9.0.0 TEN-10). Every grant is table-level and names the database literally:
MariaDB treats "_" and "%" as wildcards only in database-level grants (see
cya.routing.provisioning.grant_database for those).
"""

from cya.core.audit_schema import inspect_audit_guards
from tools.audit_grants import feature_table_grants, quote_sql_string, runtime_grants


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
