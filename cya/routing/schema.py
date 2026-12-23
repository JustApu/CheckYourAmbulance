"""Whether an agency's database is at the schema the running code expects (SPEC 9.0.0 TEN-11).

Two parts, both seen by every application process:
- **The fence.** Agency.maintenance in the routing database is on while that agency's migration
  or restore is in progress (set_maintenance; for_agencies does it around migrate). While it is
  on, the agency is refused. A failed migration leaves it on.
- **The record.** Lowering the fence (set_maintenance) first reads the migrations applied in the
  agency's database, as the schema owner, and stores them in its routing row
  (Agency.applied_migrations) in the same UPDATE that lowers the fence. for_agencies lowers it only
  after its migrate succeeds, and only if the migration holds the fence (maintenance_reason
  MIGRATE); under an operator's fence it records the migrations and leaves the fence for
  agency_maintenance --off, and under a restore's fence it refuses to migrate at all
  (begin_migration, finish_migration). Provisioning writes the record with the
  routing row (issue #392). A time-zone change raises and lowers its own fence (ZONE; SPEC 15.1.0
  TIME-5, issue #481), which a migration records under and leaves, as an operator's.
- **The check.** With the fence off, an agency is "behind" when this code has a migration that the
  record lacks (a new release before migrate_agencies ran). The code's migrations come from its
  migration files, with no database connection, and the record from the routing row, so the
  runtime never reads django_migrations, which its login is not granted. A recorded migration the
  code lacks (a rollback release) does not make the agency behind. A missing or unreadable record
  counts as behind, so the agency is refused until its next schema-owner migrate. "Current" is
  cached per process, keyed by the agency and its schema_generation, which every fence change
  increments, so no process keeps a pass made before a migration or restore. "Behind" is never
  cached.
"""

import functools
import hashlib
import json
import threading
from contextlib import contextmanager

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models import F

from cya.routing.context import ROUTING_ALIAS, current, use_agency

_current = set()
_lock = threading.Lock()


class SchemaBehind(RuntimeError):
    """The selected agency is fenced, or its database has migrations still to apply."""


class MigrationRecordUnreadable(RuntimeError):
    """This login cannot read the agency database's django_migrations (only the schema owner can)."""


@functools.cache
def code_migrations():
    """(app_label, name) of every migration in this code, from its files; no database is read."""
    from django.db.migrations.loader import MigrationLoader

    return frozenset(MigrationLoader(None, ignore_no_migrations=True).graph.nodes)


def database_migrations():
    """The migrations applied in the selected agency's database, as a sorted [[app, name], ...].

    Read from its django_migrations table, so only the schema owner can: a runtime login does not
    see the table, and is refused here rather than recording nothing.
    """
    from django.db.migrations.loader import MigrationLoader
    from django.db.migrations.recorder import MigrationRecorder

    current()  # an agency must be selected; "default" is otherwise the routing database
    connection = connections[DEFAULT_DB_ALIAS]
    if not MigrationRecorder(connection).has_table():
        raise MigrationRecordUnreadable("the agency's migration record cannot be read")
    # The loader's view, so a squashed migration counts as applied once all it replaces are.
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    return sorted([app, name] for app, name in loader.applied_migrations)


def _parsed(value):
    """The stored record as a frozenset of (app, name); None if absent or malformed."""
    if value is None:
        return None
    try:
        pairs = json.loads(value) if isinstance(value, str | bytes) else value
        if not isinstance(pairs, list):
            return None
        recorded = frozenset((app, name) for app, name in pairs)
    except (TypeError, ValueError):
        return None
    if not all(isinstance(app, str) and isinstance(name, str) for app, name in recorded):
        return None
    return recorded


def recorded_migrations(agency_id, generation):
    """The agency's recorded migrations, read from its routing row at this schema_generation.

    None when the row has no record, the record is malformed, or the generation has moved on (the
    fence changed after the caller read it): each counts as behind. Needs only SELECT on
    routing_agency, the runtime routing login's one privilege.
    """
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT applied_migrations FROM routing_agency"
            " WHERE id = %s AND schema_generation = %s",
            [str(agency_id), generation],
        )
        row = cursor.fetchone()
    return _parsed(row[0]) if row else None


def schema_behind(recorded):
    """True unless every migration in this code is in the recorded set (None: no record)."""
    return recorded is None or not code_migrations() <= recorded


