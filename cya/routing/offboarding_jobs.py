"""The offboarding job: warnings, the drop and the backup-deletion check (SPEC 14.0.0 TEN-14;
issue #335, part C). Run by manage.py run_offboarding, hourly, as root in the schema-owner role
(cya-offboarding.service): it drops databases, and the removal marker is uploaded with the
backup upload key, which only root can read.

One run at a time (a MariaDB named lock). Each run, in order:

1. **Warnings.** For each offboarding agency whose drop has not begun, each warning (30, 14, 7
   and 1 days before the drop is due) whose time has come and that has not been sent is sent
   through the server relay (DEP-13), one message per recipient, to the agency's active
   Administrators and the active system administrators. A recipient already reached for that
   warning is not sent it again. Once every recipient of a run was reached, or refused the
   message permanently, the warning is recorded as sent. A missed warning is sent at the next
   run. Each attempt is a routing audit event; a failure makes the run fail, so the unit alerts.
2. **The drop**, for each offboarding agency whose drop is due, or has begun and is not done:
   - refused unless the agency is offboarding, the drop is due, the database name is the routing
     entry's and the 1-day warning was recorded as sent at least 24 hours ago (otherwise the run
     alerts while it waits);
   - the drop-begun record is committed first: its instant is the drop instant (the deletion
     clock) and names the marker, and from then on offboarding cannot be cancelled. It commits
     only while the run holds the agency's backup barrier (backup_barrier), so no full backup of
     the agency is still dumping or uploading, and none starts later (cya-backup-full re-checks
     under the barrier); if a backup holds it, the run alerts and retries next hour;
   - the database is dropped and confirmed absent, under the agency's lock;
   - only then the empty marker removed/<database>--<instant> is uploaded (cya-backup-upload);
   - then the drop is recorded done in one routing transaction: the DROPPED end, the agency
     CLOSED, and every outbox copy not yet delivered recorded as undeliverable.
   A failure at any step stops that agency and fails the run; the next run resumes from the
   drop-begun record with its instant. A drop not done 30 days after it was due fails every run.
3. **The backup check**, 31 days after each drop instant: a complete backup-deletion receipt
   (issue #336) for the drop's marker is recorded as the check; without one the run fails, every
   run, until one is recorded (record_backup_deletion).
"""

import fcntl
import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone

from cya.notifications import relay as relay_rules
from cya.routing import names
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, physical_name, use_agency
from cya.routing.models import (
    BACKUP_CHECK_DAYS,
    BACKUP_DELETION_DAYS,
    BACKUP_RECEIPT_SCHEMA,
    DROP_LATE_DAYS,
    DROP_WARNING_WAIT_HOURS,
    OFFBOARDING_WARNING_DAYS,
    Agency,
    AgencyDrop,
    AgencyDropConfirmed,
    AgencyOffboarding,
    AgencyOffboardingEnd,
    AgencyOffboardingNotice,
    AgencyOffboardingWarning,
    BackupDeletionCheck,
    BackupDeletionReceipt,
    RoutingAuditOutbox,
    RoutingAuditUndeliverable,
    ServerRelay,
    SystemAdministrator,
)
from cya.routing.offboarding import open_offboarding
from cya.routing.schema import AgencyBusy, agency_lock, lock_name

JOB_ACTOR_LABEL = "offboarding job (run_offboarding)"
RECEIPT_ACTOR_PREFIX = "record_backup_deletion: "
AGENCY_LOCK_TIMEOUT = 60
UPLOAD_TIMEOUT_SECONDS = 600
# Refusals that a retry cannot change: the warning counts as sent without that recipient.
PERMANENT_CODES = frozenset({"REJECTED"})

WARNING_SENT = "AGENCY_OFFBOARDING_WARNING_SENT"
WARNING_FAILED = "AGENCY_OFFBOARDING_WARNING_FAILED"
DROP_BEGUN = "AGENCY_DROP_BEGUN"
DROP_DONE = "AGENCY_DROP_DONE"
RECEIPT_RECORDED = "BACKUP_DELETION_RECEIPT_RECORDED"
CHECK_RECORDED = "BACKUP_DELETION_CHECKED"

