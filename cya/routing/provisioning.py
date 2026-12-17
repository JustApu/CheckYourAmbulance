"""Provision a new agency (SPEC 9.0.0 TEN-10, TEN-4; issue #364).

Run in the schema-owner role, never by the web application: by an operator through manage.py
provision_agency, or by the provisioning job (cya.routing.provisioning_job; SPEC 15.0.0, issue
#478) for a system administrator's request. The steps, in order:

1. Refuse a second production agency while the launch gate (#372) is closed, and any new agency
   once the host holds its supported maximum (cya.routing.capacity; issue #370).
2. Create the agency database (utf8mb4, utf8mb4_unicode_ci; SPEC 17.5), named by TEN-4.
3. Run its migrations and write its one organization row, whose id is the agency id (TEN-3),
   and its first administrator as an unbound account (§3.6; bound at first sign-in by #365).
4. Create the agency's own runtime account and grant it the SPEC 17.7 item 1 privileges on that
   database only. Every grant is table-level and names the database literally; a database-level
   grant would have to escape "_" and "%" (grant_database).
5. Check that the runtime account reaches no other database, two ways: its declared grants (and
   the PUBLIC role's), read as the schema owner; and what it can actually see, as its own login.
6. Write its login to the agency credentials file (cya.routing.context.runtime_credentials).
7. Write the routing entry, with the migrations applied in the new database as its TEN-11 record
   (cya.routing.schema, issue #392). It comes last, so the application never sees a partial
   agency.

Each step that creates something registers how to undo it. If a later step fails, the undo steps
run in reverse, so a failed run leaves no database, account, file or routing entry. For the job,
each removal is recorded first as an intent and then as an outcome (_Undo.recorder). Errors are
reported by type only, never with their text, which can hold names or credentials.
"""

import copy
import io
import logging
import os
import pwd
import re
import secrets
import stat
import time
import uuid
import zoneinfo
from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.validators import validate_email
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections, transaction
from django.db.utils import load_backend
from django.utils import timezone

from cya.core.runtime_grants import grant_statements
from cya.routing import capacity, context, launch_gate, names, schema
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, physical_name, use_agency
from cya.routing.models import (
    MODULE_KEYS,
    SYNTHETIC_NAME_PREFIX,
    Agency,
    AgencyModuleChange,
)
from tools.audit_enforcement import quote_identifier
from tools.audit_runtime_verify import check_runtime_connection, validate_runtime_grants

# One provisioning at a time, so two runs cannot both pass the launch gate or the capacity cap
# (named lock schema.lock_name("provision"), namespaced by the routing database).
PROVISION_LOCK_TIMEOUT = 60

# MariaDB accepts host names, addresses, netmasks and its own % and _ wildcards here.
RUNTIME_HOST = re.compile(r"[A-Za-z0-9.%_:/-]{1,255}")

NO_SUCH_GRANT = 1141

logger = logging.getLogger(__name__)

# An undo action that fails is tried once more after this pause (issue #489).
UNDO_ATTEMPTS = 2
UNDO_RETRY_DELAY = 1.0


class ProvisioningRefused(RuntimeError):
    """The request is not allowed; nothing was created.

    code names the check for the console (SPEC 15.0.0 TEN-10), which shows its own text for it.
    """

    def __init__(self, message, code="refused"):
        super().__init__(message)
        self.code = code


class ProvisioningBusy(ProvisioningRefused):
    """Another provisioning holds the lock; nothing was created, and the request may run later."""


class ProvisioningFailed(RuntimeError):
    """A step failed after something was created. leftovers names what cleanup could not undo."""

    def __init__(self, step, cause, leftovers, undo_errors=(), correlation_id=None):
        self.step, self.cause, self.leftovers = step, cause, leftovers
        # (label, exception class name, database error code or None) for each failed undo.
        self.undo_errors = list(undo_errors)
        self.correlation_id = correlation_id
        super().__init__(f"provisioning failed at {step} ({type(cause).__name__})")


class RuntimeReachesOtherDatabase(RuntimeError):
    """The new runtime account holds or can use a privilege outside its agency database."""