def require_current_schema(agency_id, maintenance=False, generation=0):
    """Raise SchemaBehind if the agency is fenced or behind; cache a pass for this generation."""
    if maintenance:
        raise SchemaBehind("agency is in maintenance")
    key = (agency_id, generation)
    if key in _current:
        return
    if schema_behind(recorded_migrations(agency_id, generation)):
        raise SchemaBehind("agency database has migrations to apply")
    with _lock:
        _current.add(key)


# How long raising or lowering the fence waits for in-flight requests to release their leases.
FENCE_LOCK_WAIT_SECONDS = 900


class RestoreInProgress(RuntimeError):
    """The agency's fence is held for a restore; no migration may run until it is released."""


class ZoneChangeCommitted(RuntimeError):
    """The fence is held for a zone change whose agency transaction has committed: lowering it
    would show the agency with one database changed and not the other, so it stays up until
    apply_zone_changes completes the routing transaction (Codex, PR #496)."""


class NotHeldForRestore(RuntimeError):
    """--restore-done was asked for an agency whose fence is not held for a restore."""


# Who holds a raised fence (Agency.maintenance_reason). A migration lowers only a fence it raised
# itself (MIGRATE, including one left up by a failed earlier migration, so a retry can finish);
# an operator's fence (MANUAL) it records under but leaves up; a restore's (RESTORE) it refuses,
# running nothing, because the restore is still writing the database (Codex, PR #395). A time-zone
# change's fence (ZONE, SPEC 15.1.0 TIME-5; issue #481) names the change's operation id
# (Agency.maintenance_operation); a migration treats it as an operator's, recording and leaving it,
# and only the zone change lowers it (cya.routing.zone_changes).
FENCE_MIGRATE, FENCE_MANUAL, FENCE_RESTORE = "MIGRATE", "MANUAL", "RESTORE"
FENCE_ZONE = "ZONE"


class FenceHeld(RuntimeError):
    """The fence is already held by another holder; nothing was changed."""

    def __init__(self, holder):
        super().__init__(f"the agency's fence is held ({holder or 'no holder'})")
        self.holder = holder


def set_maintenance(agency_id, on, reason=FENCE_MANUAL, audit=None, locked=False):
    """Turn an agency's fence on (held by reason) or off in the routing database.

    Every change bumps the generation. The UPDATE needs the agency row's exclusive lock, so it waits
    until every in-flight request of that agency has released its shared lease (request_lease):
    when it returns, no request that passed the fence check before it is still running. If the wait
    times out, the fence is not changed and the error propagates, so a migration never starts.

    A restore's fence is released only by restore_done (Codex, PR #395): raising the fence for
    another holder keeps it the restore's, and lowering it raises RestoreInProgress and changes
    nothing, since the restore runs outside the application and may still be writing.

    Lowering it first reads the agency database's applied migrations (database_migrations, schema
    owner only) while the fence is still up, and the same UPDATE stores them as the agency's record
    (issue #392) and clears the reason. If they cannot be read, the error propagates and the fence
    stays up.

    A zone change's fence (ZONE, issue #481): an operator's --on leaves it the change's (the fence
    is already up), and only a restore takes it over, and only with locked=True: the caller holds
    the agency's lock (agency_lock), so no zone change is part-way through applying (Codex, PR
    #496). Without it the fence is left as it is and nothing is written. Even under the lock a
    restore refuses (ZoneChangeCommitted, no change) when the change's agency transaction has
    committed: apply_zone_changes must finish it first. --off lowers it, as an override, only while
    the change's agency transaction has not committed; once it has, --off raises
    ZoneChangeCommitted and changes nothing (Codex, PR #496), and apply_zone_changes finishes the
    change. The change stays Pending, and the zone job does not apply it under another holder's
    fence (cya.routing.zone_changes).

    audit, if given, records the change in the routing audit log (see _change_fence_row).
    """
    if reason == FENCE_ZONE:
        raise ValueError("a zone change raises its fence with raise_zone_fence")
    if on:
        if reason == FENCE_RESTORE and locked:
            _refuse_if_zone_committed(agency_id)

        def decide(maintenance, held_by, held_for):
            if maintenance and held_by == FENCE_RESTORE:
                return {"maintenance": True}
            if maintenance and held_by == FENCE_ZONE:
                if reason != FENCE_RESTORE:
                    return {"maintenance": True}
                if not locked:
                    return None  # taken over under the agency's lock, if at all
            return {
                "maintenance": True,
                "maintenance_reason": reason,
                "maintenance_operation": None,
            }

    else:
        _refuse_if_restoring(fence_holder(agency_id))
        _refuse_if_zone_committed(agency_id)
        applied = _read_record(agency_id)

        def decide(maintenance, held_by, held_for):
            _refuse_if_restoring((maintenance, held_by))
            return {
                "maintenance": False,
                "maintenance_reason": "",
                "maintenance_operation": None,
                "applied_migrations": applied,
            }

    _change_fence_row(agency_id, decide, audit)