WARNING_SUBJECT = "Check Your Ambulance: {name} will be removed in {days} {unit}"
WARNING_BODY = (
    "The Check Your Ambulance service for {name} has ended.\n\n"
    "Its records will be deleted no earlier than {due} (UTC), and at least 24 hours after this "
    "warning was sent to you. Until then, its Administrators "
    "can sign in read-only and download its reports and exports.\n\n"
    "If this is a mistake, contact CheckYour support before that date. No reply to this message "
    "is needed."
)


class OffboardingJobBusy(RuntimeError):
    """Another run holds the job's lock."""


class ReceiptRefused(ValueError):
    """The receipt cannot be recorded; args[0] is a safe reason code."""


@dataclass
class RunResult:
    warnings_sent: int = 0
    dropped: int = 0
    checked: int = 0
    # Safe, address-free lines; any entry makes the run fail (an operations alert).
    alerts: list = field(default_factory=list)
    waiting: list = field(default_factory=list)


def _now(now):
    return now or timezone.now()


def marker_stamp(instant):
    """The marker's UTC stamp, with microseconds: YYYYMMDDTHHMMSSffffffZ."""
    return instant.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def marker_name(drop):
    """removed/<database>--<stamp>, relative to the store prefix."""
    return f"removed/{names.checked(drop.database_name)}--{marker_stamp(drop.dropped_at)}"


def rfc3339(instant):
    return instant.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def recipient_digest(address):
    """A keyed digest of the address: the routing database never holds an agency user's address."""
    key = hashlib.sha256(("cya-offboarding-notice:" + settings.SECRET_KEY).encode()).digest()
    return hmac.new(key, address.strip().lower().encode(), hashlib.sha256).hexdigest()


@contextmanager
def _job_lock():
    name = lock_name("offboarding")
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, 0)", [name])
        (got,) = cursor.fetchone()
    if got != 1:
        raise OffboardingJobBusy("another offboarding run is in progress")
    try:
        yield
    finally:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def _actor(label=JOB_ACTOR_LABEL):
    return RoutingActor.operator(label[:200])


def _record(
    action, offboarding, new, *, agency=True, outcome="SUCCEEDED", apply=None, reason_code=None
):
    """One routing audit event in the caller's routing transaction."""
    return record_change(
        operation_id=str(uuid.uuid4()),
        actor=_actor(),
        action=action,
        target=("agency_offboarding", str(offboarding.pk)),
        prior=None,
        new=new,
        apply=apply,
        agency=str(offboarding.agency_id) if agency else None,
        outcome=outcome,
        reason_code=reason_code,
    )


# --- 1. Warnings -------------------------------------------------------------------------------


def _due_warnings(offboarding, now):
    """The warnings whose time has come and that are not recorded as sent, largest first."""
    sent = set(
        AgencyOffboardingWarning.objects.using(ROUTING_ALIAS)
        .filter(offboarding=offboarding)
        .values_list("days", flat=True)
    )
    return [
        days
        for days in OFFBOARDING_WARNING_DAYS
        if days not in sent and offboarding.drop_due_at - timedelta(days=days) <= now
    ]


def agency_administrator_addresses(agency):
    """The addresses of the agency's active Administrators, read from its database read-only."""
    from cya.accounts.models import User
    from cya.authorization.persistence import current_role_codes

    with use_agency(str(agency.pk), agency.database_name, read_only=True):
        users = list(User.objects.filter(active=True).exclude(email=""))
        return sorted({user.email for user in users if "ADMINISTRATOR" in current_role_codes(user)})


def system_administrator_addresses():
    return sorted(
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .filter(active=True)
        .values_list("email", flat=True)
    )


def _send(relay, password, address, subject, body):
    try:
        relay_rules.transport().send(relay, password, [address], subject, body)
    except relay_rules.SendFailure as failure:
        return failure.code
    return "SENT"


# The warning batch's instants advance from the run's `now` by the time the batch has taken, so
# a slow relay cannot shorten the 24 hours after the 1-day warning (Codex on #463).
_clock = time.monotonic


def deletion_not_before(offboarding, now):
    """The earliest the drop can happen, as a warning sent at `now` states it: the due instant,
    or 24 hours after a late 1-day warning, whose batch only ends after `now`.

    send_warning passes each recipient's own send instant, so a slow relay cannot make a later
    recipient's email name a time less than 24 hours after it was sent (#465)."""
    return max(offboarding.drop_due_at, now + timedelta(hours=DROP_WARNING_WAIT_HOURS))