@dataclass(frozen=True)
class Request:
    name: str
    time_zone: str
    runtime_host: str
    admin_email: str
    synthetic: bool = False
    service_user: str | None = None
    # SPEC 16.0.0 TEN-7 (issue #541): the agency's modules, at least one; there is no default.
    modules: tuple = ()
    # The system administrator whose console request this is; None for the operator command.
    requested_by: str | None = None


@dataclass
class Plan:
    agency_id: str
    database_name: str
    physical_name: str
    runtime_user: str
    credentials_path: str
    owner_uid: int
    owner_gid: int


@dataclass
class _Undo:
    steps: list = field(default_factory=list)
    # (label, exception class name, database error code or None) for each action that failed.
    errors: list = field(default_factory=list)
    # Ties the log lines of one failed run together; the operator is shown it with the leftovers.
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    # The provisioning job's cleanup records (SPEC 15.0.0 TEN-10; issue #478), or None for the
    # operator command. See CleanupRecorder.
    recorder: object = None

    def push(self, label, action):
        self.steps.append((label, action))

    def run(self):
        """Undo in reverse; return the labels of what could not be undone.

        Each failed action is logged with its label, the exception's class and, for a database
        error, its numeric code. Never the exception's text: it can hold names, SQL or
        credentials.
        """
        leftovers = []
        for label, action in reversed(self.steps):
            if self.recorder is not None:
                if not self._record_intent(label):
                    leftovers.append(label)
                    continue
                if self.recorder.intent_id is None:
                    continue  # Not present: nothing to remove, and nothing is recorded.
            for attempt in range(1, UNDO_ATTEMPTS + 1):
                try:
                    action()
                except Exception as error:
                    code = _error_code(error)
                    logger.error(
                        "provisioning undo could not remove the %s, attempt %d of %d (%s%s); "
                        "correlation id %s",
                        label,
                        attempt,
                        UNDO_ATTEMPTS,
                        type(error).__name__,
                        f", code {code}" if code is not None else "",
                        self.correlation_id,
                    )
                    if attempt == UNDO_ATTEMPTS:
                        self.errors.append((label, type(error).__name__, code))
                        leftovers.append(label)
                        self._record_outcome(label, removed=False)
                    else:
                        time.sleep(UNDO_RETRY_DELAY)
                else:
                    self._record_outcome(label, removed=True)
                    break
        return leftovers

    def _record_intent(self, label):
        """With a recorder: check the item and, if present, commit its intent first.

        False when the check or the record failed: then nothing is removed, since a removal
        must never go unrecorded, and the item is a leftover.
        """
        self.recorder.intent_id = None
        try:
            self.recorder.record_intent(label)
        except Exception as error:
            logger.error(
                "provisioning cleanup could not record its intent for the %s (%s); "
                "correlation id %s",
                label,
                type(error).__name__,
                self.correlation_id,
            )
            self.errors.append((label, type(error).__name__, _error_code(error)))
            return False
        return True

    def _record_outcome(self, label, *, removed):
        if self.recorder is None:
            return
        try:
            self.recorder.record_outcome(label, removed=removed)
        except Exception as error:
            # The intent stays without an outcome; the job's next start completes it.
            logger.error(
                "provisioning cleanup could not record its outcome for the %s (%s); "
                "correlation id %s",
                label,
                type(error).__name__,
                self.correlation_id,
            )


def _error_code(error):
    """A database error's numeric code (MariaDB puts it first in args), else None."""
    first = error.args[0] if error.args else None
    return first if isinstance(first, int) and not isinstance(first, bool) else None


def runtime_username(agency_id):
    """The agency's own runtime account: cyar + the agency id as 32 lowercase hex characters."""
    return "cyar" + uuid.UUID(str(agency_id)).hex


def grant_database(name):
    """The database name as a database-level GRANT must spell it (TEN-10).

    MariaDB reads "_" and "%" in a database-level grant as wildcards, so each is escaped. TEN-4
    names contain neither; test database names do. Table-level grants take the name literally
    and must not be escaped.
    """
    if not isinstance(name, str) or not name or "\\" in name or "`" in name:
        raise ValueError("unsafe database name for a grant")
    return name.replace("_", "\\_").replace("%", "\\%")