def zone_fence_operation(agency_id):
    """The operation id of the zone change the agency's fence is held for, or None."""
    from cya.routing.models import Agency

    row = (
        Agency.objects.filter(pk=agency_id)
        .values_list("maintenance", "maintenance_reason", "maintenance_operation")
        .first()
    )
    if row is None:
        raise LookupError("no such agency")
    maintenance, held_by, held_for = row
    return str(held_for) if maintenance and held_by == FENCE_ZONE else None


def raise_zone_fence(agency_id, operation_id, audit=None):
    """Raise the fence for the zone change operation_id (TIME-5 "Raising it"; issue #481).

    Waits for in-flight request leases like every fence change. A fence already held for this
    change is left as it is and returns False; one held by anyone else (a migration, a restore, an
    operator or another change) raises FenceHeld and changes nothing. Returns True when this call
    raised it. audit as for _change_fence_row; it runs only when the fence is raised, under the
    row lock, so it may also refuse (for example a change that has ended) and change nothing.
    """
    operation_id = str(operation_id)
    raised = []

    def decide(maintenance, held_by, held_for):
        if maintenance and held_by == FENCE_ZONE and held_for == operation_id:
            return None
        if maintenance:
            raise FenceHeld(held_by)
        raised.append(True)
        return {
            "maintenance": True,
            "maintenance_reason": FENCE_ZONE,
            "maintenance_operation": operation_id,
        }

    _change_fence_row(agency_id, decide, audit)
    return bool(raised)


def lower_zone_fence(agency_id, operation_id, audit=None, also=None):
    """Lower the fence only if it is held for the zone change operation_id, recording the agency's
    migrations as any lowering does (read just before, schema owner only). Returns True if lowered.

    also, if given, are further routing_agency values for the same UPDATE (the zone change's own
    columns), applied whether or not the fence was lowered; with nothing to change and no fence of
    this change, nothing is written. audit as for _change_fence_row.
    """
    operation_id = str(operation_id)
    applied = _read_record(agency_id)
    lowered = []

    def decide(maintenance, held_by, held_for):
        values = dict(also or {})
        if maintenance and held_by == FENCE_ZONE and held_for == operation_id:
            lowered.append(True)
            values.update(
                maintenance=False,
                maintenance_reason="",
                maintenance_operation=None,
                applied_migrations=applied,
            )
        return values or None

    _change_fence_row(agency_id, decide, audit)
    return bool(lowered)


def fence_holder(agency_id):
    """(maintenance, maintenance_reason), read now from the routing database."""
    from cya.routing.models import Agency

    found = Agency.objects.filter(pk=agency_id).values_list("maintenance", "maintenance_reason")
    row = found.first()
    if row is None:
        raise LookupError("no such agency")
    return bool(row[0]), row[1]


def _refuse_if_restoring(fence):
    maintenance, held_by = fence
    if maintenance and held_by == FENCE_RESTORE:
        raise RestoreInProgress("the agency's fence is held for a restore")


def begin_migration(agency_id):
    """Raise the fence for a migration, unless a restore holds it (RestoreInProgress, no change).

    A fence that is down is raised as the migration's own (MIGRATE); one already up keeps its
    holder. Returns the new schema_generation. The caller drains, then, holding the agency lock,
    runs no operation until fence_of shows the fence still up at that generation: any change in
    between (another migration or --off lowering it, a restore claiming it) bumps the generation,
    so it calls begin_migration again and drains again (Codex, PR #395).
    """

    def decide(maintenance, held_by, held_for):
        _refuse_if_restoring((maintenance, held_by))
        if maintenance:
            return {}
        return {"maintenance": True, "maintenance_reason": FENCE_MIGRATE}

    return _change_fence_row(agency_id, decide)


