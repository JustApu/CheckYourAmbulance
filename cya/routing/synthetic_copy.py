"""Copy the synthetic database into a marked synthetic test agency (SPEC 10.0.0 TEN-12; #371).

The database the single-organization releases used holds only synthetic test data. It is kept
as a synthetic test agency: dumped and loaded into a new database named by TEN-4, served by a new
runtime account of its own, and registered in the routing database with a name that marks it as
synthetic. Run by an operator through manage.py copy_synthetic_database, in the schema-owner
role, with the application's writes stopped. The steps, in order:

1. Check the request and the source (check_ready; also the dry run). The source is neither the
   routing database nor an agency database, so no agency's data can be copied in. It holds
   exactly one organization, whose id becomes the agency id (TEN-3) and must be the one the
   owner designated on #371 (passed as source_organization). Nothing for that agency
   exists yet: no routing entry, database or credentials file. The launch gate and the host's
   capacity must allow a new synthetic agency.
2. Record every source table's row count and checksum.
3. Create the new database (utf8mb4_unicode_ci) and load a dump of the source into it, streamed
   from mariadb-dump into the mariadb client. No copy is written to disk.
4. Compare the copy with that record: the same tables, row counts and checksums.
5. Apply any migration of this release the copy lacks (TEN-11), then check that the copy holds
   exactly one organization and that its id is the agency id (TEN-3), which agency sign-in
   relies on.
6. Create the copy's new runtime account and grant it its privileges on the copy only. Check,
   as provision_agency does (TEN-10), that it reaches no other database: from its declared grants
   and the PUBLIC role's, and as its own login, which also runs verify_audit_runtime's check.
7. Run verify_audit_schema on the copy and the projection comparison (AC-26,
   rebuild_obligation_projection --verify).
8. Record the source again. It must be unchanged, so no application write reached it while the
   copy was made.
9. Write the credentials file, then the routing entry, last, so the application never sees a
   partial agency.

The source database and its runtime account are only read, never changed, so the previous
release can still run against them. Each step that creates something registers how to undo it;
any failure undoes them in reverse and stops, and the previous release stays in use. A rerun
after success finds the routing entry and reports that the copy is already done. Errors are
reported by type only, never with their text.
"""

import os
import re
import secrets
import shutil
import subprocess
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.mysql.client import DatabaseClient

from cya.routing import context, names, provisioning
from cya.routing.context import ROUTING_ALIAS, physical_name, use_agency
from cya.routing.models import MODULE_VEHICLE_CHECKS, SYNTHETIC_NAME_PREFIX, Agency
from cya.routing.provisioning import ProvisioningRefused, _ProvisionLock, _Undo
from tools.audit_enforcement import quote_identifier

# The source's name as the previous release configured it: a plain identifier (it is quoted too).
SOURCE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
ORGANIZATION_TABLE = "organization"
DUMP_CLIENTS = ("mariadb-dump", "mysqldump")
LOAD_CLIENTS = ("mariadb", "mysql")
# A consistent snapshot of tables, rows and triggers; no CREATE DATABASE, so it loads into the
# copy. The application defines no routines, views or events.
DUMP_OPTIONS = (
    "--single-transaction",
    "--quick",
    "--triggers",
    "--skip-routines",
    "--skip-events",
    "--hex-blob",
    "--no-create-db",
    "--skip-comments",
)


class CopyRefused(ProvisioningRefused):
    """The copy is not allowed or not possible; nothing was created."""


class AlreadyCopied(RuntimeError):
    """The synthetic agency already exists, registered as this copy: nothing to do."""

    def __init__(self, agency):
        self.agency = agency
        super().__init__("the synthetic database has already been copied")


class CopyFailed(provisioning.ProvisioningFailed):
    """A step failed after something was created. leftovers names what cleanup could not undo."""

    def __init__(self, step, cause, leftovers, undo_errors=(), correlation_id=None):
        super().__init__(step, cause, leftovers, undo_errors, correlation_id)
        self.args = (f"the copy failed at {step} ({type(cause).__name__})",)