def _credentials_directory():
    directory = getattr(settings, "CYA_AGENCY_CREDENTIALS_DIR", "")
    if not directory:
        raise ProvisioningRefused("CYA_AGENCY_CREDENTIALS_DIR is not configured")
    try:
        status = os.lstat(directory)
    except FileNotFoundError:
        raise ProvisioningRefused("the agency credentials directory is missing") from None
    if not stat.S_ISDIR(status.st_mode):
        raise ProvisioningRefused("the agency credentials directory is not a directory")
    if status.st_uid not in (0, os.geteuid()) or status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ProvisioningRefused("the agency credentials directory is not protected")
    return directory


def _file_owner(service_user):
    """(uid, gid) to own the credentials file: the service user's."""
    if os.geteuid() == 0:
        if not service_user:
            raise ProvisioningRefused("running as root needs --service-user")
        try:
            entry = pwd.getpwnam(service_user)
        except KeyError:
            raise ProvisioningRefused("no such service user") from None
        if entry.pw_uid == 0:
            raise ProvisioningRefused("the service user must not be root")
        return entry.pw_uid, entry.pw_gid
    me = pwd.getpwuid(os.geteuid())
    if service_user and service_user != me.pw_name:
        raise ProvisioningRefused("only root can write a file for another service user")
    return me.pw_uid, me.pw_gid


# Modules available for new subscriptions (SPEC 16.0.0 TEN-7, SPEC 18.0.0 INVM-1).
SUBSCRIBABLE_MODULES = frozenset(MODULE_KEYS)
SETUP_REASON = "Chosen at setup."


def check_modules(modules):
    """The request's modules as a sorted tuple: at least one, each known and available now."""
    if isinstance(modules, str) or not isinstance(modules, (list, tuple, set, frozenset)):
        raise ProvisioningRefused("choose at least one module", "no_modules")
    chosen = tuple(sorted(set(modules)))
    if not chosen:
        raise ProvisioningRefused("choose at least one module", "no_modules")
    if len(chosen) != len(modules) or any(module not in MODULE_KEYS for module in chosen):
        raise ProvisioningRefused("the modules are not known modules", "invalid_modules")
    if any(module not in SUBSCRIBABLE_MODULES for module in chosen):
        raise ProvisioningRefused(
            "a module that is not yet available was chosen", "module_not_available"
        )
    return chosen


def check_fields(*, name, time_zone, admin_email, synthetic, modules):
    """The request's own checks, which the console also makes (SPEC 15.0.0 TEN-10).

    Return the normalized name; refuse otherwise. No database, file or role is involved. The
    modules are checked too (SPEC 16.0.0 TEN-7); check_modules returns them normalized.
    """
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 200:
        raise ProvisioningRefused("the agency name must be 1 to 200 characters", "invalid_name")
    if synthetic != name.startswith(SYNTHETIC_NAME_PREFIX):
        raise ProvisioningRefused(
            f"a synthetic agency's name, and only its name, starts with {SYNTHETIC_NAME_PREFIX!r}",
            "invalid_synthetic_name",
        )
    if not isinstance(time_zone, str) or time_zone not in zoneinfo.available_timezones():
        raise ProvisioningRefused("the time zone is not an IANA time zone", "invalid_time_zone")
    try:
        validate_email(admin_email)
    except ValidationError:
        raise ProvisioningRefused(
            "the administrator's email is not a valid address", "invalid_admin_email"
        ) from None
    check_modules(modules)
    return name


def check_request(request):
    """Validate everything that needs no write; return the normalized name. Refuse otherwise."""
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise ProvisioningRefused("provisioning requires the schema_owner role")
    name = check_fields(
        name=request.name,
        time_zone=request.time_zone,
        admin_email=request.admin_email,
        synthetic=request.synthetic,
        modules=request.modules,
    )
    if not RUNTIME_HOST.fullmatch(request.runtime_host or ""):
        raise ProvisioningRefused("the runtime host is not a valid MariaDB host")
    return name


def check_limits(*, synthetic):
    """Refuse if the launch gate (#372) or the host's capacity (#370) forbids a new agency.

    Run by the dry run, and under the provisioning lock before anything is created. The routing
    write (register_agency) checks both again in its own transaction.
    """
    try:
        launch_gate.check_new_agency(synthetic=synthetic)
    except launch_gate.LaunchGateClosed as error:
        raise ProvisioningRefused(str(error), "launch_gate_closed") from None
    try:
        capacity.check_new_agency()
    except capacity.CapacityReached as error:
        raise ProvisioningRefused(str(error), "capacity_reached") from None


