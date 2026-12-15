"""Scheduled and random audit programs, and exemptions from them (SPEC 18.0.0 KAUD-1, KAUD-2,
KAUD-4; issue #608).

A Supervisor or Administrator (SPEC 3.3) sets up a program for one kit definition or for the
sealable cabinets: PERIODIC (each period, every candidate whose last full inspection is at least
a period ago) or RANDOM (a count or a percentage of the candidates each period, weighted by time
since full inspection). A program may skip candidates fully inspected within min_days. Each
change is a new kit_audit_program revision; ending a program is a revision with active false.
The selection itself is the worker's (cya.seals.audit_selection).

A Supervisor or Administrator may also exempt a sealable kit or cabinet from automatic audits
for 1 to 365 days, with a reason; the exemption ends at its time.

Each command runs through run_command under the organization lock (operation-id replay, success
or failure audit). Snapshots and response bodies hold ids, numbers and booleans only, never the
exemption's reason.
"""

from datetime import timedelta

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.checklists.models import Compartment, KitInstance, Vehicle
from cya.core.audit_commands import CommandRefused, Plan, run_command
from cya.kits.definitions import authorizer
from cya.kits.models import KitDefinition
from cya.kits.sealable import kit_sealable
from cya.seals.models import (
    AUDIT_PROGRAM_MODES,
    AUDIT_PROGRAM_SUBJECTS,
    MAX_AUDIT_CANDIDATES,
    MAX_AUDIT_MIN_DAYS,
    MAX_AUDIT_PERIOD_DAYS,
    MAX_EXEMPTION_DAYS,
    MAX_EXEMPTION_REASON,
    KitAuditExemption,
    KitAuditProgram,
)

PROGRAM_ACTION = "manage_kit_audit_programs"
EXEMPT_ACTION = "exempt_kit_audit"
SET_COMMAND = "KIT_AUDIT_PROGRAM_SET"
END_COMMAND = "KIT_AUDIT_PROGRAM_END"
EXEMPT_COMMAND = "KIT_AUDIT_EXEMPT"
MAX_PROGRAMS = 200  # program histories an organization may hold; every list read is bounded
MAX_ACTIVE_EXEMPTIONS = 5000
SETTINGS = (
    "subject",
    "kit_definition_id",
    "mode",
    "period_days",
    "select_count",
    "select_percent",
    "min_days",
)


class AuditProgramError(CommandRefused):
    """A program or exemption rule was violated; nothing is recorded.

    code is the bounded reason code the failure audit records; the message is for the person.
    """

    def __init__(self, message, code="KIT_AUDIT_INVALID"):
        super().__init__(code, message)
        self.code = code