def _warning_text(agency, offboarding, days, now):
    unit = "day" if days == 1 else "days"
    not_before = deletion_not_before(offboarding, now)
    if not_before.second or not_before.microsecond:  # shown to the minute, never earlier
        not_before = not_before.replace(second=0, microsecond=0) + timedelta(minutes=1)
    values = {
        "name": agency.name,
        "days": days,
        "unit": unit,
        "due": not_before.astimezone(UTC).strftime("%Y-%m-%d %H:%M"),
    }
    return WARNING_SUBJECT.format(**values), WARNING_BODY.format(**values)


def send_warning(agency, offboarding, days, now, result):
    """Send one warning to the recipients not yet reached; record the attempt, and the warning
    once every recipient was reached or refused it permanently.

    Each attempt is recorded at the instant it finished, and the warning at the instant the whole
    batch finished: `now` advanced by the time the batch took (_clock). The drop waits 24 hours
    from that instant, so from the last recipient's warning."""
    started = _clock()

    def instant():
        return now + timedelta(seconds=max(0.0, _clock() - started))

    failure = None
    outcomes = {}
    try:
        recipients = [
            (AgencyOffboardingNotice.AGENCY_ADMINISTRATOR, address)
            for address in agency_administrator_addresses(agency)
        ] + [
            (AgencyOffboardingNotice.SYSTEM_ADMINISTRATOR, address)
            for address in system_administrator_addresses()
        ]
    except Exception:  # the agency database cannot be read; nothing is sent
        recipients, failure = [], "AGENCY_UNREADABLE"
    relay = ServerRelay.objects.using(ROUTING_ALIAS).filter(pk=1).first()
    if failure is None and relay is None:
        failure = "SERVER_RELAY_NOT_SET"
    if failure is None and not recipients:
        failure = "NO_RECIPIENTS"
    if failure is None:
        try:
            password = relay_rules.decrypt_password(relay.password_ciphertext)
        except Exception:
            failure = "KEY_MISSING"
    if failure is None:
        reached = set(
            AgencyOffboardingNotice.objects.using(ROUTING_ALIAS)
            .filter(offboarding=offboarding, days=days, outcome__in=["SENT", *PERMANENT_CODES])
            .values_list("recipient_digest", flat=True)
        )
        for kind, address in recipients:
            digest = recipient_digest(address)
            if digest in reached or digest in outcomes:
                continue
            # Worded at this recipient's send instant: earlier sends in the batch may have taken
            # long, and the drop waits 24 hours from the batch's end, which is later still.
            subject, body = _warning_text(agency, offboarding, days, instant())
            code = _send(relay, password, address, subject, body)
            outcomes[digest] = code
            AgencyOffboardingNotice(
                offboarding=offboarding,
                days=days,
                recipient_kind=kind,
                recipient_digest=digest,
                outcome=code,
                attempted_at=instant(),
            ).save(using=ROUTING_ALIAS)
        retry = [
            code for code in outcomes.values() if code != "SENT" and code not in PERMANENT_CODES
        ]
        refused = sum(1 for code in outcomes.values() if code in PERMANENT_CODES)
    codes = sorted({code for code in outcomes.values() if code != "SENT"} | ({failure} - {None}))
    snapshot = {
        "days": days,
        "drop_due_at": rfc3339(offboarding.drop_due_at),
        "attempted": len(outcomes),
        "sent": sum(1 for code in outcomes.values() if code == "SENT"),
        "codes": codes,
    }
    with transaction.atomic(using=ROUTING_ALIAS):
        if failure is None and not retry:
            warning = AgencyOffboardingWarning(
                offboarding=offboarding,
                days=days,
                sent_at=instant(),
                recipients=len(recipients),
                refused=refused,
                operation_id=str(uuid.uuid4()),
            )
            _record(
                WARNING_SENT,
                offboarding,
                {**snapshot, "recipients": len(recipients), "refused": refused},
                apply=lambda: warning.save(using=ROUTING_ALIAS),
            )
            result.warnings_sent += 1
            if refused:
                result.alerts.append(
                    f"agency {agency.pk}: the {days}-day warning was refused by {refused} recipient(s)"
                )
        else:
            _record(
                WARNING_FAILED,
                offboarding,
                snapshot,
                outcome="FAILED",
                reason_code=codes[0] if codes else "WARNING_NOT_SENT",
            )
            result.alerts.append(
                f"agency {agency.pk}: the {days}-day warning was not sent ({', '.join(codes)})"
            )