class CopyMismatch(RuntimeError):
    """The copy, or the source after the copy, differs from the source as first recorded."""


class ClientFailed(RuntimeError):
    """mariadb-dump or the mariadb client exited with an error."""


@dataclass(frozen=True)
class Request:
    source: str
    source_organization: str
    name: str
    runtime_host: str
    service_user: str | None = None


@dataclass(frozen=True)
class Ready:
    name: str
    plan: provisioning.Plan
    station_zone: str
    tables: int
    rows: int


def _rows(sql, params=None):
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _source_name(source):
    """The source database's name; refused unless it is neither routing nor any agency's."""
    if not isinstance(source, str) or not SOURCE_NAME.fullmatch(source):
        raise CopyRefused("the source database name is not a plain identifier")
    if names.PATTERN.fullmatch(source):
        raise CopyRefused("the source is the routing database or an agency database")
    try:
        context.database_kind(DEFAULT_DB_ALIAS, source)
    except context.UnidentifiedDatabase:
        return source
    # The routing database or an agency's: never copied into the synthetic agency (TEN-12).
    raise CopyRefused("the source is the routing database or an agency database")


def _tables(database):
    rows = _rows(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME",
        [database],
    )
    return [row[0] for row in rows]


def _exists(database):
    rows = _rows(
        "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", [database]
    )
    return rows[0][0] == 1


def source_station_zone(source):
    """The source organization's time zone, copied into the routing entry (TIME-5, #484)."""
    rows = _rows(
        f"SELECT station_zone FROM {quote_identifier(source)}.{quote_identifier(ORGANIZATION_TABLE)} "
        "LIMIT 2"
    )
    if len(rows) != 1:
        raise CopyRefused("the source must hold exactly one organization")
    return rows[0][0]


def source_agency_id(source):
    """The id of the source's one organization, which becomes the agency id (TEN-3)."""
    tables = set(_tables(source))
    if ORGANIZATION_TABLE not in tables or "django_migrations" not in tables:
        raise CopyRefused("the source is not an application database")
    if any(table.startswith("routing_") for table in tables):
        raise CopyRefused("the source holds routing tables")
    rows = _rows(
        f"SELECT id FROM {quote_identifier(source)}.{quote_identifier(ORGANIZATION_TABLE)} LIMIT 2"
    )
    if len(rows) != 1:
        raise CopyRefused("the source must hold exactly one organization")
    try:
        return str(uuid.UUID(str(rows[0][0])))
    except ValueError:
        raise CopyRefused("the source organization's id is not a UUID") from None


def check_source_record(source):
    """Refuse a source whose migration record the copy's migrate would refuse (issue #501).

    Step 5 migrates the copy, and since the migrations reset the copy's migrate can only move a
    record that holds the whole old chain. A source last migrated part way along it would be
    dumped and loaded only for step 5 to fail, so it is refused here, before anything is written.
    """
    from cya.routing.migration_reset import refusal

    applied = set(_rows(f"SELECT app, name FROM {quote_identifier(source)}.`django_migrations`"))
    if refusal("the source", applied):
        raise CopyRefused(
            "the source records only part of the migrations before the reset (issue #501); "
            "copy it with the last release before the reset"
        )


def snapshot(database):
    """{table: (row count, checksum)} for every base table of the database."""
    record = {}
    with connections[ROUTING_ALIAS].cursor() as cursor:
        for table in _tables(database):
            qualified = f"{quote_identifier(database)}.{quote_identifier(table)}"
            cursor.execute(f"SELECT COUNT(*) FROM {qualified}")
            (count,) = cursor.fetchone()
            cursor.execute(f"CHECKSUM TABLE {qualified} EXTENDED")
            checksum = cursor.fetchone()[1]
            record[table] = (count, checksum)
    return record


