"""Audited notification commands: mandatory policy, own preferences, mark read (SPEC 13).

Like cya.operations.commands, each function is the server boundary for a future handler: it takes
identifiers and intent, never client role snapshots, and runs through run_command (do not wrap it
in a transaction). Actor, organization and roles come from the signed-in user.

  set_policy      administrator only (configure_notifications): which
                  event/channel pairs are mandatory. Data, not code; there are no default rows.
  set_recipient_rule  administrator only (same permission): turn one recipient kind on or off
                  for one event type, overriding the documented default (recipients.py).
  set_recipient_target  administrator only (same permission): name, or stop naming, a role,
                  custom role or user as a recipient of one inventory event (IRP-1, #602).
  set_preference  any role holder, for themselves only. An optional preference cannot switch off
                  a mandatory event/channel (409 MANDATORY_EVENT), and enqueue also ignores a
                  stale off-switch once policy makes the pair mandatory. An inventory event's
                  email may be collected into a daily or weekly digest (frequency; #602).
  mark_read       the recipient only, for an in-app item. Another user's item looks absent.
"""

from cya.authorization.backend import canonical_id, load_state
from cya.authorization.guard import PermissionDenied, Principal, require_permission
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.notifications import recipients, rules
from cya.notifications.models import (
    FREQUENCIES,
    TARGET_KINDS,
    TARGET_ROLES,
    NotificationOutbox,
    NotificationPolicy,
    NotificationPref,
    NotificationRead,
    NotificationRecipientRule,
    NotificationRecipientTarget,
)
from cya.notifications.rules import NotificationError

POLICY_ACTION = "configure_notifications"
MAX_TARGETS = 50  # named recipients of one event (IRP-1, issue #602)


def _snapshot(**values):
    return {"schema_version": 1, "values": values}


def _require_visible_event(organization_id, event):
    from cya.routing.modules import notification_events

    if event not in notification_events(organization_id):
        raise NotificationError("notification event does not exist", code="NOT_FOUND", status=404)


def _execute(*, command_type, request, build, permission=None, **context):
    organization_id, actor_id = context["organization_id"], context["actor_id"]
    for value in (organization_id, actor_id):
        canonical_id(value)
    backend = DatabaseRoleBackend()

    def authorize(org):
        with locked_identities(organization_id, [actor_id], lock_organization=False) as (
            current_org,
            users,
        ):
            user = users[actor_id]
            roles = frozenset(
                Role.CREW if r == Role.EMT else r for r in load_state(backend, user).grants
            )
            actor = Actor(user=user, roles=tuple(sorted(r.value for r in roles)))
            active = user.active and current_org.active
            if not roles or not active:
                raise CommandDenied(actor)
            if permission is not None:
                try:
                    require_permission(
                        Principal(organization_id, actor_id, roles, active),
                        organization_id,
                        permission,
                    )
                except PermissionDenied:
                    raise CommandDenied(actor) from None
            return actor

    return run_command(
        organization_id=organization_id,
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorize,
        prepare=build,
    )