def send_warnings(now, result):
    for offboarding in _open_offboardings():
        if AgencyDrop.objects.using(ROUTING_ALIAS).filter(offboarding=offboarding).exists():
            continue
        agency = Agency.objects.using(ROUTING_ALIAS).get(pk=offboarding.agency_id)
        for days in _due_warnings(offboarding, now):
            send_warning(agency, offboarding, days, now, result)


def _open_offboardings():
    """The open offboardings of offboarding agencies, oldest due first."""
    return list(
        AgencyOffboarding.objects.using(ROUTING_ALIAS)
        .filter(end__isnull=True, agency__state=Agency.OFFBOARDING)
        .order_by("drop_due_at", "id")
    )


# --- 2. The drop -------------------------------------------------------------------------------


class DropRefused(RuntimeError):
    """The drop must not run (yet); args[0] is a safe reason."""


def _require_owner():
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise DropRefused("the drop requires the schema_owner role")


def _ready_to_begin(agency, offboarding, now):
    """Refuse unless the drop may begin now; returns nothing."""
    if agency.state != Agency.OFFBOARDING or offboarding.agency_id != agency.pk:
        raise DropRefused("the agency is not offboarding")
    if offboarding.drop_due_at > now:
        raise DropRefused("the drop is not due")
    names.matching(str(agency.pk), agency.database_name)
    warning = (
        AgencyOffboardingWarning.objects.using(ROUTING_ALIAS)
        .filter(offboarding=offboarding, days=1)
        .first()
    )
    if warning is None:
        raise DropRefused("waiting: the 1-day warning has not been sent")
    if warning.sent_at > now - timedelta(hours=DROP_WARNING_WAIT_HOURS):
        raise DropRefused("waiting: 24 hours have not passed since the 1-day warning")


class BackupRunning(Exception):
    """A full backup of the agency holds its backup barrier; the drop waits for it."""


@contextmanager
def backup_barrier(database_name):
    """Hold the agency's backup barrier, CYA_BACKUP_STATE/agency/<database>.lock, or raise
    BackupRunning at once.

    cya-backup-full holds the same file lock (flock) from before an agency backup's fresh log to
    its last upload, and re-reads the drop-begun records once it has it (Codex on #463). So a
    drop-begun record committed under this lock is never followed by an upload of that agency's
    backup: one already running has finished, and one that starts later backs nothing up.
    Both run as root on the database host. Never waits: a backup may hold it for hours.
    """
    directory = os.path.join(settings.CYA_BACKUP_STATE, "agency")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, names.checked(database_name) + ".lock")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupRunning(database_name) from None
        yield
    finally:
        os.close(descriptor)


def begin_drop(agency_id, offboarding_id, now):
    """Commit the drop-begun record (or find it); returns the AgencyDrop.

    Held under the agency's lock (agency_lock), which jobs, migrations and audit delivery hold
    while they work in the agency: the record commits only once none of them is still running,
    and each checks for it (schema.drop_begun) once it has the lock. Raises AgencyBusy if the
    lock stays taken. Requests drain through the routing row's lock (request_lease). Also held
    under the agency's backup barrier (backup_barrier), which raises BackupRunning while a full
    backup of the agency runs.
    """
    with agency_lock(str(agency_id), AGENCY_LOCK_TIMEOUT):
        database_name = (
            Agency.objects.using(ROUTING_ALIAS)
            .values_list("database_name", flat=True)
            .get(pk=agency_id)
        )
        with backup_barrier(database_name):
            return _begin_drop(agency_id, offboarding_id, now)