def finish_migration(agency_id):
    """After a successful migration, under the agency lock: record the applied migrations, and lower
    the fence only if the migration holds it. Returns True if the fence was lowered.

    The record is read while the fence is up. A fence another holder raised (an operator, or a
    restore requested while the migration ran) stays up, with the new record and generation.
    """
    applied = _read_record(agency_id)
    lowered = []

    def decide(maintenance, held_by, held_for):
        if maintenance and held_by == FENCE_MIGRATE:
            lowered.append(True)
            return {"maintenance": False, "maintenance_reason": "", "applied_migrations": applied}
        return {"applied_migrations": applied}

    _change_fence_row(agency_id, decide)
    return bool(lowered)


def restore_done(agency_id, audit=None):
    """Release a restore's hold under the caller's agency lock: the fence stays up, now an
    operator's (MANUAL), so a migration may run and --off lowers it. audit as for set_maintenance."""

    def decide(maintenance, held_by, held_for):
        if not (maintenance and held_by == FENCE_RESTORE):
            raise NotHeldForRestore("the agency's fence is not held for a restore")
        return {"maintenance_reason": FENCE_MANUAL}

    _change_fence_row(agency_id, decide, audit)


def _change_fence_row(agency_id, decide, audit=None):
    """Lock the agency's routing row, pass decide(maintenance, maintenance_reason,
    maintenance_operation) the values read under that lock, and UPDATE the row with what it returns
    plus a new generation, which is returned. decide may raise to change nothing, or return None
    to write nothing (no UPDATE, no event). Waits for in-flight request leases
    (FENCE_LOCK_WAIT_SECONDS).

    With audit, the UPDATE is made by audit(prior, new, apply) instead, in the same transaction and
    under the row lock: prior and new are {"maintenance", "reason"} before and after (with
    "operation" too when either is a zone change's fence, issue #481), and apply makes the change.
    An operator command passes one that records the change with cya.routing.audit.record_change
    (TEN-9; issue #368), so the change and its event commit together.
    """
    from django.db import transaction

    from cya.routing.models import Agency

    with transaction.atomic(using=ROUTING_ALIAS):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [FENCE_LOCK_WAIT_SECONDS])
        try:
            rows = Agency.objects.filter(pk=agency_id)
            current = (
                rows.select_for_update()
                .values_list("maintenance", "maintenance_reason", "maintenance_operation")
                .first()
            )
            if current is None:
                raise LookupError("no such agency")
            held_for = str(current[2]) if current[2] is not None else None
            values = decide(bool(current[0]), current[1], held_for)
            if values is None:
                return rows.values_list("schema_generation", flat=True).get()

            def apply():
                rows.update(schema_generation=F("schema_generation") + 1, **values)

            if audit is None:
                apply()
            else:
                prior = {"maintenance": bool(current[0]), "reason": current[1]}
                new = {
                    "maintenance": values.get("maintenance", prior["maintenance"]),
                    "reason": values.get("maintenance_reason", prior["reason"]),
                }
                if FENCE_ZONE in (prior["reason"], new["reason"]):
                    prior["operation"] = held_for
                    new["operation"] = values.get("maintenance_operation", held_for)
                audit(prior, new, apply)
            return rows.values_list("schema_generation", flat=True).get()
        finally:
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = DEFAULT")


def zone_change_hook(name):
    """The module's zone-change function called *name* (the ZONE_CHANGE hook).

    Raises KeyError when it is not registered. A missing hook must never read as "no receipt": that
    would lower a fence that has to stay up.
    """
    from cya.routing.registries import registered_hooks

    return registered_hooks("ZONE_CHANGE")[name]


def _refuse_if_zone_committed(agency_id):
    """Raise ZoneChangeCommitted if the fence is held for a Pending zone change whose agency
    transaction has committed. Read in the agency's database; if it cannot be read, the error propagates and
    the fence stays up."""
    from cya.routing.models import Agency, AgencyZoneChange

    operation_id = zone_fence_operation(agency_id)
    if operation_id is None:
        return
    pending = AgencyZoneChange.objects.filter(
        agency_id=agency_id, operation_id=operation_id, end__isnull=True
    ).exists()
    if not pending:
        return  # an ended change's fence: the operator inspects it and lowers it
    receipt_exists = zone_change_hook("receipt_exists")

    row = Agency.objects.filter(pk=agency_id).values_list("database_name", flat=True).first()
    with use_agency(agency_id, row):
        committed = receipt_exists(agency_id, operation_id)
    if committed:
        raise ZoneChangeCommitted(
            f"the agency's fence is held for zone change {operation_id}, whose agency "
            "transaction has committed"
        )