def plan(request, agency_id=None):
    """The names this provisioning will use. Writes nothing."""
    agency_id = str(uuid.UUID(str(agency_id))) if agency_id else str(uuid.uuid4())
    database_name = names.database_name(agency_id)
    uid, gid = _file_owner(request.service_user)
    return Plan(
        agency_id=agency_id,
        database_name=database_name,
        physical_name=physical_name(database_name),
        runtime_user=runtime_username(agency_id),
        credentials_path=os.path.join(_credentials_directory(), database_name + ".env"),
        owner_uid=uid,
        owner_gid=gid,
    )


def _routing_cursor():
    return connections[ROUTING_ALIAS].cursor()


def _execute(sql, params=None):
    with _routing_cursor() as cursor:
        cursor.execute(sql, params)


def create_database(the_plan, undo):
    # No IF NOT EXISTS: a database that already exists is never adopted, and the undo is
    # registered only once this run has created it, so it is never dropped either.
    _execute(
        f"CREATE DATABASE {quote_identifier(the_plan.physical_name)} "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    )
    undo.push("database", lambda: drop_database(the_plan))


def _execute_fresh(sql, params=None):
    """Run one statement on a new routing connection, closed afterwards (issue #489).

    The undo actions use it: whatever state the failed step left the shared routing connection
    in (closed, mid-result or in an error), the cleanup does not depend on it.
    """
    settings_dict = copy.deepcopy(connections.settings[ROUTING_ALIAS])
    settings_dict["NAME"] = connections[ROUTING_ALIAS].settings_dict["NAME"]
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, ROUTING_ALIAS)
    try:
        with wrapper.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        wrapper.close()


def drop_database(the_plan):
    _execute_fresh(f"DROP DATABASE IF EXISTS {quote_identifier(the_plan.physical_name)}")


def _query_fresh(sql, params=None):
    """Like _execute_fresh, returning the rows."""
    settings_dict = copy.deepcopy(connections.settings[ROUTING_ALIAS])
    settings_dict["NAME"] = connections[ROUTING_ALIAS].settings_dict["NAME"]
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, ROUTING_ALIAS)
    try:
        with wrapper.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()
    finally:
        wrapper.close()


def migrate_database(the_plan, stdout=None):
    with use_agency(the_plan.agency_id, the_plan.database_name):
        call_command("migrate", interactive=False, verbosity=0, stdout=stdout)


def write_organization(the_plan, name, time_zone, admin_email):
    """The organization row and the first agency administrator (SPEC §3.6).

    The administrator is an unbound account (accounts migration 0003): it holds the email the
    operator named, and cannot sign in until its first verified Google sign-in binds it (#365).
    It gets the initial Crew grant and then the Administrator grant through the operator
    bootstrap, the same audited path as bootstrap_administrator.
    """
    from cya.accounts.models import Organization, User
    from cya.authorization.roles import grant_initial_crew
    from cya.deficiencies.categories import ensure_default_categories
    from cya.deficiencies.severity import ensure_default_severities
    from cya.inventory.conditions import ensure_default_conditions
    from cya.inventory.disposition_reasons import ensure_default_disposition_reasons
    from cya.inventory.receipt_types import ensure_default_receipt_types

    with use_agency(the_plan.agency_id, the_plan.database_name):
        with transaction.atomic():
            organization = Organization.objects.create(
                id=the_plan.agency_id, name=name, station_zone=time_zone
            )
            now = timezone.now()
            ensure_default_severities(organization.pk, now)
            # Reporting needs a category; without one no Failed check could be recorded (#523).
            ensure_default_categories(organization.pk, now)
            # Receiving needs a receipt type: Purchase, Donation and Other (#668).
            ensure_default_receipt_types(organization.pk)
            # Dispositions need their reasons, including returned to supplier (#594).
            ensure_default_disposition_reasons(organization.pk)
            # Property condition values: Good, Fair, Damaged and Unserviceable (#617).
            ensure_default_conditions(organization.pk)
            administrator = User.objects.create(
                organization=organization, email=admin_email, display_name=""
            )
            grant_initial_crew(user=administrator, command_id=str(uuid.uuid4()))
        call_command(
            "bootstrap_administrator",
            organization=str(organization.pk),
            user=str(administrator.pk),
            stdout=io.StringIO(),
        )