def _begin_drop(agency_id, offboarding_id, now):
    with transaction.atomic(using=ROUTING_ALIAS):
        agency = Agency.objects.using(ROUTING_ALIAS).select_for_update().get(pk=agency_id)
        offboarding = AgencyOffboarding.objects.using(ROUTING_ALIAS).get(pk=offboarding_id)
        earlier = AgencyDrop.objects.using(ROUTING_ALIAS).filter(offboarding=offboarding).first()
        if earlier is not None:
            return earlier
        if open_offboarding(agency_id) is None or open_offboarding(agency_id).pk != offboarding.pk:
            raise DropRefused("the offboarding is not open")
        _ready_to_begin(agency, offboarding, now)
        drop = AgencyDrop(
            offboarding=offboarding,
            database_name=agency.database_name,
            dropped_at=now,
            operation_id=str(uuid.uuid4()),
        )
        _record(
            DROP_BEGUN,
            offboarding,
            {
                "agency_id": str(agency.pk),
                "database_name": agency.database_name,
                "drop_instant": rfc3339(now),
                "marker": marker_name(drop),
            },
            apply=lambda: drop.save(using=ROUTING_ALIAS),
        )
    return drop


def _database_exists(physical):
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", [physical]
        )
        return cursor.fetchone()[0] != 0


def drop_database(drop):
    """Drop the agency's database and confirm it is absent."""
    from tools.audit_enforcement import quote_identifier

    physical = physical_name(drop.database_name)
    if physical != drop.database_name and physical == connections["default"].settings_dict["NAME"]:
        # Under the test runner the test agency's name stands for the default test database.
        raise DropRefused("refusing to drop the default database")
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(f"DROP DATABASE IF EXISTS {quote_identifier(physical)}")
    if _database_exists(physical):
        raise DropRefused("the database still exists after the drop")


