"""The server relay and operations-alert recipients (SPEC 13.0.0 DEP-13, TEN-2, TEN-9; #445).

Host alerts are sent through the server relay to its operator and deputy addresses. An active
system administrator sets them in the system-administration console; they live only in the
routing database, and the root-run export (export_mail_relay) copies them to the host copy that
the host alerts read. An agency's own relay, on its Outgoing mail page, serves only that agency's
notifications and has nothing to do with host alerts.

- **Who.** Only an active system administrator, and never while that administrator has
  troubleshooting access of either form open (TEN-8, TEN-15). The view-as resolver also refuses
  every console route during view-as access, so these pages are never served then either.
- **Audit.** Each save and each test request is one routing audit event (record_change) in the
  same transaction as the change. The snapshots name every field and which fields changed, and
  record only whether a password is set, never the password or its ciphertext.
- **The password** is write-only, as on an agency's page: None keeps the stored one, a string
  replaces it, and IP authentication drops it. It is encrypted before the transaction starts, so
  the request digest never holds the plaintext.
- **base_revision** refuses a save over a change made since the page was shown.
"""

import hmac
from contextlib import contextmanager

from django.db import connections, transaction

from cya.notifications import relay as relay_rules
from cya.routing import troubleshoot
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingAuditEvent, ServerRelay, SystemAdministrator

LOCK_NAME = "cya:server-relay"
LOCK_SECONDS = 10
FIELDS = (
    "host",
    "port",
    "tls_mode",
    "auth_mode",
    "username",
    "sender",
    "operator_addresses",
    "deputy_addresses",
)


class ServerRelayRefused(ValueError):
    """The change is not permitted; args[0] is a safe reason code."""


@contextmanager
def _lock():
    connection = connections[ROUTING_ALIAS]
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [LOCK_NAME, LOCK_SECONDS])
        acquired = cursor.fetchone()[0]
    if acquired != 1:
        raise ServerRelayRefused("server_relay_busy")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [LOCK_NAME])


def _active_actor(actor_id):
    """Lock the acting administrator's row; refuse an inactive one or one troubleshooting.

    Opening troubleshooting access locks the same row first (troubleshoot.open_access), so an
    access cannot open between this check and the change.
    """
    actor_id = str(actor_id)
    actor = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor_id, active=True)
        .first()
    )
    if actor is None:
        raise ServerRelayRefused("system_admin_actor_inactive")
    if troubleshoot.current_access(actor_id) is not None:
        raise ServerRelayRefused("troubleshooting_access_open")
    return actor_id


def _earlier_save(operation_id, actor_id, values, password, row, base_revision):
    """The revision an identical earlier save with this operation id produced, or None.

    A retry after the save committed returns that save's revision instead of being refused as
    stale (Codex 2026-12-06): its snapshot is not recomputed, since the relay has moved on. A
    different request with the same operation id is refused as operation_id_conflict. The
    password is never in the snapshot, so a retry that types one replays only while that save
    is still the current relay and its stored password is the one typed; after a later save it
    is refused as server_relay_changed, so a changed password is never silently dropped. The
    retry must also name the same base revision the save was made over (its prior snapshot's
    revision, 0 when there was none; Codex 2026-12-06).
    """
    earlier = (
        RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
    )
    if earlier is None:
        return None
    recorded = (earlier.new_snapshot or {}).get("values", {})
    prior = (earlier.prior_snapshot or {}).get("values", {}).get("revision", 0)

    def same(value):
        return list(value) if isinstance(value, (list, tuple)) else value

    if (
        earlier.action != "SERVER_RELAY_CHANGED"
        or str(earlier.actor_id) != str(actor_id)
        or prior != base_revision
        or any(same(recorded.get(field)) != same(values[field]) for field in FIELDS)
    ):
        raise ServerRelayRefused("operation_id_conflict")
    if password and values["auth_mode"] == "PASSWORD":
        if row is None or row.revision != recorded["revision"]:
            raise ServerRelayRefused("server_relay_changed")
        try:
            stored = relay_rules.decrypt_password(row.password_ciphertext)
        except Exception:  # an unreadable stored password cannot show the retry is the same
            raise ServerRelayRefused("operation_id_conflict") from None
        if not hmac.compare_digest(stored.encode(), password.encode()):
            raise ServerRelayRefused("operation_id_conflict")
    return recorded["revision"]