def set_policy(*, event_type, channel, mandatory, **context):
    """Administrator marks an event/channel pair mandatory or optional (NOT-1)."""
    if not isinstance(mandatory, bool):
        raise NotificationError(
            "mandatory must be true or false", code="MALFORMED_REQUEST", status=400
        )
    event, chan = rules.event_type(event_type), rules.channel(channel)
    org = context["organization_id"]

    def build(actor):
        _require_visible_event(org, event)
        if chan not in recipients.available_channels(event):
            raise NotificationError(
                "channel is not available for this notification",
                code="INVALID_CHANNEL",
                status=400,
            )
        row = (
            NotificationPolicy.objects.select_for_update()
            .filter(organization_id=org, event_type=event, channel=chan)
            .first()
        )
        prior = (
            None
            if row is None
            else _snapshot(event_type=event, channel=chan, mandatory=row.mandatory)
        )

        def apply(receipt, current):
            NotificationPolicy.objects.update_or_create(
                organization_id=org,
                event_type=event,
                channel=chan,
                defaults={"mandatory": mandatory},
            )

        return Plan(
            response_body={
                "code": "SAVED",
                "event_type": event,
                "channel": chan,
                "mandatory": mandatory,
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot=prior,
            new_snapshot=_snapshot(event_type=event, channel=chan, mandatory=mandatory),
        )

    return _execute(
        command_type="NOTIFICATION_POLICY_SET",
        request={"event": event, "channel": chan, "mandatory": mandatory},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )


def set_recipient_rule(*, event_type, recipient, enabled, **context):
    """Administrator turns one recipient kind on or off for one event (NOT-1, NOT-3; issue 14)."""
    if not isinstance(enabled, bool):
        raise NotificationError(
            "enabled must be true or false", code="MALFORMED_REQUEST", status=400
        )
    event = recipients.known_event(event_type)
    kind = recipients.available_kind(event, recipient)
    org = context["organization_id"]

    def build(actor):
        _require_visible_event(org, event)
        before = sorted(recipients.effective_kinds(org, event))
        row = (
            NotificationRecipientRule.objects.select_for_update()
            .filter(organization_id=org, event_type=event, recipient=kind)
            .first()
        )
        prior = _snapshot(
            event_type=event,
            recipient=kind,
            override=None if row is None else row.enabled,
            recipients=before,
        )
        after = sorted((set(before) | {kind}) if enabled else (set(before) - {kind}))

        def apply(receipt, current):
            NotificationRecipientRule.objects.update_or_create(
                organization_id=org,
                event_type=event,
                recipient=kind,
                defaults={"enabled": enabled},
            )

        return Plan(
            response_body={
                "code": "SAVED",
                "event_type": event,
                "recipient": kind,
                "enabled": enabled,
                "recipients": after,
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot=prior,
            new_snapshot=_snapshot(
                event_type=event, recipient=kind, override=enabled, recipients=after
            ),
        )

    return _execute(
        command_type="NOTIFICATION_RECIPIENT_SET",
        request={"event": event, "recipient": kind, "enabled": enabled},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )


def _frequency(event, chan, frequency):
    """IRP-1 (issue #602): a digest frequency, for the EMAIL pair of a digestible event only."""
    if frequency is None:
        return None
    if (
        not isinstance(frequency, str)
        or frequency not in FREQUENCIES
        or chan != "EMAIL"
        or not recipients.digestible(event)
    ):
        raise NotificationError(
            "frequency is not valid for this notification", code="INVALID_FREQUENCY", status=400
        )
    return frequency


def set_preference(*, event_type, channel, enabled, frequency=None, **context):
    """A user switches an optional event/channel on or off for themselves (NOT-1).

    ``frequency`` (IRP-1, issue #602) is IMMEDIATE, DAILY or WEEKLY, for the EMAIL channel of an
    inventory event only (400 INVALID_FREQUENCY otherwise). Omitted, an existing preference keeps
    its stored frequency and a new one is IMMEDIATE. A mandatory pair may change its frequency
    but cannot be switched off.
    """
    if not isinstance(enabled, bool):
        raise NotificationError(
            "enabled must be true or false", code="MALFORMED_REQUEST", status=400
        )
    event, chan = rules.event_type(event_type), rules.channel(channel)
    chosen = _frequency(event, chan, frequency)
    org, actor_id = context["organization_id"], context["actor_id"]

    def build(actor):
        _require_visible_event(org, event)
        if chan not in recipients.available_channels(event):
            raise NotificationError(
                "channel is not available for this notification",
                code="INVALID_CHANNEL",
                status=400,
            )
        if (
            not enabled
            and NotificationPolicy.objects.filter(
                organization_id=org, event_type=event, channel=chan, mandatory=True
            ).exists()
        ):
            raise NotificationError(
                "this notification is mandatory", code="MANDATORY_EVENT", status=409
            )
        row = (
            NotificationPref.objects.select_for_update()
            .filter(user_id=actor_id, event_type=event, channel=chan)
            .first()
        )
        prior = (
            None
            if row is None
            else _snapshot(
                event_type=event, channel=chan, enabled=row.enabled, frequency=row.frequency
            )
        )
        if chosen is not None:
            after = chosen
        else:
            after = "IMMEDIATE" if row is None else row.frequency

        def apply(receipt, current):
            NotificationPref.objects.update_or_create(
                user_id=actor_id,
                event_type=event,
                channel=chan,
                defaults={"organization_id": org, "enabled": enabled, "frequency": after},
            )

        return Plan(
            response_body={
                "code": "SAVED",
                "event_type": event,
                "channel": chan,
                "enabled": enabled,
                "frequency": after,
            },
            apply=apply,
            target_type="USER",
            target_id=actor_id,
            prior_snapshot=prior,
            new_snapshot=_snapshot(
                event_type=event, channel=chan, enabled=enabled, frequency=after
            ),
        )

    request = {"event": event, "channel": chan, "enabled": enabled}
    if chosen is not None:
        # Without a frequency the request keeps its earlier shape and replay digest.
        request["frequency"] = chosen
    return _execute(
        command_type="NOTIFICATION_PREF_SET",
        request=request,
        build=build,
        **context,
    )


def _target_reference(org, kind, reference, *, adding):
    """The column values naming one target; a new target must name a current role or user."""
    from cya.accounts.models import User
    from cya.authorization.models import CustomRole

    if kind == "ROLE":
        if reference not in TARGET_ROLES:
            raise NotificationError("unknown role", code="MALFORMED_REQUEST", status=400)
        return {"built_in_role": reference}
    try:
        reference = canonical_id(reference)
    except (TypeError, ValueError):
        raise NotificationError(
            "reference is invalid", code="MALFORMED_REQUEST", status=400
        ) from None
    if kind == "CUSTOM_ROLE":
        role = CustomRole.objects.filter(organization_id=org, pk=reference).first()
        if role is None or (adding and not role.active):
            raise NotificationError("custom role does not exist", code="NOT_FOUND", status=404)
        return {"custom_role_id": reference}
    user = User.objects.filter(organization_id=org, pk=reference).first()
    if user is None or (adding and not user.active):
        raise NotificationError("user does not exist", code="NOT_FOUND", status=404)
    return {"user_id": reference}


def set_recipient_target(*, event_type, kind, reference, enabled, **context):
    """Administrator names, or stops naming, a role, custom role or user as a recipient of one
    event (IRP-1, issue #602; permission configure_notifications).

    Only events that accept targets (default_recipients.json) may have them. Removing switches
    the target off; the row stays, since the runtime account deletes nothing. A new target must
    name a built-in role, an active custom role or an active user of the agency; an existing one
    may be removed whatever became of what it names.
    """
    if not isinstance(enabled, bool):
        raise NotificationError(
            "enabled must be true or false", code="MALFORMED_REQUEST", status=400
        )
    if kind not in TARGET_KINDS:
        raise NotificationError("kind is invalid", code="MALFORMED_REQUEST", status=400)
    event = recipients.known_event(event_type)
    if not recipients.accepts_targets(event):
        raise NotificationError(
            "this event does not accept named recipients", code="MALFORMED_REQUEST", status=400
        )
    org = context["organization_id"]

    def build(actor):
        _require_visible_event(org, event)
        values = _target_reference(org, kind, reference, adding=enabled)
        row = (
            NotificationRecipientTarget.objects.select_for_update()
            .filter(organization_id=org, event_type=event, **values)
            .first()
        )
        was = row is not None and row.enabled
        if enabled and not was:
            count = NotificationRecipientTarget.objects.filter(
                organization_id=org, event_type=event, enabled=True
            ).count()
            if count >= MAX_TARGETS:
                raise NotificationError(
                    "too many named recipients", code="MALFORMED_REQUEST", status=400
                )
        named = next(iter(values.values()))

        def apply(receipt, current):
            if was == enabled:
                return
            NotificationRecipientTarget.objects.update_or_create(
                organization_id=org,
                event_type=event,
                **values,
                defaults={"kind": kind, "enabled": enabled},
            )

        return Plan(
            response_body={
                "code": "SAVED" if was != enabled else "NO_CHANGE",
                "event_type": event,
                "kind": kind,
                "reference": named,
                "enabled": enabled,
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot=_snapshot(event_type=event, kind=kind, reference=named, enabled=was),
            new_snapshot=_snapshot(event_type=event, kind=kind, reference=named, enabled=enabled),
        )

    return _execute(
        command_type="NOTIFICATION_RECIPIENT_TARGET_SET",
        request={"event": event, "kind": kind, "reference": reference, "enabled": enabled},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )


def mark_read(*, outbox_id, **context):
    """The recipient marks one in-app item read; repeating it is a harmless no-op."""
    canonical_id(outbox_id)
    org, actor_id = context["organization_id"], context["actor_id"]

    def build(actor):
        item = NotificationOutbox.objects.filter(
            organization_id=org, pk=outbox_id, channel="IN_APP", recipient_user_id=actor_id
        ).first()
        if item is None:
            raise NotificationError("notification does not exist", code="NOT_FOUND", status=404)
        from cya.routing.modules import notification_events

        if item.event_type not in notification_events(org):
            raise NotificationError("notification does not exist", code="NOT_FOUND", status=404)
        already = NotificationRead.objects.filter(outbox=item).exists()

        def apply(receipt, current):
            if not already:
                NotificationRead.objects.create(
                    organization_id=org,
                    command=receipt,
                    outbox=item,
                    actor_user_id=actor_id,
                    recorded_at=receipt.recorded_at,
                )

        return Plan(
            response_body={"code": "ALREADY_READ" if already else "SAVED", "outbox_id": outbox_id},
            apply=apply,
            target_type="USER",
            target_id=actor_id,
            new_snapshot=_snapshot(outbox_id=outbox_id),
        )

    return _execute(
        command_type="NOTIFICATION_MARK_READ", request={"outbox": outbox_id}, build=build, **context
    )


def configure_mail_relay(
    *,
    host,
    port,
    tls_mode,
    auth_mode,
    username,
    password,
    sender,
    base_revision=None,
    **context,
):
    """Administrator sets the organization's outgoing-mail relay (SPEC DEP-13, issue #8).

    The relay serves only this agency's notification email. It has no alert recipients: host
    alerts use the server relay set in the system-administration console (SPEC 13.0.0, #445).
    password=None keeps the stored password; a string replaces it. With IP authentication any
    stored password is dropped. The audit snapshots record that a password is set, never it.
    base_revision refuses a save over a change made since the page was shown.
    """
    from cya.notifications import relay as rules_relay
    from cya.notifications.models import MailRelay

    values = rules_relay.validate_connection(
        host=host,
        port=port,
        tls_mode=tls_mode,
        auth_mode=auth_mode,
        username=username,
        sender=sender,
    )
    if password is not None and not isinstance(password, str):
        raise rules_relay.RelayError("the password is not valid")
    if password is not None and len(password) > 1024:
        raise rules_relay.RelayError("the password is too long")
    # Encrypt before the command runs, so the request digest never holds the plaintext.
    ciphertext = None
    if values["auth_mode"] == "PASSWORD" and password:
        ciphertext = rules_relay.encrypt_password(password)
    org = context["organization_id"]

    def build(actor):
        row = MailRelay.objects.select_for_update().filter(organization_id=org).first()
        if base_revision is not None and (row.revision if row else 0) != base_revision:
            raise rules_relay.RelayError(
                "the relay settings were changed since this page was shown; review them again"
            )
        if values["auth_mode"] == "IP":
            stored = ""
        elif ciphertext is not None:
            stored = ciphertext
        else:
            stored = row.password_ciphertext if row else ""
        if values["auth_mode"] == "PASSWORD" and not stored:
            raise rules_relay.RelayError("enter the relay password")
        prior = rules_relay.snapshot(row, recipients=False)
        revision = (row.revision + 1) if row else 1

        def apply(receipt, current):
            MailRelay.objects.update_or_create(
                organization_id=org,
                defaults={**values, "password_ciphertext": stored, "revision": revision},
            )

        after = MailRelay(**values, password_ciphertext=stored, revision=revision)
        return Plan(
            response_body={"code": "SAVED", "revision": revision},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot=prior,
            new_snapshot=rules_relay.snapshot(after, recipients=False),
        )

    return _execute(
        command_type="MAIL_RELAY_SET",
        # The digest covers whether a new password was given, never the password or ciphertext.
        request={**values, "password_replaced": ciphertext is not None, "base": base_revision},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )


def requeue_email(**context):
    """Administrator sends given-up notification email again (SPEC 13 NOT-4; issue #224).

    Reopens at most delivery.GIVEN_UP_PAGE given-up emails, oldest first; the next delivery run
    sends them through the relay. Use it after fixing the relay or a recipient's address.
    """
    from cya.notifications import delivery
    from cya.notifications.models import NotificationRequeue

    org = context["organization_id"]

    def build(actor):
        found = delivery.given_up(org)

        def apply(receipt, current):
            NotificationRequeue.objects.bulk_create(
                [
                    NotificationRequeue(
                        organization_id=org,
                        command=receipt,
                        outbox=row,
                        after_attempt=last.attempt_number,
                        actor_user_id=receipt.actor_user_id,
                        recorded_at=receipt.recorded_at,
                    )
                    for row, last in found
                ]
            )

        ids = [str(row.pk) for row, _last in found]
        return Plan(
            response_body={"code": "REQUEUED", "count": len(ids)},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={"schema_version": 1, "values": {"outbox_ids": ids}},
        )

    return _execute(
        command_type="NOTIFICATION_REQUEUE",
        request={"requeue": True},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )


def request_mail_relay_test(**context):
    """Administrator asks for a test email (DEP-13). Audited; the caller sends after it commits.

    Returns the command result; its body names the relay revision to send through. Sending is
    left to the caller so that no database transaction is held open during SMTP.
    """
    from cya.notifications.models import MailRelay
    from cya.notifications.relay import RelayError

    org = context["organization_id"]

    def build(actor):
        row = MailRelay.objects.filter(organization_id=org).first()
        if row is None:
            raise RelayError("save the relay settings before sending a test email")
        return Plan(
            response_body={"code": "TEST_REQUESTED", "revision": row.revision},
            apply=lambda receipt, current: None,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={"schema_version": 1, "values": {"revision": row.revision}},
        )

    return _execute(
        command_type="MAIL_RELAY_TEST",
        request={"test": True},
        build=build,
        permission=POLICY_ACTION,
        **context,
    )