def create_runtime_account(the_plan, host, password, undo):
    # No IF NOT EXISTS: an account that already exists is never adopted, and the undo is
    # registered only once this run has created it, so it is never dropped either.
    _execute("CREATE USER %s@%s IDENTIFIED BY %s", [the_plan.runtime_user, host, password])
    undo.push("runtime account", lambda: drop_runtime_account(the_plan, host))


def drop_runtime_account(the_plan, host):
    _execute_fresh("DROP USER IF EXISTS %s@%s", [the_plan.runtime_user, host])


# What a run creates and its cleanup removes, in the order of removal: the reverse of creation.
CLEANUP_ITEMS = ("credentials file", "runtime account", "database")


def cleanup_plan(agency_id):
    """The names a run for this agency id used, for its cleanup only: no file owner is looked up."""
    database_name = names.database_name(str(uuid.UUID(str(agency_id))))
    return Plan(
        agency_id=str(uuid.UUID(str(agency_id))),
        database_name=database_name,
        physical_name=physical_name(database_name),
        runtime_user=runtime_username(agency_id),
        credentials_path=os.path.join(_credentials_directory(), database_name + ".env"),
        owner_uid=-1,
        owner_gid=-1,
    )


def item_present(the_plan, host, item):
    """Whether one item a run creates exists now. Each check uses a new connection."""
    if item == "credentials file":
        return os.path.lexists(the_plan.credentials_path)
    if item == "database":
        rows = _query_fresh(
            "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s",
            [the_plan.physical_name],
        )
        return rows[0][0] > 0
    if item == "runtime account":
        try:
            _query_fresh("SHOW GRANTS FOR %s@%s", [the_plan.runtime_user, host])
        except DatabaseError as error:
            if _error_code(error) == NO_SUCH_GRANT:
                return False
            raise
        return True
    raise ValueError("unknown provisioning item")


def remove_item(the_plan, host, item):
    """Remove one item a run created; removing one that is already gone succeeds."""
    if item == "credentials file":
        try:
            os.unlink(the_plan.credentials_path)
        except FileNotFoundError:
            pass
    elif item == "database":
        drop_database(the_plan)
    elif item == "runtime account":
        drop_runtime_account(the_plan, host)
    else:
        raise ValueError("unknown provisioning item")


def grant_runtime_privileges(the_plan, host):
    """Install the table grants; return the append-only tables present."""
    with use_agency(the_plan.agency_id, the_plan.database_name):
        with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
            statements, present = grant_statements(
                cursor, database=the_plan.physical_name, user=the_plan.runtime_user, host=host
            )
            for sql in statements:
                cursor.execute(sql)
    return present


def check_declared_grants(the_plan, host, present):
    """As the schema owner: the account's grants and the PUBLIC role's name no other database."""
    with _routing_cursor() as cursor:
        cursor.execute("SHOW GRANTS FOR %s@%s", [the_plan.runtime_user, host])
        lines = [row[0] for row in cursor.fetchall()]
        try:
            validate_runtime_grants(lines, database=the_plan.physical_name, required_tables=present)
        except ValueError as error:
            raise RuntimeReachesOtherDatabase(
                "the runtime account's grants are too broad"
            ) from error
        try:
            cursor.execute("SHOW GRANTS FOR PUBLIC")
            public = [row[0] for row in cursor.fetchall()]
        except DatabaseError as error:
            if error.args and error.args[0] == NO_SUCH_GRANT:
                public = []
            else:
                raise
    if any(not re.fullmatch(r"GRANT USAGE ON \*\.\* TO PUBLIC", line) for line in public):
        raise RuntimeReachesOtherDatabase("the PUBLIC role holds privileges every account inherits")


def _runtime_connection(the_plan, password):
    settings_dict = copy.deepcopy(connections.settings[DEFAULT_DB_ALIAS])
    settings_dict.update(NAME=the_plan.physical_name, USER=the_plan.runtime_user, PASSWORD=password)
    return load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, DEFAULT_DB_ALIAS)