def compare(expected, found, what):
    """Raise CopyMismatch saying how many tables differ (never their contents)."""
    if set(expected) != set(found):
        raise CopyMismatch(f"{what}: the table sets differ")
    counts = [table for table in expected if expected[table][0] != found[table][0]]
    if counts:
        raise CopyMismatch(f"{what}: row counts differ in {len(counts)} table(s)")
    checksums = [table for table in expected if expected[table][1] != found[table][1]]
    if checksums:
        raise CopyMismatch(f"{what}: checksums differ in {len(checksums)} table(s)")


def _client(candidates):
    for candidate in candidates:
        path = shutil.which(candidate)
        if path:
            return path
    raise CopyRefused(f"none of {', '.join(candidates)} is installed")


def designated_organization(request):
    """The owner-designated source organization's id, normalized; refused unless a UUID.

    Nothing in the data proves it is synthetic, so the operator names the one organization the
    owner designated on issue #371, and the copy refuses any source whose organization differs.
    """
    try:
        return str(uuid.UUID(str(request.source_organization or "")))
    except ValueError:
        raise CopyRefused("the designated source organization is not a UUID") from None


def check_request(request):
    """Validate everything that needs no database; return the normalized name."""
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise CopyRefused("the copy requires the schema_owner role")
    name = request.name.strip()
    if not name or len(name) > 200:
        raise CopyRefused("the agency name must be 1 to 200 characters")
    if not name.startswith(SYNTHETIC_NAME_PREFIX):
        raise CopyRefused(f"the synthetic agency's name must start with {SYNTHETIC_NAME_PREFIX!r}")
    if not provisioning.RUNTIME_HOST.fullmatch(request.runtime_host or ""):
        raise CopyRefused("the runtime host is not a valid MariaDB host")
    _source_name(request.source)
    designated_organization(request)
    _client(DUMP_CLIENTS)
    _client(LOAD_CLIENTS)
    return name


def plan(request, agency_id):
    """The names the copy will use, as provisioning names them. Writes nothing."""
    uid, gid = provisioning._file_owner(request.service_user)
    database_name = names.database_name(agency_id)
    return provisioning.Plan(
        agency_id=agency_id,
        database_name=database_name,
        physical_name=physical_name(database_name),
        runtime_user=provisioning.runtime_username(agency_id),
        credentials_path=os.path.join(
            provisioning._credentials_directory(), database_name + ".env"
        ),
        owner_uid=uid,
        owner_gid=gid,
    )


def check_ready(request):
    """Everything the copy checks before writing; return a Ready. Writes nothing.

    Raises AlreadyCopied when this copy's routing entry exists, CopyRefused otherwise.
    """
    name = check_request(request)
    if not _exists(request.source):
        raise CopyRefused("the source database does not exist")
    agency_id = source_agency_id(request.source)
    if agency_id != designated_organization(request):
        raise CopyRefused("the source's organization is not the owner-designated one")
    check_source_record(request.source)
    the_plan = plan(request, agency_id)
    existing = Agency.objects.filter(pk=agency_id).first()
    if existing is not None:
        if existing.synthetic and existing.database_name == the_plan.database_name:
            raise AlreadyCopied(existing)
        raise CopyRefused("another routing entry already uses the source organization's id")
    if _exists(the_plan.physical_name):
        raise CopyRefused(
            "the copy's database exists without a routing entry, left by an earlier run; "
            "check it and remove it by hand"
        )
    if os.path.lexists(the_plan.credentials_path):
        raise CopyRefused("a credentials file for the copy's database already exists")
    provisioning.check_limits(synthetic=True)
    record = snapshot(request.source)
    return Ready(
        name=name,
        plan=the_plan,
        station_zone=source_station_zone(request.source),
        tables=len(record),
        rows=sum(count for count, _checksum in record.values()),
    )


def _client_command(executable, database):
    """argv and environment for a MariaDB client as the schema owner.

    Built by Django's own client settings, as its test database cloning is, so the password
    travels in MYSQL_PWD and never on a command line.
    """
    settings_dict = dict(connections.settings[ROUTING_ALIAS])
    settings_dict["NAME"] = database
    args, env = DatabaseClient.settings_to_cmd_args_env(settings_dict, [])
    args[0] = executable
    return args, {**os.environ, **(env or {})}