def upload_marker(drop):
    """Upload the empty marker with the backup upload key; True once the store accepted it."""
    uploader = settings.CYA_BACKUP_UPLOAD_COMMAND
    with tempfile.TemporaryDirectory(prefix="cya-marker-") as directory:
        empty = os.path.join(directory, "marker")
        with open(empty, "wb"):
            pass
        try:
            completed = subprocess.run(  # noqa: S603 - fixed program, checked arguments
                [*uploader, empty, marker_name(drop)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=UPLOAD_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
    return completed.returncode == 0


def finish_drop(drop, now):
    """Record the drop done: the DROPPED end, the agency CLOSED, undelivered copies undeliverable.
    Returns the number of copies recorded undeliverable (0 when it was already done)."""
    offboarding = drop.offboarding
    with transaction.atomic(using=ROUTING_ALIAS):
        agency = (
            Agency.objects.using(ROUTING_ALIAS).select_for_update().get(pk=offboarding.agency_id)
        )
        if (
            AgencyOffboardingEnd.objects.using(ROUTING_ALIAS)
            .filter(offboarding=offboarding)
            .exists()
        ):
            return 0
        if agency.state != Agency.OFFBOARDING or agency.database_name != drop.database_name:
            raise DropRefused("the routing entry no longer matches the drop record")
        pending = list(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
            .filter(agency_id=agency.pk, delivery__isnull=True, undeliverable__isnull=True)
            .order_by("created_at", "id")
        )

        def apply():
            # The confirmation first: the end and the state triggers require it, and only the
            # schema owner can write it, after the database was confirmed absent and the marker
            # uploaded.
            AgencyDropConfirmed(drop=drop, confirmed_at=now).save(using=ROUTING_ALIAS)
            AgencyOffboardingEnd(
                offboarding=offboarding,
                outcome=AgencyOffboardingEnd.DROPPED,
                administrator=None,
                reason="",
                ended_at=now,
                operation_id=str(uuid.uuid4()),
            ).save(using=ROUTING_ALIAS)
            Agency.objects.using(ROUTING_ALIAS).filter(pk=agency.pk).update(state=Agency.CLOSED)
            for outbox in pending:
                RoutingAuditUndeliverable(outbox=outbox, recorded_at=now).save(using=ROUTING_ALIAS)

        # The agency's own audit log is gone: this event has no outbox copy.
        _record(
            DROP_DONE,
            offboarding,
            {
                "agency_id": str(agency.pk),
                "state": Agency.CLOSED,
                "database_name": drop.database_name,
                "drop_instant": rfc3339(drop.dropped_at),
                "marker": marker_name(drop),
                "undeliverable": len(pending),
            },
            agency=False,
            apply=apply,
        )
    return len(pending)


def run_drop(agency, offboarding, now, result):
    """Begin, drop, upload and finish one agency's drop, resuming where an earlier run stopped."""
    drop = AgencyDrop.objects.using(ROUTING_ALIAS).filter(offboarding=offboarding).first()
    if drop is None:
        try:
            drop = begin_drop(str(agency.pk), str(offboarding.pk), now)
        except AgencyBusy:
            result.alerts.append(f"agency {agency.pk}: the drop waits for the agency's lock")
            return
        except BackupRunning:
            result.alerts.append(
                f"agency {agency.pk}: the drop waits for the agency's full backup to finish"
            )
            return
        except DropRefused as refusal:
            reason = str(refusal)
            if reason.startswith("waiting:"):
                # Waiting is an alert too: the drop is due and cannot run yet (TEN-14).
                result.waiting.append(f"agency {agency.pk}: {reason[9:]}")
                result.alerts.append(f"agency {agency.pk}: the drop is due and {reason[9:]}")
            else:
                result.alerts.append(f"agency {agency.pk}: drop refused: {reason}")
            return
    elif drop.database_name != agency.database_name:
        result.alerts.append(f"agency {agency.pk}: drop refused: the database name changed")
        return
    try:
        with agency_lock(str(agency.pk), AGENCY_LOCK_TIMEOUT):
            drop_database(drop)
    except AgencyBusy:
        result.alerts.append(f"agency {agency.pk}: the drop waits for the agency's lock")
        return
    except Exception as error:
        result.alerts.append(f"agency {agency.pk}: the drop failed ({type(error).__name__})")
        return
    if not upload_marker(drop):
        result.alerts.append(f"agency {agency.pk}: the removal marker upload failed")
        return
    try:
        finish_drop(drop, now)
    except Exception as error:
        result.alerts.append(
            f"agency {agency.pk}: recording the drop done failed ({type(error).__name__})"
        )
        return
    result.dropped += 1


def run_drops(now, result):
    for offboarding in _open_offboardings():
        begun = AgencyDrop.objects.using(ROUTING_ALIAS).filter(offboarding=offboarding).exists()
        if not begun and offboarding.drop_due_at > now:
            continue
        agency = Agency.objects.using(ROUTING_ALIAS).get(pk=offboarding.agency_id)
        if offboarding.drop_due_at + timedelta(days=DROP_LATE_DAYS) <= now:
            result.alerts.append(
                f"agency {agency.pk}: the drop is more than {DROP_LATE_DAYS} days late"
            )
        run_drop(agency, offboarding, now, result)


# --- 3. The backup check -----------------------------------------------------------------------


def run_backup_checks(now, result):
    drops = (
        AgencyDrop.objects.using(ROUTING_ALIAS)
        .filter(
            offboarding__end__outcome=AgencyOffboardingEnd.DROPPED,
            dropped_at__lte=now - timedelta(days=BACKUP_CHECK_DAYS),
            backup_check__isnull=True,
        )
        .select_related("offboarding")
        .order_by("dropped_at", "id")
    )
    for drop in drops:
        complete = BackupDeletionReceipt.objects.using(ROUTING_ALIAS).filter(
            drop=drop, complete=True
        )
        cutoff = drop.dropped_at + timedelta(days=BACKUP_DELETION_DAYS)
        # A receipt that finished by the cutoff is preferred; one that finished later is still
        # recorded, but the check is marked late and alerts (TEN-14 allows 30 days).
        receipt = (
            complete.filter(finished_at__lte=cutoff).order_by("recorded_at", "id").first()
            or complete.order_by("finished_at", "id").first()
        )
        if receipt is None:
            result.alerts.append(
                f"agency {drop.offboarding.agency_id}: no complete backup-deletion receipt "
                f"{BACKUP_CHECK_DAYS} days after the drop"
            )
            continue
        late = receipt.finished_at > cutoff
        with transaction.atomic(using=ROUTING_ALIAS):
            check = BackupDeletionCheck(drop=drop, receipt=receipt, checked_at=now, late=late)
            _record(
                CHECK_RECORDED,
                drop.offboarding,
                {
                    "marker": marker_name(drop),
                    "receipt_id": str(receipt.receipt_id),
                    "deleted": receipt.deleted,
                    "late": late,
                },
                agency=False,
                apply=lambda check=check: check.save(using=ROUTING_ALIAS),
            )
        result.checked += 1
        if late:
            result.alerts.append(
                f"agency {drop.offboarding.agency_id}: backup deletion finished more than "
                f"{BACKUP_DELETION_DAYS} days after the drop"
            )


def run(now=None):
    """One run of the job; raises OffboardingJobBusy if another holds the lock."""
    _require_owner()
    now = _now(now)
    result = RunResult()
    with _job_lock():
        send_warnings(now, result)
        run_drops(now, result)
        run_backup_checks(now, result)
    return result


# --- Recording a backup-deletion receipt (issue #336) ------------------------------------------

RECEIPT_MAX_BYTES = 256 * 1024
RECEIPT_MAX_ITEMS = 1000
RECEIPT_KEYS = frozenset(
    {
        "schema",
        "receipt_id",
        "bucket_id",
        "store_prefix",
        "database",
        "marker",
        "drop_instant",
        "started_at",
        "finished_at",
        "operator",
        "deleted",
        "uncertain",
        "remaining",
        "complete",
        "overflow",
    }
)
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
ERROR_CODE = re.compile(r"^[a-z0-9_]{1,64}$")
BUCKET_ID = re.compile(r"^[A-Za-z0-9]{1,64}$")
STORE_PREFIX = re.compile(r"^(?:[A-Za-z0-9._-]+/)+$")


def _instant(value):
    if not isinstance(value, str) or not INSTANT.fullmatch(value):
        raise ReceiptRefused("invalid_instant")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        raise ReceiptRefused("invalid_instant") from None


def _canonical_uuid(value):
    try:
        if isinstance(value, str) and str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ReceiptRefused("invalid_receipt_id")


def _backup_name(name, database):
    if (
        not isinstance(name, str)
        or len(name) > 1024
        or not name.startswith(("daily/", "monthly/"))
        or f"full-{database}-" not in name
        or ".." in name
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
    ):
        raise ReceiptRefused("invalid_backup_name")
    return name


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReceiptRefused("invalid_count")
    return value


def parse_receipt(raw):
    """The receipt as a checked dict; raises ReceiptRefused with a safe code."""
    if not isinstance(raw, bytes) or len(raw) > RECEIPT_MAX_BYTES:
        raise ReceiptRefused("receipt_too_large")
    try:
        receipt = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ReceiptRefused("invalid_json") from None
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_KEYS:
        raise ReceiptRefused("invalid_keys")
    if receipt["schema"] != BACKUP_RECEIPT_SCHEMA:
        raise ReceiptRefused("unknown_schema")
    _canonical_uuid(receipt["receipt_id"])
    if not isinstance(receipt["bucket_id"], str) or not BUCKET_ID.fullmatch(receipt["bucket_id"]):
        raise ReceiptRefused("invalid_bucket_id")
    prefix = receipt["store_prefix"]
    if not isinstance(prefix, str) or not STORE_PREFIX.fullmatch(prefix) or ".." in prefix:
        raise ReceiptRefused("invalid_store_prefix")
    database = receipt["database"]
    if not isinstance(database, str):
        raise ReceiptRefused("invalid_database")
    try:
        names.checked(database)
    except ValueError:
        raise ReceiptRefused("invalid_database") from None
    for key in ("drop_instant", "started_at", "finished_at"):
        _instant(receipt[key])
    if _instant(receipt["finished_at"]) < _instant(receipt["started_at"]):
        raise ReceiptRefused("invalid_instant")
    operator = receipt["operator"]
    if (
        not isinstance(operator, str)
        or not 1 <= len(operator) <= 120
        or operator != operator.strip()
        or "/" in operator
        or "\\" in operator
        or any(ord(char) < 32 or ord(char) == 127 for char in operator)
    ):
        raise ReceiptRefused("invalid_operator")
    for key in ("deleted", "uncertain", "remaining"):
        if not isinstance(receipt[key], list) or len(receipt[key]) > RECEIPT_MAX_ITEMS:
            raise ReceiptRefused("invalid_items")
    for item in receipt["deleted"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "file_id", "size", "reconciled"}
            or not isinstance(item["file_id"], str)
            or not 1 <= len(item["file_id"]) <= 256
            or not isinstance(item["reconciled"], bool)
        ):
            raise ReceiptRefused("invalid_deleted_item")
        _backup_name(item["name"], database)
        _count(item["size"])
    for item in receipt["uncertain"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "file_id", "error"}
            or (item["file_id"] is not None and not isinstance(item["file_id"], str))
            or not isinstance(item["error"], str)
            or not ERROR_CODE.fullmatch(item["error"])
        ):
            raise ReceiptRefused("invalid_uncertain_item")
        _backup_name(item["name"], database)
    for name in receipt["remaining"]:
        _backup_name(name, database)
    overflow = receipt["overflow"]
    if not isinstance(overflow, dict) or set(overflow) != {"uncertain", "remaining"}:
        raise ReceiptRefused("invalid_overflow")
    for value in overflow.values():
        _count(value)
    if not isinstance(receipt["complete"], bool):
        raise ReceiptRefused("invalid_complete")
    if receipt["complete"] and (
        receipt["uncertain"] or receipt["remaining"] or any(overflow.values())
    ):
        raise ReceiptRefused("complete_with_open_items")
    return receipt