def current():
    """The server relay, or None while none is set."""
    return ServerRelay.objects.using(ROUTING_ALIAS).filter(pk=1).first()


def console_read(actor_id):
    """The server relay for the console page, read under the acting administrator's row lock.

    Refuses (ServerRelayRefused) an inactive administrator or one with troubleshooting access
    open. The check and the read share one transaction holding the row lock that
    troubleshoot.open_access takes first, so an access cannot open between them (TEN-8, TEN-15).
    """
    with transaction.atomic(using=ROUTING_ALIAS):
        _active_actor(actor_id)
        return current()


def set_server_relay(
    *,
    host,
    port,
    tls_mode,
    auth_mode,
    username,
    password,
    sender,
    operator_addresses,
    deputy_addresses,
    base_revision,
    actor_id,
    operation_id,
):
    """Save the server relay and alert recipients; return the new revision.

    Raises relay_rules.RelayError for an invalid setting (its message is safe to show) and
    ServerRelayRefused for a refusal (a safe code).
    """
    values = relay_rules.validate(
        host=host,
        port=port,
        tls_mode=tls_mode,
        auth_mode=auth_mode,
        username=username,
        sender=sender,
        operator=operator_addresses,
        deputy=deputy_addresses,
    )
    if password is not None and not isinstance(password, str):
        raise relay_rules.RelayError("the password is not valid")
    if password is not None and len(password) > 1024:
        raise relay_rules.RelayError("the password is too long")
    ciphertext = None
    if values["auth_mode"] == "PASSWORD" and password:
        ciphertext = relay_rules.encrypt_password(password)
    with _lock(), transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        row = ServerRelay.objects.using(ROUTING_ALIAS).select_for_update().filter(pk=1).first()
        earlier = _earlier_save(operation_id, actor_id, values, password, row, base_revision)
        if earlier is not None:
            return earlier
        if (row.revision if row else 0) != base_revision:
            raise ServerRelayRefused("server_relay_changed")
        if values["auth_mode"] == "IP":
            stored = ""
        elif ciphertext is not None:
            stored = ciphertext
        else:
            stored = row.password_ciphertext if row else ""
        if values["auth_mode"] == "PASSWORD" and not stored:
            raise relay_rules.RelayError("enter the relay password")
        revision = (row.revision + 1) if row else 1
        after = ServerRelay(id=1, **values, password_ciphertext=stored, revision=revision)
        changed = [f for f in FIELDS if row is None or getattr(row, f) != values[f]]
        if row is None or stored != row.password_ciphertext:
            changed.append("password")
        new = relay_rules.snapshot(after)
        new["values"]["changed_fields"] = changed

        def apply():
            ServerRelay.objects.using(ROUTING_ALIAS).update_or_create(
                pk=1, defaults={**values, "password_ciphertext": stored, "revision": revision}
            )

        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action="SERVER_RELAY_CHANGED",
                target=None,
                prior=relay_rules.snapshot(row),
                new=new,
                apply=apply,
            )
        except OperationConflict:
            raise ServerRelayRefused("operation_id_conflict") from None
    return revision


def request_test(*, actor_id, operation_id):
    """Record an audited request for a test email; return the relay revision to send through.

    The caller sends after this commits (send_test), so no transaction is held open during SMTP,
    and sends only through this revision: a save that lands in between is never tested under it.
    A retry with the same operation id returns None: that request was recorded once and its
    message already sent, so nothing is sent again (Codex 2026-12-06).
    """
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        row = current()
        if row is None:
            raise ServerRelayRefused("server_relay_not_set")
        try:
            recorded = record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action="SERVER_RELAY_TEST_REQUESTED",
                target=None,
                prior=None,
                new={"schema_version": 1, "values": {"revision": row.revision}},
            )
        except OperationConflict:
            raise ServerRelayRefused("operation_id_conflict") from None
        return None if recorded.replayed else row.revision


def send_test(revision):
    """Send the test message through the given revision to every alert recipient; return a
    relay_rules.SEND_CODES code, or "CHANGED" when that revision is no longer the saved one."""
    row = ServerRelay.objects.using(ROUTING_ALIAS).filter(pk=1, revision=revision).first()
    if row is None:
        return "CHANGED"
    return relay_rules.send_test(
        row, relay_rules.alert_recipients(row), relay_rules.SERVER_TEST_BODY
    )
