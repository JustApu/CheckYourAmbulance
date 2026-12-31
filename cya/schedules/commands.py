"""Audited administrator revisions and explicit operator-only initial seeding."""

import json
import re
from dataclasses import asdict, replace
from datetime import time
from uuid import uuid4

from django.conf import settings
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.backend import load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.core.models import CommandReceipt
from cya.schedules.engine import Rule
from cya.schedules.models import ScheduleRule
from cya.schedules.names import (
    NameRefused,
    append_name,
    clean_name,
    latest_name,
    readable_key,
    refuse_taken_name,
)
from tools.command_identity import worker_operation_id

# SPEC §5.2 demonstration schedule values; editable configuration, never recurrence-engine behavior.
DEFAULT_SCHEDULES = (
    # These slot IDs are stable persisted keys; display names are configurable.
    ("first-due-0600", "DAILY", time(6)),
    ("first-due-1800", "DAILY", time(18)),
    ("second-due-weekday", "WEEKDAY", time(9)),
    ("second-due-weekend", "WEEKEND", time(12)),
    ("third-due-1800", "DAILY", time(18)),
    ("fourth-due-1800", "DAILY", time(18)),
)


def _values(rule):
    return {
        key: value.isoformat() if hasattr(value, "isoformat") else value
        for key, value in asdict(rule).items()
    }