def check_effective_access(the_plan, password, present):
    """As the new runtime login: its grants pass, and it can see no database but its own.

    SHOW DATABASES lists every database the login holds any privilege on, however it holds it:
    directly, through a wildcard pattern, a role, PUBLIC or a global grant.
    """
    wrapper = _runtime_connection(the_plan, password)
    try:
        with wrapper.cursor() as cursor:
            cursor.execute("SELECT CURRENT_USER()")
            (current,) = cursor.fetchone()
            if current.rpartition("@")[0] != the_plan.runtime_user:
                raise RuntimeReachesOtherDatabase("connected as a different account")
            try:
                check_runtime_connection(
                    database=the_plan.physical_name, cursor=cursor, required_tables=present
                )
            except ValueError as error:
                raise RuntimeReachesOtherDatabase(
                    "the runtime login's grants are too broad"
                ) from error
            cursor.execute("SHOW DATABASES")
            visible = {row[0] for row in cursor.fetchall()}
    finally:
        wrapper.close()
    if visible - {"information_schema", the_plan.physical_name}:
        raise RuntimeReachesOtherDatabase("the runtime account can see another database")


def write_credentials(the_plan, password, undo):
    """Create the credentials file exclusively, owned by the service user, mode 0600."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(the_plan.credentials_path, flags, 0o600)
    undo.push("credentials file", lambda: os.unlink(the_plan.credentials_path))
    try:
        os.fchmod(descriptor, 0o600)
        if (the_plan.owner_uid, the_plan.owner_gid) != (os.geteuid(), os.getegid()):
            os.fchown(descriptor, the_plan.owner_uid, the_plan.owner_gid)
        content = f"CYA_DB_USER={the_plan.runtime_user}\nCYA_DB_PASSWORD={password}\n"
        os.write(descriptor, content.encode("ascii"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    status = os.lstat(the_plan.credentials_path)
    if (
        not stat.S_ISREG(status.st_mode)
        or status.st_uid != the_plan.owner_uid
        or stat.S_IMODE(status.st_mode) != 0o600
    ):
        raise ProvisioningRefused("the credentials file was not written as required")
    # The application's own reader, run as the service user, must accept it.
    if not _reads_back(the_plan, password):
        raise ProvisioningRefused("the service user cannot read the credentials file back")


def _credentials_match(the_plan, password):
    try:
        found = context.runtime_credentials(the_plan.database_name)
    except context.AgencyCredentialsMissing:
        return False
    return found == (the_plan.runtime_user, password)


def _reads_back(the_plan, password):
    """Whether the service user's application process would accept the credentials file.

    Run in this process when it is the service user. As root, run in a child process that has
    dropped to the service user's uid, gid and groups first, so the check covers what that user
    can actually reach: the directory's traverse permission as well as the file. The child uses
    no database connection and leaves with os._exit, so the parent's connections are untouched.
    """
    if (the_plan.owner_uid, the_plan.owner_gid) == (os.geteuid(), os.getegid()):
        return _credentials_match(the_plan, password)
    user = pwd.getpwuid(the_plan.owner_uid).pw_name
    child = os.fork()
    if child == 0:  # pragma: no cover - runs in the child; its exit status is the result
        status = 1
        try:
            os.initgroups(user, the_plan.owner_gid)
            os.setgid(the_plan.owner_gid)
            os.setuid(the_plan.owner_uid)
            status = 0 if _credentials_match(the_plan, password) else 1
        except BaseException:
            status = 2
        finally:
            os._exit(status)
    _pid, status = os.waitpid(child, 0)
    return os.waitstatus_to_exitcode(status) == 0


def register_agency(the_plan, name, synthetic, station_zone, modules, requested_by=None):
    """The routing entry, with the migrations applied in the new database as its TEN-11 record.

    It also carries the organization's time zone (TIME-5, #484), the one the request named or the
    copied source holds, so the console shows it from here in every state. In the same routing
    transaction, the agency subscribes to its modules (SPEC 16.0.0 TEN-7), each change with its
    routing audit event, copied to the new agency's audit log: by the system administrator who
    requested it, or by the operator who ran the command.
    """
    modules = check_modules(modules)
    with use_agency(the_plan.agency_id, the_plan.database_name):
        applied = schema.database_migrations()
    with transaction.atomic(using=ROUTING_ALIAS):
        launch_gate.check_new_agency(synthetic=synthetic)
        capacity.check_new_agency()
        agency = Agency.objects.create(
            id=the_plan.agency_id,
            name=name,
            state=Agency.ACTIVE,
            database_name=the_plan.database_name,
            synthetic=synthetic,
            applied_migrations=applied,
            station_zone=station_zone,
        )
        actor = (
            RoutingActor.system_admin(requested_by, "agency setup")
            if requested_by
            else RoutingActor.operator("agency setup (provision_agency)")
        )
        for module in modules:
            subscribe_at_setup(agency, module, actor)


def subscribe_at_setup(agency, module, actor):
    """Subscribe a new agency to one module, with its audit event (TEN-7), in the caller's
    routing transaction. The operation id is derived from the agency and the module."""
    operation_id = str(uuid.uuid5(SETUP_NAMESPACE, f"{agency.pk}:{module}"))

    recorded = record_change(
        operation_id=operation_id,
        actor=actor,
        action=AgencyModuleChange.SUBSCRIBE,
        target=("agency", agency.pk),
        prior=None,
        new={"module": module, "subscribed": True, "reason": SETUP_REASON},
        agency=agency.pk,
    )
    AgencyModuleChange(
        agency=agency,
        module=module,
        subscribed=True,
        source=AgencyModuleChange.PROVISIONING,
        reason=SETUP_REASON,
        recorded_at=recorded.event.recorded_at,
        audit_event=recorded.event,
    ).save(using=ROUTING_ALIAS)


# Operation ids of setup subscriptions are name-based (uuid5) in this namespace.
SETUP_NAMESPACE = uuid.UUID("6f1b8f4e-5f0a-4d0c-9a51-2c41b7a0e541")


class _ProvisionLock:
    def __enter__(self):
        self.name = schema.lock_name("provision")
        with _routing_cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, %s)", [self.name, PROVISION_LOCK_TIMEOUT])
            (got,) = cursor.fetchone()
        if got != 1:
            raise ProvisioningBusy("another provisioning is running")
        return self

    def __exit__(self, *exc):
        try:
            with _routing_cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", [self.name])
        except DatabaseError as error:
            # A named lock belongs to its connection: if that connection is gone, so is the lock.
            # Raising here would hide the run's own outcome (issue #489).
            logger.warning(
                "provisioning lock release failed (%s); the server frees it with the connection",
                type(error).__name__,
            )


def provision(request, *, agency_id=None, stdout=None, recorder=None):
    """Provision one agency. Return its Plan; raise ProvisioningRefused or ProvisioningFailed.

    recorder, from the provisioning job, records each cleanup removal as an intent and an outcome
    (SPEC 15.0.0 TEN-10); the operator command passes none.
    """
    name = check_request(request)
    the_plan = plan(request, agency_id)
    host = request.runtime_host
    password = secrets.token_urlsafe(32)
    with _ProvisionLock():
        check_limits(synthetic=request.synthetic)
        if os.path.lexists(the_plan.credentials_path):
            raise ProvisioningRefused("a credentials file for this database already exists")
        undo = _Undo(recorder=recorder)
        step = "start"
        try:
            step = "create database"
            create_database(the_plan, undo)
            step = "migrate"
            migrate_database(the_plan, stdout)
            step = "organization"
            write_organization(the_plan, name, request.time_zone, request.admin_email)
            step = "runtime account"
            create_runtime_account(the_plan, host, password, undo)
            step = "grants"
            present = grant_runtime_privileges(the_plan, host)
            step = "declared grants check"
            check_declared_grants(the_plan, host, present)
            step = "effective access check"
            check_effective_access(the_plan, password, present)
            step = "credentials file"
            write_credentials(the_plan, password, undo)
            step = "routing entry"
            register_agency(
                the_plan,
                name,
                request.synthetic,
                request.time_zone,
                request.modules,
                request.requested_by,
            )
        except BaseException as error:
            leftovers = undo.run()
            raise ProvisioningFailed(
                step, error, leftovers, undo.errors, undo.correlation_id
            ) from None
    return the_plan
