"""Schema-owner/DBA grant installation, after migrations and account creation.

For an agency database, run it inside that agency: for_agencies --agency <id> --
audit_runtime_grants --user ... --host .... With --routing it grants the routing database's
runtime login its own narrow set instead (ROUTING_RUNTIME_PRIVILEGES, issue #371). With neither,
"default" is the routing database, and the command refuses rather than treat it as an agency's.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, connections

from cya.core.audit_schema import inspect_audit_guards
from cya.core.runtime_grants import grant_statements, routing_grant_statements
from cya.routing.context import (
    AGENCY,
    ROUTING,
    ROUTING_ALIAS,
    UnidentifiedDatabase,
    database_kind,
)
from tools.audit_runtime_verify import validate_routing_runtime_grants, validate_runtime_grants


class Command(BaseCommand):
    help = "Grant an existing runtime account narrow access to the guarded physical schema."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True)
        parser.add_argument("--host", required=True)
        parser.add_argument(
            "--routing",
            action="store_true",
            help="Grant the routing database's runtime login (not an agency's account)",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Validate and print SQL; do not grant"
        )

    def handle(self, *args, user, host, routing, dry_run, **options):
        if settings.CYA_DATABASE_ROLE != "schema_owner":
            raise CommandError("Grant installation requires explicit schema_owner mode")
        if routing:
            return self.routing(user=user, host=host, dry_run=dry_run)
        database = connection.settings_dict["NAME"]
        try:
            kind = database_kind(connection.alias, database)
        except UnidentifiedDatabase as exc:
            raise CommandError("The connection names no known database") from exc
        if kind != AGENCY:
            raise CommandError(
                "No agency is selected: run this through for_agencies for an agency, "
                "or pass --routing for the routing database's runtime login"
            )
        try:
            with connection.cursor() as cursor:
                inspect_audit_guards(cursor)
                # Refuse a missing account, roles or pre-existing broad powers.
                # Never rely on GRANT's possible implicit account creation.
                cursor.execute("SHOW GRANTS FOR %s@%s", [user, host])
                existing = [row[0] for row in cursor.fetchall()]
                validate_runtime_grants(existing, database=database, required_tables=set())
                statements, present = grant_statements(
                    cursor, database=database, user=user, host=host
                )
                if dry_run:
                    self.stdout.write("\n".join(sql + ";" for sql in statements))
                    return
                # MariaDB GRANT auto-commits. Partial failure is safe to inspect
                # and rerun; this command never revokes privileges or touches data.
                for sql in statements:
                    cursor.execute(sql)
                cursor.execute("SHOW GRANTS FOR %s@%s", [user, host])
                validate_runtime_grants(
                    [row[0] for row in cursor.fetchall()],
                    database=database,
                    required_tables=present,
                )
        except Exception as exc:
            raise CommandError(
                "Grant configuration failed; inspect account/schema and rerun"
            ) from exc
        self.stdout.write("Narrow grants installed. Verify a new connection in runtime mode.")

    def routing(self, *, user, host, dry_run):
        """The routing login: exactly ROUTING_RUNTIME_PRIVILEGES on the routing database.

        The account must exist and hold nothing beyond that set, on the routing database or any
        other (an agency's runtime account is refused). Rerunning is harmless: GRANT of a held
        privilege changes nothing, and this never revokes privileges or touches data.
        """
        wrapper = connections[ROUTING_ALIAS]
        database = wrapper.settings_dict["NAME"]
        try:
            if database_kind(ROUTING_ALIAS, database) != ROUTING:
                raise UnidentifiedDatabase("not the routing database")
            with wrapper.cursor() as cursor:
                cursor.execute("SHOW GRANTS FOR %s@%s", [user, host])
                existing = [row[0] for row in cursor.fetchall()]
                validate_routing_runtime_grants(existing, database=database, require_all=False)
                statements = routing_grant_statements(database=database, user=user, host=host)
                if dry_run:
                    self.stdout.write("\n".join(sql + ";" for sql in statements))
                    return
                for sql in statements:
                    cursor.execute(sql)
                cursor.execute("SHOW GRANTS FOR %s@%s", [user, host])
                validate_routing_runtime_grants(
                    [row[0] for row in cursor.fetchall()], database=database
                )
        except Exception as exc:
            raise CommandError(
                "Routing grant configuration failed; inspect the account and rerun"
            ) from exc
        self.stdout.write(
            "Routing runtime grants installed. Verify a new connection in runtime mode."
        )