def _slot(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", value) is None:
        raise ValueError("slot must be 1–100 lowercase letters, digits or hyphens")


def _append(org_id, slot, revision, rule, receipt, actor):
    return ScheduleRule.objects.create(
        organization_id=org_id,
        slot=slot,
        revision=revision,
        **asdict(rule),
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        recorded_at=receipt.recorded_at,
    )


class ScheduleRefused(ValueError):
    """The revision cannot be appended to the slot as it stands; the message says why."""


def _request(slot, rule, effective_now, expected_revision, name=None):
    """What identifies one request. The operator command's digest is unchanged."""
    request = {"slot": slot, **_values(rule)}
    if effective_now:
        request["effective_at"] = "now"
    if expected_revision is not None:
        request["expected_revision"] = expected_revision
    if name is not None:
        request["name"] = name
    return request


def _refuse_stale_or_unchanged(prior, new, expected_revision):
    if (prior.revision if prior else 0) != expected_revision:
        raise ScheduleRefused(
            "That slot name is already used"
            if expected_revision == 0
            else "The schedule changed since this page was opened; review it and try again"
        )
    if prior and replace(prior.as_rule(), effective_at=new.effective_at) == new:
        raise ScheduleRefused("The schedule already has those values")


def _administrator(organization_id, actor_id):
    """(the organization, the Actor) under the organization and user locks, or CommandDenied."""
    with locked_identities(organization_id, [actor_id]) as (organization, users):
        user = users[actor_id]
        roles = load_state(DatabaseRoleBackend(), user).grants
        actor = Actor(
            user=user,
            roles=tuple(sorted((Role.CREW if r == Role.EMT else r).value for r in roles)),
        )
        if not organization.active or not user.active or Role.ADMINISTRATOR not in roles:
            raise CommandDenied(actor)
        return organization, actor


def publish_rule(
    *,
    organization_id,
    actor_id,
    slot,
    rule,
    operation_id,
    correlation_id,
    request_attempt_id,
    effective_now=False,
    expected_revision=None,
    name=None,
):
    """Append a revision under current admin authorization, retaining all history.

    With effective_now the server sets the effective instant when it records the revision, so
    rule.effective_at is ignored and a resubmitted request replays. expected_revision, when
    given, is the slot's latest revision the caller saw (0: the slot must be new); a revision
    that changes nothing, or takes effect in the past, is then refused too.
    name, for a new slot only, is the name people see for it (cya.schedules.names).
    """
    _slot(slot)
    if name is not None:
        if expected_revision != 0:
            raise ValueError("a name is given only with a new slot; use rename_slot")
        name = clean_name(name)
    if not isinstance(rule, Rule):
        raise ValueError("rule must be a validated Rule")

    def authorize(org):
        current_org, actor = _administrator(organization_id, actor_id)
        if rule.zone != current_org.station_zone:
            raise ValueError("Schedule zone must match station zone")
        return actor

    def prepare(actor):
        prior = (
            ScheduleRule.objects.filter(organization_id=organization_id, slot=slot)
            .order_by("-revision")
            .first()
        )
        revision = prior.revision + 1 if prior else 1
        new = replace(rule, effective_at=timezone.now()) if effective_now else rule
        if expected_revision is not None:
            # Checked here, not before the command, so a replay of a saved request still replays.
            if not effective_now and new.effective_at <= timezone.now():
                raise ScheduleRefused("A change cannot take effect in the past")
            _refuse_stale_or_unchanged(prior, new, expected_revision)
        if prior and new.effective_at <= prior.effective_at:
            raise ScheduleRefused("A revision must take effect after the previous revision")
        if prior is None:
            refuse_taken_name(organization_id, slot, name)

        def apply(receipt, current):
            _append(organization_id, slot, revision, new, receipt, current)
            if name is not None:
                append_name(organization_id, slot, 1, name, receipt, current)

        named = {} if name is None else {"name": name}
        return Plan(
            response_body={"slot": slot, "revision": revision},
            apply=apply,
            prior_snapshot={
                "schema_version": 1,
                "values": {"slot": slot, "revision": prior.revision, **_values(prior.as_rule())},
            }
            if prior
            else None,
            new_snapshot={
                "schema_version": 1,
                "values": {"slot": slot, "revision": revision, **_values(new), **named},
            },
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="SCHEDULE_PUBLISH",
        request_digest=digest(_request(slot, rule, effective_now, expected_revision, name)),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=prepare,
    )


def rename_slot(
    *,
    organization_id,
    actor_id,
    slot,
    name,
    expected_revision,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """An Administrator gives a slot another name, at once (issue #878).

    Only the name changes: the slot's key, revisions, bindings and obligations stay as they are.
    expected_revision is the slot's latest name revision the caller saw (0: it had none).
    """
    _slot(slot)
    name = clean_name(name)

    def prepare(actor):
        if not ScheduleRule.objects.filter(organization_id=organization_id, slot=slot).exists():
            raise NameRefused("That schedule slot does not exist")
        prior = latest_name(organization_id, slot)
        revision = prior.revision if prior else 0
        if revision != expected_revision:
            raise NameRefused(
                "The name changed since this page was opened; review it and try again"
            )
        shown = prior.name if prior else readable_key(slot)
        if name == shown:
            raise NameRefused("The schedule slot already has that name")
        refuse_taken_name(organization_id, slot, name)
        values = {"slot": slot, "name_revision": revision + 1, "name": name}
        return Plan(
            response_body=values,
            apply=lambda receipt, current: append_name(
                organization_id, slot, revision + 1, name, receipt, current
            ),
            prior_snapshot={
                "schema_version": 1,
                "values": {"slot": slot, "name_revision": revision, "name": shown},
            },
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="SCHEDULE_RENAME",
        request_digest=digest({"slot": slot, "name": name, "expected_revision": expected_revision}),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=lambda org: _administrator(organization_id, actor_id)[1],
        prepare=prepare,
    )


def seed_default_schedules(organization_id, effective_at):
    """Explicit setup command, not a migration that guesses the organization."""
    if settings.CYA_DATABASE_ROLE != "schema_owner":
        raise PermissionError("Initial seeding requires schema_owner mode")
    service, action = "operator.schedules", "SCHEDULE_SEED"
    prior_receipts = list(
        CommandReceipt.objects.filter(
            organization_id=organization_id,
            service_identity=service,
            command_type=action,
        ).order_by("recorded_at")[:2]
    )
    if len(prior_receipts) > 1:
        raise ValueError("Multiple initial schedule receipts exist; inspect before retrying")
    if prior_receipts:
        prior = prior_receipts[0]
        if not prior.job_key:
            raise ValueError("Initial schedule receipt has no worker identity")
        key, operation_id = prior.job_key, str(prior.operation_id)
    else:
        key = json.dumps(["default-schedules-initial-v1"], separators=(",", ":"))
        operation_id = str(worker_operation_id(str(organization_id), service, action, key))
    attempt = str(uuid4())

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=service, job_key=key)

    def prepare(actor):
        org = Organization.objects.get(pk=organization_id)
        if ScheduleRule.objects.filter(
            organization=org, slot__in=[s[0] for s in DEFAULT_SCHEDULES]
        ).exists():
            raise ValueError("Initial slots already exist; use administrator revisions")
        for slot, _recurrence, _wall in DEFAULT_SCHEDULES:
            refuse_taken_name(organization_id, slot)
        rules = [
            (slot, Rule(org.station_zone, wall, effective_at, recurrence))
            for slot, recurrence, wall in DEFAULT_SCHEDULES
        ]

        def apply(receipt, current):
            for slot, rule in rules:
                _append(organization_id, slot, 1, rule, receipt, current)

        return Plan(
            response_body={"code": "SEEDED", "count": len(rules)},
            apply=apply,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "slots": [s for s, _ in rules],
                    "effective_at": effective_at.isoformat(),
                    "zone": org.station_zone,
                },
            },
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=action,
        request_digest=digest({"effective_at": effective_at.isoformat()}),
        correlation_id=attempt,
        request_attempt_id=attempt,
        authorize=authorize,
        prepare=prepare,
    )