def _whole(value, name, low, high, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int or not low <= value <= high:
        raise AuditProgramError(f"{name} must be a whole number from {low} to {high}")
    return value


def clean_settings(
    *,
    subject,
    mode,
    period_days,
    kit_definition_id=None,
    select_count=None,
    select_percent=None,
    min_days=None,
):
    """The program settings, validated; raises AuditProgramError."""
    if subject not in AUDIT_PROGRAM_SUBJECTS:
        raise AuditProgramError("choose a kit definition or the sealable cabinets")
    if subject == "KIT_DEFINITION":
        try:
            kit_definition_id = canonical_id(kit_definition_id)
        except (TypeError, ValueError):
            raise AuditProgramError("choose a kit definition") from None
    elif kit_definition_id is not None:
        raise AuditProgramError("a cabinet program names no kit definition")
    if mode not in AUDIT_PROGRAM_MODES:
        raise AuditProgramError("choose periodic or random")
    period_days = _whole(period_days, "period_days", 1, MAX_AUDIT_PERIOD_DAYS)
    select_count = _whole(select_count, "select_count", 1, MAX_AUDIT_CANDIDATES, optional=True)
    select_percent = _whole(select_percent, "select_percent", 1, 100, optional=True)
    min_days = _whole(min_days, "min_days", 1, MAX_AUDIT_MIN_DAYS, optional=True)
    if mode == "PERIODIC" and (select_count is not None or select_percent is not None):
        raise AuditProgramError("a periodic program selects every candidate due; give no count")
    if mode == "RANDOM" and (select_count is None) == (select_percent is None):
        raise AuditProgramError("a random program needs either a count or a percentage")
    return {
        "subject": subject,
        "kit_definition_id": kit_definition_id,
        "mode": mode,
        "period_days": period_days,
        "select_count": select_count,
        "select_percent": select_percent,
        "min_days": min_days,
    }


def _row_settings(row):
    return {
        "subject": row.subject,
        "kit_definition_id": str(row.kit_definition_id) if row.kit_definition_id else None,
        "mode": row.mode,
        "period_days": row.period_days,
        "select_count": row.select_count,
        "select_percent": row.select_percent,
        "min_days": row.min_days,
    }


def latest_programs(organization_id, *, at=None):
    """{program_id: its latest revision recorded by `at` (default now)}, oldest program first."""
    at = at or timezone.now()
    rows = list(
        KitAuditProgram.objects.filter(organization_id=organization_id, recorded_at__lte=at)
        .order_by("program_id", "-revision")
        .select_related("kit_definition")[: MAX_PROGRAMS * 50 + 1]
    )
    if len(rows) > MAX_PROGRAMS * 50:
        raise ValueError("audit program history exceeds its supported size")
    latest = {}
    for row in rows:
        latest.setdefault(str(row.program_id), row)
    return dict(sorted(latest.items(), key=lambda pair: (pair[1].recorded_at, pair[0])))


def first_revisions(organization_id, program_ids):
    """{program_id: revision 1}; its recorded_at anchors the program's periods."""
    return {
        str(row.program_id): row
        for row in KitAuditProgram.objects.filter(
            organization_id=organization_id, program_id__in=list(program_ids), revision=1
        )
    }


def _snapshot(program_id, revision, settings, active):
    return {
        "schema_version": 1,
        "values": {"program_id": program_id, "revision": revision, **settings, "active": active},
    }


def _append_program(
    organization_id, receipt, current, *, row_id, program_id, revision, settings, active
):
    KitAuditProgram.objects.create(
        id=row_id,
        organization_id=organization_id,
        program_id=program_id,
        revision=revision,
        subject=settings["subject"],
        kit_definition_id=settings["kit_definition_id"],
        mode=settings["mode"],
        period_days=settings["period_days"],
        select_count=settings["select_count"],
        select_percent=settings["select_percent"],
        min_days=settings["min_days"],
        active=active,
        command=receipt,
        recorded_at=receipt.recorded_at,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
    )


def _latest(organization_id, program_id):
    return (
        KitAuditProgram.objects.filter(organization_id=organization_id, program_id=program_id)
        .order_by("-revision")
        .first()
    )


def set_audit_program(*, program_id=None, **fields):
    """Create a program (program_id None) or change one, as a new revision (KAUD-1).

    The context keys (organization_id, actor_id, operation_id, correlation_id,
    request_attempt_id) come with the settings. A change keeps the program's subject; settings
    equal to the latest revision's are refused with code NO_CHANGE, and an ended program cannot
    be changed.
    """
    context = {
        key: fields.pop(key)
        for key in (
            "organization_id",
            "actor_id",
            "operation_id",
            "correlation_id",
            "request_attempt_id",
        )
    }
    org = context["organization_id"]
    canonical_id(org)
    canonical_id(context["actor_id"])
    if program_id is not None:
        program_id = canonical_id(program_id)
    settings = clean_settings(**fields)

    def build(actor):
        now = timezone.now()
        if (
            settings["kit_definition_id"] is not None
            and not KitDefinition.objects.filter(
                organization_id=org, pk=settings["kit_definition_id"], active=True
            ).exists()
        ):
            raise AuditProgramError("the kit definition is not an active one of the organization")
        if program_id is None:
            active = sum(1 for row in latest_programs(org, at=now).values() if row.active)
            if active >= MAX_PROGRAMS:
                raise AuditProgramError(f"an organization has at most {MAX_PROGRAMS} programs")
            target, revision, prior = new_id(), 1, None
        else:
            latest = _latest(org, program_id)
            if latest is None:
                raise AuditProgramError("no such audit program", code="KIT_AUDIT_PROGRAM_NOT_FOUND")
            if not latest.active:
                raise AuditProgramError(
                    "the audit program has ended", code="KIT_AUDIT_PROGRAM_ENDED"
                )
            prior = _row_settings(latest)
            if (prior["subject"], prior["kit_definition_id"]) != (
                settings["subject"],
                settings["kit_definition_id"],
            ):
                raise AuditProgramError("a program keeps its kit definition or cabinets")
            if prior == settings:
                raise AuditProgramError("the program already has these settings", code="NO_CHANGE")
            target, revision = program_id, latest.revision + 1
        row_id = new_id()

        def apply(receipt, current):
            _append_program(
                org,
                receipt,
                current,
                row_id=row_id,
                program_id=target,
                revision=revision,
                settings=settings,
                active=True,
            )

        body = {"code": "KIT_AUDIT_PROGRAM_SET", "program_id": target, "revision": revision}
        return Plan(
            response_body=body,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            recorded_at=now,
            prior_snapshot=None if prior is None else _snapshot(target, revision - 1, prior, True),
            new_snapshot=_snapshot(target, revision, settings, True),
        )

    return run_command(
        organization_id=org,
        operation_id=context["operation_id"],
        command_type=SET_COMMAND,
        request_digest=digest({"program_id": program_id, **settings}),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org, context["actor_id"], PROGRAM_ACTION, lock_organization=True),
        prepare=build,
    )