def record_receipt(raw, *, operator_label, now=None):
    """Record a backup-deletion receipt against its agency's drop. Returns (row, created).

    The receipt must name the database, drop instant and marker of a drop that is done. The same
    receipt again changes nothing; a different receipt with the same id is refused.
    """
    now = _now(now)
    receipt = parse_receipt(raw)
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    with transaction.atomic(using=ROUTING_ALIAS):
        earlier = (
            BackupDeletionReceipt.objects.using(ROUTING_ALIAS)
            .filter(receipt_id=receipt["receipt_id"])
            .first()
        )
        if earlier is not None:
            if earlier.digest != digest:
                raise ReceiptRefused("receipt_id_conflict")
            return earlier, False
        drop = (
            AgencyDrop.objects.using(ROUTING_ALIAS)
            .select_related("offboarding")
            .filter(database_name=receipt["database"])
            .first()
        )
        if drop is None:
            raise ReceiptRefused("no_drop_for_database")
        if (
            not AgencyOffboardingEnd.objects.using(ROUTING_ALIAS)
            .filter(offboarding=drop.offboarding, outcome=AgencyOffboardingEnd.DROPPED)
            .exists()
        ):
            raise ReceiptRefused("drop_not_done")
        if receipt["drop_instant"] != rfc3339(drop.dropped_at):
            raise ReceiptRefused("drop_instant_mismatch")
        if receipt["marker"] != marker_name(drop):
            raise ReceiptRefused("marker_mismatch")
        # Only the configured store's receipts count: a receipt from another bucket or prefix
        # (a rehearsal store, say) says nothing about the backups of this deployment.
        bucket_id = settings.CYA_BACKUP_BUCKET_ID
        store_prefix = settings.CYA_BACKUP_STORE_PREFIX
        if not bucket_id or not store_prefix:
            raise ReceiptRefused("store_not_configured")
        if not hmac.compare_digest(receipt["bucket_id"], bucket_id):
            raise ReceiptRefused("store_mismatch")
        if receipt["store_prefix"] != store_prefix:
            raise ReceiptRefused("store_mismatch")
        row = BackupDeletionReceipt(
            drop=drop,
            receipt_id=receipt["receipt_id"],
            complete=receipt["complete"],
            deleted=len(receipt["deleted"]),
            finished_at=_instant(receipt["finished_at"]),
            document=receipt,
            digest=digest,
            recorded_at=now,
        )
        try:
            record_change(
                operation_id=receipt["receipt_id"],
                actor=RoutingActor.operator((RECEIPT_ACTOR_PREFIX + operator_label)[:200]),
                action=RECEIPT_RECORDED,
                target=("agency_offboarding", str(drop.offboarding_id)),
                prior=None,
                new={
                    "marker": receipt["marker"],
                    "complete": receipt["complete"],
                    "deleted": len(receipt["deleted"]),
                    "uncertain": len(receipt["uncertain"]) + receipt["overflow"]["uncertain"],
                    "remaining": len(receipt["remaining"]) + receipt["overflow"]["remaining"],
                    "finished_at": receipt["finished_at"],
                },
                apply=lambda: row.save(using=ROUTING_ALIAS),
            )
        except OperationConflict:
            raise ReceiptRefused("receipt_id_conflict") from None
    return row, True