def _read_record(agency_id):
    """database_migrations() of the agency named by its routing row."""
    from cya.routing.models import Agency

    row = Agency.objects.filter(pk=agency_id).values_list("database_name", flat=True).first()
    if row is None:
        raise LookupError("no such agency")
    with use_agency(agency_id, row):
        return database_migrations()


@contextmanager
def request_lease(agency_id):
    """Hold a shared lock on the agency's routing row for one request (TEN-11).

    Yields (maintenance, schema_generation) read under the lock, or None when the agency has no
    routing row (only the test runner's agency). Raising the fence waits for every such lease, so
    a migration never overlaps a request that was already running; a request that takes its lease
    after the fence went up reads it and is refused.
    """
    from django.db import transaction

    with transaction.atomic(using=ROUTING_ALIAS):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "SELECT maintenance, schema_generation FROM routing_agency WHERE id = %s"
                " LOCK IN SHARE MODE",
                [str(agency_id)],
            )
            row = cursor.fetchone()
        if row is not None and drop_begun(agency_id):
            # The drop has begun (TEN-14): its database is going or gone, whatever was selected.
            row = None
        yield (bool(row[0]), int(row[1])) if row else None


def drop_begun(agency_id):
    """Whether the agency's database drop has begun (TEN-14; issue #335).

    The offboarding job commits the drop-begun record under a lock on the agency's routing row,
    before it takes the agency's lock and drops the database. So read under either lock (a
    request lease, or agency_lock), a False here holds until the lock is released: a request, job
    or audit delivery that checks it there never reaches a database whose drop has begun.
    """
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM routing_agency_drop d"
            " JOIN routing_agency_offboarding o ON o.id = d.offboarding_id"
            " WHERE o.agency_id = %s LIMIT 1",
            [str(agency_id)],
        )
        return cursor.fetchone() is not None


class AgencyBusy(RuntimeError):
    """Another job or migration holds the agency's lock."""


@contextmanager
def agency_lock(agency_id, timeout):
    """Hold the agency's MariaDB named lock (on the routing connection) for the block.

    Wrapped jobs hold it while they run and a migration waits for it after raising the fence, so a
    migration never starts while a job is still working in that agency. MariaDB frees the lock if
    the connection ends.
    """
    name = lock_name("agency", agency_id)
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, timeout])
        (got,) = cursor.fetchone()
    if got != 1:
        raise AgencyBusy("agency is busy with another job or migration")
    try:
        yield
    finally:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def lock_name(*parts):
    """A MariaDB named-lock name (GET_LOCK) for this deployment's routing database.

    Lock names are server-wide, not per database, so the name carries a hash of the routing
    database's name: two deployments on one server (a restore rehearsal beside production, or
    parallel test databases) never share a lock. At most 64 characters, MariaDB's limit.
    """
    routing = connections[ROUTING_ALIAS].settings_dict["NAME"]
    space = hashlib.sha256(routing.encode()).hexdigest()[:12]
    name = ":".join(["cya", space, *(str(part) for part in parts)])
    if len(name) > 64:
        raise ValueError("lock name too long")
    return name


def drain_seconds():
    """How long a migration waits after raising the fence (TEN-11).

    At least the configured drain (which covers proxied requests) and at least one live-update
    reauthorization interval plus a margin, so every open socket rechecks the fence first. It
    cannot be configured away.
    """
    from django.conf import settings

    return max(settings.CYA_MIGRATION_DRAIN_SECONDS, settings.CYA_LIVE_AUTH_RECHECK_SECONDS + 5)


def fence_of(agency_id):
    """(maintenance, schema_generation), read now from the routing database."""
    from cya.routing.models import Agency

    return Agency.objects.values_list("maintenance", "schema_generation").get(pk=agency_id)


def forget():
    """Clear this process's cache (tests)."""
    with _lock:
        _current.clear()