def end_audit_program(*, program_id, **context):
    """End a program: a revision with active false and the same settings (KAUD-1)."""
    org = context["organization_id"]
    canonical_id(org)
    canonical_id(context["actor_id"])
    program_id = canonical_id(program_id)

    def build(actor):
        now = timezone.now()
        latest = _latest(org, program_id)
        if latest is None:
            raise AuditProgramError("no such audit program", code="KIT_AUDIT_PROGRAM_NOT_FOUND")
        if not latest.active:
            raise AuditProgramError("the audit program has already ended", code="NO_CHANGE")
        settings = _row_settings(latest)
        row_id, revision = new_id(), latest.revision + 1

        def apply(receipt, current):
            _append_program(
                org,
                receipt,
                current,
                row_id=row_id,
                program_id=program_id,
                revision=revision,
                settings=settings,
                active=False,
            )

        body = {"code": "KIT_AUDIT_PROGRAM_ENDED", "program_id": program_id, "revision": revision}
        return Plan(
            response_body=body,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            recorded_at=now,
            prior_snapshot=_snapshot(program_id, latest.revision, settings, True),
            new_snapshot=_snapshot(program_id, revision, settings, False),
        )

    return run_command(
        organization_id=org,
        operation_id=context["operation_id"],
        command_type=END_COMMAND,
        request_digest=digest({"program_id": program_id}),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org, context["actor_id"], PROGRAM_ACTION, lock_organization=True),
        prepare=build,
    )


def _exemption_subject(org, kit_id, vehicle_id, slot_id, now):
    """Refuse unless the subject is a kit or cabinet designated sealable now."""
    if kit_id is not None:
        kit = KitInstance.objects.filter(organization_id=org, pk=kit_id, active=True).first()
        if kit is None or not kit_sealable(org, [kit_id], now):
            raise AuditProgramError("the kit is not an active kit designated sealable")
        return
    if not Vehicle.objects.filter(organization_id=org, pk=vehicle_id, active=True).exists():
        raise AuditProgramError("the vehicle is not an active vehicle of the organization")
    row = (
        Compartment.objects.filter(
            organization_id=org,
            vehicle_id=vehicle_id,
            stable_slot_id=slot_id,
            effective_at__lte=now,
        )
        .order_by("-effective_at", "-revision")
        .first()
    )
    if row is None or row.retired or not row.sealable:
        raise AuditProgramError("the compartment is not designated sealable")


def exempt_from_audits(*, reason, days, kit_id=None, vehicle_id=None, slot_id=None, **context):
    """Leave one sealable kit, or one vehicle's sealable cabinet, out of automatic audits for
    `days` days from now, with a reason (KAUD-4). The reason is never put in the audit snapshot.
    """
    org = context["organization_id"]
    canonical_id(org)
    canonical_id(context["actor_id"])
    if (kit_id is None) == (slot_id is None) or (slot_id is None) != (vehicle_id is None):
        raise AuditProgramError("choose exactly one kit, or one vehicle's cabinet")
    kit_id = canonical_id(kit_id) if kit_id is not None else None
    vehicle_id = canonical_id(vehicle_id) if vehicle_id is not None else None
    slot_id = canonical_id(slot_id) if slot_id is not None else None
    days = _whole(days, "days", 1, MAX_EXEMPTION_DAYS)
    if not isinstance(reason, str) or not reason.strip():
        raise AuditProgramError("a reason is required")
    reason = reason.strip()
    if len(reason) > MAX_EXEMPTION_REASON:
        raise AuditProgramError(f"a reason is at most {MAX_EXEMPTION_REASON} characters")

    def build(actor):
        now = timezone.now()
        _exemption_subject(org, kit_id, vehicle_id, slot_id, now)
        row_id = new_id()

        def apply(receipt, current):
            KitAuditExemption.objects.create(
                id=row_id,
                organization_id=org,
                kit_id=kit_id,
                vehicle_id=vehicle_id,
                compartment_slot_id=slot_id,
                reason=reason,
                ends_at=receipt.recorded_at + timedelta(days=days),
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        values = {
            "exemption_id": row_id,
            "kit_id": kit_id,
            "vehicle_id": vehicle_id,
            "slot_id": slot_id,
            "days": days,
            "ends_at": (now + timedelta(days=days)).isoformat(),
        }
        return Plan(
            response_body={"code": "KIT_AUDIT_EXEMPTED", **values},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            recorded_at=now,
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=org,
        operation_id=context["operation_id"],
        command_type=EXEMPT_COMMAND,
        request_digest=digest(
            {
                "kit_id": kit_id,
                "vehicle_id": vehicle_id,
                "slot_id": slot_id,
                "days": days,
                "reason": reason,
            }
        ),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org, context["actor_id"], EXEMPT_ACTION, lock_organization=True),
        prepare=build,
    )


def active_exemptions(organization_id, at):
    """The exemptions in force at `at` (recorded by then, ending after it), newest first."""
    rows = list(
        KitAuditExemption.objects.filter(
            organization_id=organization_id, recorded_at__lte=at, ends_at__gt=at
        ).order_by("-recorded_at", "id")[: MAX_ACTIVE_EXEMPTIONS + 1]
    )
    if len(rows) > MAX_ACTIVE_EXEMPTIONS:
        raise ValueError("active audit exemptions exceed their supported number")
    return rows


def exempt_keys(rows):
    """{("kit", kit id) or ("slot", vehicle id, slot id)} for exemption rows."""
    keys = set()
    for row in rows:
        if row.kit_id:
            keys.add(("kit", str(row.kit_id)))
        else:
            keys.add(("slot", str(row.vehicle_id), str(row.compartment_slot_id)))
    return keys