def dump_and_load(source, the_plan):
    """Stream a dump of the source into the copy. Neither client's output is kept or shown."""
    dump_args, dump_env = _client_command(_client(DUMP_CLIENTS), source)
    dump_args = [*dump_args[:-1], *DUMP_OPTIONS, dump_args[-1]]
    load_args, load_env = _client_command(_client(LOAD_CLIENTS), the_plan.physical_name)
    with subprocess.Popen(
        dump_args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dump_env
    ) as dump:
        load = subprocess.run(
            load_args,
            stdin=dump.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=load_env,
            check=False,
        )
        dump.stdout.close()
        dump_status = dump.wait()
    if dump_status != 0 or load.returncode != 0:
        raise ClientFailed(f"dump exited {dump_status}, load exited {load.returncode}")


class OrganizationMismatch(RuntimeError):
    """The copy does not hold exactly one organization whose id is the agency id (TEN-3)."""


def check_organization(the_plan):
    """TEN-3: the copy's one organization row has the routing agency's id."""
    from cya.accounts.models import Organization

    with use_agency(the_plan.agency_id, the_plan.database_name):
        ids = [str(pk) for pk in Organization.objects.values_list("pk", flat=True)[:2]]
    if ids != [the_plan.agency_id]:
        raise OrganizationMismatch("the copy's organization is not the agency")


def verify_audit_schema(the_plan, stdout=None):
    with use_agency(the_plan.agency_id, the_plan.database_name):
        call_command("verify_audit_schema", stdout=stdout)


def verify_projection(the_plan, stdout=None):
    """AC-26: the copy's projection equals a rebuild from its events (CommandError otherwise)."""
    with use_agency(the_plan.agency_id, the_plan.database_name):
        call_command(
            "rebuild_obligation_projection",
            organization=the_plan.agency_id,
            verify=True,
            stdout=stdout,
        )


def copy(request, *, stdout=None):
    """Make the copy. Return its Plan; raise AlreadyCopied, CopyRefused or CopyFailed."""
    host = request.runtime_host
    password = secrets.token_urlsafe(32)
    with _ProvisionLock():
        ready = check_ready(request)
        the_plan = ready.plan
        undo = _Undo()
        step = "start"
        try:
            step = "source record"
            before = snapshot(request.source)
            step = "create database"
            provisioning.create_database(the_plan, undo)
            step = "dump and load"
            dump_and_load(request.source, the_plan)
            step = "copy comparison"
            compare(before, snapshot(the_plan.physical_name), "the copy")
            step = "migrate"
            provisioning.migrate_database(the_plan, stdout)
            step = "organization check"
            check_organization(the_plan)
            step = "runtime account"
            provisioning.create_runtime_account(the_plan, host, password, undo)
            step = "grants"
            present = provisioning.grant_runtime_privileges(the_plan, host)
            step = "declared grants check"
            provisioning.check_declared_grants(the_plan, host, present)
            step = "effective access check"
            provisioning.check_effective_access(the_plan, password, present)
            step = "audit schema verification"
            verify_audit_schema(the_plan, stdout)
            step = "projection comparison"
            verify_projection(the_plan, stdout)
            step = "source unchanged"
            compare(before, snapshot(request.source), "the source (writes were not stopped)")
            step = "credentials file"
            provisioning.write_credentials(the_plan, password, undo)
            step = "routing entry"
            # A copy of the synthetic test data: its vehicle checks (SPEC 16.0.0 TEN-7).
            provisioning.register_agency(
                the_plan, ready.name, True, ready.station_zone, (MODULE_VEHICLE_CHECKS,)
            )
        except BaseException as error:
            leftovers = undo.run()
            raise CopyFailed(step, error, leftovers, undo.errors, undo.correlation_id) from None
    return the_plan
