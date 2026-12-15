"""The audit-selection job: scheduled and random kit and cabinet audits (SPEC 18.0.0 KAUD-2 to
KAUD-4, KAUD-9; issue #608).

Each run, for every program whose latest revision is active, the job works out the current
period, counted from revision 1's recorded_at: a RANDOM program's periods are its period_days
long; a PERIODIC program is evaluated daily, so its periods are one day long (review of #608:
evaluated once per N-day period, a kit resealed just after a period began could wait almost 2N
days; evaluated daily, every candidate is selected within about N days of its reseal). A
program keeps its mode and period_days for life (set_audit_program and the database refuse a
change), so the period index never changes meaning. A period with no selection yet, and at least
one subject to select, gets one worker command (service worker.kit_audit_selection, command
SEAL_AUDIT_SELECT, job key ["<program id>","<period index>"]) whose operation id is derived from
the key, so a rerun or a second worker replays without writing. A period with nothing to select
writes nothing, and a later run in the same period looks again. The command, under the
organization lock and with the candidates' vehicles and kits locked:

- lists the candidates (KAUD-4): for a kit definition, its active kits on an active vehicle that
  is not Out of Service, designated sealable, holding an intact seal applied under the current
  designation (SEAL-10, CAB-7: see cya.seals.reliance), with no outstanding audit and no
  exemption in force; for cabinets, the current sealable, unretired compartments of such
  vehicles, on the same conditions. Unassigned reserve kits are never candidates. More than
  MAX_AUDIT_CANDIDATES candidates is refused, not truncated;
- weighs each by whole days since its current seal's reseal (its last full inspection and
  reseal; for one never fully inspected, its first seal), at least 1; a program's min_days
  leaves out those resealed more recently (KAUD-2);
- chooses: PERIODIC takes every candidate whose weight is at least the period; RANDOM takes the
  count, or the percentage rounded up, by weighted sampling without replacement (Efraimidis and
  Spirakis: key u ** (1 / weight) from random.Random(seed), highest keys win), so the
  longest-unchecked are the most likely;
- records the kit_audit_selection row (program revision, candidates with weights, the seed, the
  result: KAUD-3) and one AUDIT_REQUEST per chosen subject naming it, attributed to the system;
- notifies seal_audit.selected (KAUD-9).

The same job then withdraws every outstanding audit, selected or manual, whose kit or cabinet is
no longer sealable (KAUD-4): one worker command per request (command SEAL_AUDIT_WITHDRAW, job key
["<request event id>"]) appends AUDIT_WITHDRAWN, "no longer sealable". The requests to withdraw
are found in SQL (pending requests joined to the subject's latest designation), paged by
(recorded_at, id), so a backlog of sealable requests never hides an unsealable one. A kit that
has left every vehicle, or is inactive, cannot carry a seal event (the kit must be on the event's
vehicle), so its audit stays outstanding until the kit is back on a vehicle; the sweep then
withdraws it if the kit is still not sealable.

A failure in one program or one organization is logged with a fixed code, counted in the report,
and does not stop the others.

An audit has no due date and changes no operational status (KAUD-8).
"""

import json
import logging
import math
import random
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.checklists.models import Compartment, KitInstance, Vehicle
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.core.models import CommandReceipt
from cya.kits.models import KitInstanceDefinition, KitSealDesignation
from cya.notifications.recipients import notify
from cya.operations.models import VehicleStatusEvent
from cya.seals.audit_programs import (
    active_exemptions,
    exempt_keys,
    first_revisions,
    latest_programs,
)
from cya.seals.commands import MAX_EVENTS, _event_state, _qualifying, invalidated_batches
from cya.seals.models import (
    AUDIT_SELECTION_SERVICE,
    MAX_AUDIT_CANDIDATES,
    WITHDRAWN_REASON,
    KitAuditProgram,
    KitAuditSelection,
    SealEvent,
)
from cya.seals.reliance import (
    compartment_designation_starts,
    kit_designation_starts,
    relied_on,
)
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = AUDIT_SELECTION_SERVICE
SELECT_COMMAND = "SEAL_AUDIT_SELECT"
WITHDRAW_COMMAND = "SEAL_AUDIT_WITHDRAW"
SELECTED_EVENT = "seal_audit.selected"
FULFILLED_EVENT = "seal_audit.fulfilled"
SOURCE = "seal_event"
LOOKUP = 2000  # ids per IN (...) read
STREAM_LOOKUP = 200  # subjects (kits or vehicles) whose seal streams one read covers
MAX_STREAM_ROWS = 200000  # seal events one stream read may return
MAX_KITS_READ = 20000  # kits of one definition read per selection
SWEEP_PAGE = 500  # withdrawal candidates read per page
MAX_SWEEP = 2000  # withdrawals attempted per organization per run
DAY = timedelta(days=1)


@dataclass
class SelectionReport:
    selected: int = 0
    requested: int = 0
    already: int = 0
    withdrawn: int = 0
    errors: int = 0
    idle: int = 0  # programs with nothing to select this run
    periods: list = field(default_factory=list)


def _key(*parts):
    return json.dumps([str(p) for p in parts], separators=(",", ":"))


def _operation(organization_id, command, key):
    return str(worker_operation_id(str(organization_id), SERVICE, command, key))


def _chunks(values, size=LOOKUP):
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start : start + size]


def period_of(anchor, period_days, now):
    """(index, start, end) of the period containing now, counted from anchor."""
    length = timedelta(days=period_days)
    index = int((now - anchor) // length)
    start = anchor + index * length
    return index, start, start + length


def period_days_of(program):
    """The length of the program's periods: one day for PERIODIC (evaluated daily), else
    period_days. The database trigger on kit_audit_selection uses the same rule."""
    return 1 if program.mode == "PERIODIC" else program.period_days


def program_period(program, anchor, now):
    return period_of(anchor, period_days_of(program), now)


def weight_days(sealed_at, now):
    """Whole days since the seal's reseal, at least 1 (KAUD-2)."""
    return max(1, int((now - sealed_at) // DAY))


def choose(mode, candidates, *, period_days, seed, select_count=None, select_percent=None):
    """The chosen candidates (KAUD-2), from the recorded inputs only, so it can be re-derived.

    candidates are dicts with subject, id, vehicle_id, weight_days, in the recorded order.
    PERIODIC takes every candidate not fully inspected for at least period_days.
    """
    if mode == "PERIODIC":
        return [c for c in candidates if c["weight_days"] >= period_days]
    n = len(candidates)
    k = select_count if select_count is not None else math.ceil(n * select_percent / 100)
    k = min(k, n)
    if k == 0:
        return []
    rng = random.Random(int(seed, 16))
    keyed = []
    for candidate in candidates:
        u = rng.random()
        keyed.append((u ** (1 / candidate["weight_days"]), candidate))
    keyed.sort(
        key=lambda pair: (-pair[0], pair[1]["subject"], pair[1]["vehicle_id"], pair[1]["id"])
    )
    return [candidate for _key, candidate in keyed[:k]]


def _eligible_vehicles(organization_id, only=None):
    """Active vehicles that are not Out of Service now (of `only`, when given), in id order."""
    rows = Vehicle.objects.filter(organization_id=organization_id, active=True)
    if only is not None:
        rows = rows.filter(pk__in=list(only))
    ids = [str(v) for v in rows.order_by("id").values_list("id", flat=True)]
    latest = {}
    for chunk in _chunks(ids):
        for row in (
            VehicleStatusEvent.objects.filter(organization_id=organization_id, vehicle_id__in=chunk)
            .order_by("vehicle_id", "-sequence")
            .values("vehicle_id", "status")
        ):
            latest.setdefault(str(row["vehicle_id"]), row["status"])
    return [v for v in ids if latest.get(v) != "OUT_OF_SERVICE"]


def _streams(organization_id, field_name, values, **filters):
    """{stream key: [events in sequence order]} for the seal events whose field_name is in
    values. Each read covers at most STREAM_LOOKUP subjects and MAX_STREAM_ROWS events, and a
    stream longer than MAX_EVENTS is refused, as a single-stream read is.

    A kit's seal history is one stream across every vehicle it has been on (as
    cya.seals.commands reads it), so kit events are ordered by kit and sequence alone; a
    cabinet's stream is per vehicle and slot."""
    ordering = (
        ("kit_id", "sequence")
        if field_name == "kit_id"
        else ("vehicle_id", "compartment_slot_id", "sequence")
    )
    streams = {}
    for chunk in _chunks(sorted(values), STREAM_LOOKUP):
        rows = list(
            SealEvent.objects.filter(
                organization_id=organization_id, **{f"{field_name}__in": chunk}, **filters
            ).order_by(*ordering)[: MAX_STREAM_ROWS + 1]
        )
        if len(rows) > MAX_STREAM_ROWS:
            raise CommandRefused("KIT_AUDIT_TOO_MANY", "seal histories exceed one read")
        for event in rows:
            if event.kit_id is not None:
                key = ("kit", str(event.kit_id))
            else:
                key = ("slot", str(event.vehicle_id), str(event.compartment_slot_id))
            stream = streams.setdefault(key, [])
            stream.append(event)
            if len(stream) > MAX_EVENTS:
                raise CommandRefused("KIT_AUDIT_TOO_MANY", "a seal history exceeds its limit")
    return streams


def _relied_seal(events, invalidated, start):
    """The intact seal relied on under the current designation, or None; and whether an audit
    is pending."""
    seal, pending = _event_state(events, invalidated=invalidated)
    if seal is not None and not relied_on(seal, start):
        seal = None  # applied before the current designation began (SEAL-10)
    return seal, pending


def _kit_candidates(organization_id, definition_id, vehicles, now, *, lock):
    kit_ids = [
        str(k)
        for k in KitInstanceDefinition.objects.filter(
            organization_id=organization_id, definition_id=definition_id
        ).values_list("kit_id", flat=True)[: MAX_KITS_READ + 1]
    ]
    if len(kit_ids) > MAX_KITS_READ:
        raise CommandRefused("KIT_AUDIT_TOO_MANY", "the kit definition has too many kits")
    vehicle_set = set(vehicles)
    kits = []
    for chunk in _chunks(sorted(kit_ids)):
        rows = KitInstance.objects.filter(
            organization_id=organization_id,
            pk__in=chunk,
            active=True,
            vehicle_id__in=sorted(vehicle_set),
        ).order_by("id")
        if lock:
            rows = rows.select_for_update()
        kits.extend((str(kid), str(vid)) for kid, vid in rows.values_list("id", "vehicle_id"))
    starts = {}
    for chunk in _chunks([k for k, _v in kits]):
        starts.update(kit_designation_starts(organization_id, chunk, now))
    kits = [(k, v) for k, v in kits if k in starts]
    streams = _streams(organization_id, "kit_id", [k for k, _v in kits])
    invalidated = invalidated_batches([e for events in streams.values() for e in events])
    found = []
    for kit_id, vehicle_id in kits:
        events = streams.get(("kit", kit_id), [])
        seal, pending = _relied_seal(events, invalidated, starts[kit_id])
        if seal is None or pending:
            continue
        found.append(("kit", kit_id, vehicle_id, _qualifying(seal), events[-1]))
    return found


def _cabinet_candidates(organization_id, vehicles, now):
    starts = {}
    for chunk in _chunks(vehicles, STREAM_LOOKUP):
        starts.update(compartment_designation_starts(organization_id, chunk, now))
    slots = sorted(starts)
    streams = _streams(organization_id, "vehicle_id", {v for v, _s in slots}, kit__isnull=True)
    invalidated = invalidated_batches([e for events in streams.values() for e in events])
    found = []
    for vehicle_id, slot_id in slots:
        events = streams.get(("slot", vehicle_id, slot_id), [])
        seal, pending = _relied_seal(events, invalidated, starts[(vehicle_id, slot_id)])
        if seal is None or pending:
            continue
        found.append(("slot", slot_id, vehicle_id, _qualifying(seal), events[-1]))
    return found


def _found(organization_id, program, vehicles, now, *, lock):
    if program.subject == "KIT_DEFINITION":
        return _kit_candidates(
            organization_id, str(program.kit_definition_id), vehicles, now, lock=lock
        )
    return _cabinet_candidates(organization_id, vehicles, now)


def candidates_for(organization_id, program, now, *, lock=False):
    """[(subject, id, vehicle id, weight days, stream tip)] for the program now, ordered by
    (subject, vehicle id, id). Raises CommandRefused past MAX_AUDIT_CANDIDATES.

    With lock, only the vehicles (and kits) of the candidates are locked, in id order, and the
    candidates are read again under those locks; a subject that became a candidate on another
    vehicle meanwhile waits for the next run."""
    vehicles = _eligible_vehicles(organization_id)
    found = _found(organization_id, program, vehicles, now, lock=False)
    if lock:
        held = sorted({vehicle_id for _s, _i, vehicle_id, _q, _t in found})
        for chunk in _chunks(held):
            list(
                Vehicle.objects.select_for_update()
                .filter(organization_id=organization_id, pk__in=chunk)
                .order_by("id")
                .values_list("id", flat=True)
            )
        vehicles = _eligible_vehicles(organization_id, only=held)
        found = _found(organization_id, program, vehicles, now, lock=True)
    exempt = exempt_keys(active_exemptions(organization_id, now))
    result = []
    for subject, subject_id, vehicle_id, sealed_at, tip in found:
        key = ("kit", subject_id) if subject == "kit" else ("slot", vehicle_id, subject_id)
        if key in exempt:
            continue
        weight = weight_days(sealed_at, now)
        if program.min_days is not None and weight < program.min_days:
            continue
        result.append((subject, subject_id, vehicle_id, weight, tip))
    if len(result) > MAX_AUDIT_CANDIDATES:
        raise CommandRefused(
            "KIT_AUDIT_TOO_MANY", f"more than {MAX_AUDIT_CANDIDATES} audit candidates"
        )
    result.sort(key=lambda c: (c[0], c[2], c[1]))
    return result


def due(program, found):
    """Whether this run's candidates give the program anything to select."""
    if program.mode == "PERIODIC":
        return any(weight >= program.period_days for _s, _i, _v, weight, _t in found)
    return bool(found)


def _payload(program_id, vehicle_id, kit_id, slot_id):
    values = {"program_id": str(program_id), "vehicle_id": str(vehicle_id)}
    if kit_id is not None:
        values["kit_id"] = str(kit_id)
    else:
        values["slot_id"] = str(slot_id)
    return values


def _select_one(organization_id, program, anchor, now):
    program_id = str(program.program_id)
    index, start, end = program_period(program, anchor, now)
    key = _key(program_id, index)
    correlation = str(uuid4())

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(actor):
        at = timezone.now()
        latest = (
            KitAuditProgram.objects.filter(
                organization_id=organization_id, program_id=program_id, recorded_at__lte=at
            )
            .order_by("-revision")
            .first()
        )
        if latest is None or latest.pk != program.pk or not latest.active:
            raise CommandRefused("KIT_AUDIT_PROGRAM_CHANGED", "the program changed")
        if program_period(program, anchor, at)[0] != index:
            raise CommandRefused("KIT_AUDIT_PERIOD_ENDED", "the period ended")
        found = candidates_for(organization_id, program, at, lock=True)
        if not due(program, found):
            # The pre-check in select_audits saw something to select; it is gone now.
            raise CommandRefused("KIT_AUDIT_NONE_DUE", "nothing to select this period")
        candidates = [
            {"subject": s, "id": i, "vehicle_id": v, "weight_days": w} for s, i, v, w, _t in found
        ]
        tips = {(s, v, i): t for s, i, v, _w, t in found}
        seed = secrets.token_hex(16)
        chosen = choose(
            program.mode,
            candidates,
            period_days=program.period_days,
            seed=seed,
            select_count=program.select_count,
            select_percent=program.select_percent,
        )
        selection_id = new_id()
        events = [(new_id(), c) for c in chosen]

        def apply(receipt, current):
            KitAuditSelection.objects.create(
                id=selection_id,
                organization_id=organization_id,
                program_revision_id=program.pk,
                program_id=program_id,
                period_index=index,
                period_start=start,
                period_end=end,
                seed=seed,
                candidates=candidates,
                selected=[
                    {"subject": c["subject"], "id": c["id"], "vehicle_id": c["vehicle_id"]}
                    for c in chosen
                ],
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
            )
            from cya.live_updates.publish import publish_vehicle_update

            for event_id, chosen_one in events:
                tip = tips[(chosen_one["subject"], chosen_one["vehicle_id"], chosen_one["id"])]
                kit_id = chosen_one["id"] if chosen_one["subject"] == "kit" else None
                slot_id = chosen_one["id"] if chosen_one["subject"] == "slot" else None
                vehicle_id = chosen_one["vehicle_id"]
                SealEvent.objects.create(
                    id=event_id,
                    organization_id=organization_id,
                    vehicle_id=vehicle_id,
                    kit_id=kit_id,
                    compartment_slot_id=slot_id,
                    sequence=tip.sequence + 1,
                    prior_event=tip,
                    event_type="AUDIT_REQUEST",
                    audit_selection_id=selection_id,
                    command=receipt,
                    recorded_at=receipt.recorded_at,
                    actor_user=None,
                    actor_roles_at_time=[],
                )
                publish_vehicle_update(
                    organization_id=organization_id,
                    vehicle_id=vehicle_id,
                    event_id=event_id,
                    kind="seal.changed",
                )
                notify(
                    receipt,
                    event_type=SELECTED_EVENT,
                    source_event_type=SOURCE,
                    source_event_id=event_id,
                    deep_link=f"/inspection/vehicles/{vehicle_id}/seals/",
                    payload=_payload(program_id, vehicle_id, kit_id, slot_id),
                    crew_vehicle_id=vehicle_id,
                )

        values = {
            "selection_id": selection_id,
            "program_id": program_id,
            "program_revision_id": str(program.pk),
            "period_index": index,
            "candidates": len(candidates),
            "selected": len(chosen),
        }
        return Plan(
            response_body={"code": "KIT_AUDIT_SELECTED", **values},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=str(organization_id),
            recorded_at=at,
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=str(organization_id),
        operation_id=_operation(organization_id, SELECT_COMMAND, key),
        command_type=SELECT_COMMAND,
        request_digest=digest({"program_id": program_id, "period_index": index}),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=prepare,
    )


def _still_sealable(organization_id, request, now):
    """(whether the request's subject is sealable now, the vehicle a withdrawal is recorded on,
    or None when none can be)."""
    if request.kit_id is not None:
        kit = KitInstance.objects.filter(
            organization_id=organization_id, pk=request.kit_id, active=True
        ).first()
        if kit is None or kit.vehicle_id is None:
            return True, None  # cannot carry a seal event now; left for a later sweep
        sealable = bool(kit_designation_starts(organization_id, [str(request.kit_id)], now))
        return sealable, str(kit.vehicle_id)
    row = (
        Compartment.objects.filter(
            organization_id=organization_id,
            vehicle_id=request.vehicle_id,
            stable_slot_id=request.compartment_slot_id,
            effective_at__lte=now,
        )
        .order_by("-effective_at", "-revision")
        .first()
    )
    sealable = row is not None and row.sealable and not row.retired
    return sealable, str(request.vehicle_id) if row is not None else None


def _withdraw_one(organization_id, request_id):
    key = _key(request_id)
    correlation = str(uuid4())

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(actor):
        request = SealEvent.objects.get(organization_id=organization_id, pk=request_id)
        at = timezone.now()
        sealable, vehicle_id = _still_sealable(organization_id, request, at)
        if sealable or vehicle_id is None:
            raise CommandRefused("KIT_AUDIT_STILL_SEALABLE", "the subject is still sealable")
        Vehicle.objects.select_for_update().filter(
            organization_id=organization_id, pk=vehicle_id
        ).first()
        if request.kit_id is not None:
            KitInstance.objects.select_for_update().filter(
                organization_id=organization_id, pk=request.kit_id
            ).first()
            events = list(
                SealEvent.objects.filter(
                    organization_id=organization_id, kit_id=request.kit_id
                ).order_by("sequence")[: MAX_EVENTS + 1]
            )
        else:
            events = list(
                SealEvent.objects.filter(
                    organization_id=organization_id,
                    vehicle_id=request.vehicle_id,
                    compartment_slot_id=request.compartment_slot_id,
                    kit__isnull=True,
                ).order_by("sequence")[: MAX_EVENTS + 1]
            )
        if len(events) > MAX_EVENTS:
            raise CommandRefused("KIT_AUDIT_TOO_MANY", "the seal history exceeds its limit")
        _seal, pending = _event_state(events)
        latest_request = next(
            (e for e in reversed(events) if e.event_type == "AUDIT_REQUEST"), None
        )
        if not pending or latest_request is None or latest_request.pk != request.pk:
            raise CommandRefused("KIT_AUDIT_NOT_PENDING", "the audit is no longer outstanding")
        # Re-read under the locks: the designation may have changed back.
        sealable, vehicle_id = _still_sealable(organization_id, request, at)
        if sealable or vehicle_id is None:
            raise CommandRefused("KIT_AUDIT_STILL_SEALABLE", "the subject is still sealable")
        tip = events[-1]
        event_id = new_id()

        def apply(receipt, current):
            SealEvent.objects.create(
                id=event_id,
                organization_id=organization_id,
                vehicle_id=vehicle_id,
                kit_id=request.kit_id,
                compartment_slot_id=request.compartment_slot_id,
                sequence=tip.sequence + 1,
                prior_event=tip,
                event_type="AUDIT_WITHDRAWN",
                audit_request=request,
                reason=WITHDRAWN_REASON,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
            )
            from cya.live_updates.publish import publish_vehicle_update

            publish_vehicle_update(
                organization_id=organization_id,
                vehicle_id=vehicle_id,
                event_id=event_id,
                kind="seal.changed",
            )

        values = {"event_id": event_id, "audit_request_id": str(request.pk)}
        return Plan(
            response_body={"code": "SEAL_AUDIT_WITHDRAWN", **values},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=str(organization_id),
            recorded_at=at,
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=str(organization_id),
        operation_id=_operation(organization_id, WITHDRAW_COMMAND, key),
        command_type=WITHDRAW_COMMAND,
        request_digest=digest({"audit_request_id": str(request_id)}),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=prepare,
    )


def _ending_events():
    """Events that end the outer audit request: a withdrawal, or a fulfilment that is not a
    paper record of an invalidated batch (as _event_state and the seal_event trigger judge)."""
    from cya.paper.models import PaperEntryInvalidationEvent

    invalidated = PaperEntryInvalidationEvent.objects.filter(
        batch_id=OuterRef("paper_entry_batch_id")
    )
    return SealEvent.objects.filter(audit_request_id=OuterRef("pk")).filter(
        Q(event_type="AUDIT_WITHDRAWN")
        | Q(paper_entry_batch_id__isnull=True)
        | ~Exists(invalidated)
    )


def pending_requests(organization_id):
    """Outstanding audit requests (no withdrawal or valid fulfilment names them), oldest first."""
    return (
        SealEvent.objects.filter(organization_id=organization_id, event_type="AUDIT_REQUEST")
        .exclude(Exists(_ending_events()))
        .order_by("recorded_at", "id")
    )


def withdrawable_requests(organization_id, now):
    """Outstanding audit requests whose subject is not sealable now, found in SQL by joining the
    kit's latest designation or the compartment's latest revision (KAUD-4). A kit off every
    vehicle, or inactive, cannot carry a seal event and is left out."""
    designation = KitSealDesignation.objects.filter(
        organization_id=OuterRef("organization_id"),
        kit_id=OuterRef("kit_id"),
        recorded_at__lte=now,
    ).order_by("-sequence")
    revision = Compartment.objects.filter(
        organization_id=OuterRef("organization_id"),
        vehicle_id=OuterRef("vehicle_id"),
        stable_slot_id=OuterRef("compartment_slot_id"),
        effective_at__lte=now,
    ).order_by("-effective_at", "-revision")
    on_vehicle = KitInstance.objects.filter(
        organization_id=OuterRef("organization_id"),
        pk=OuterRef("kit_id"),
        active=True,
        vehicle_id__isnull=False,
    )
    kit_unsealable = Q(kit_id__isnull=False, kit_on_vehicle=True) & (
        Q(kit_sealable_now=False) | Q(kit_sealable_now__isnull=True)
    )
    slot_unsealable = Q(kit_id__isnull=True, slot_sealable_now__isnull=False) & (
        Q(slot_sealable_now=False) | Q(slot_retired_now=True)
    )
    return (
        pending_requests(organization_id)
        .annotate(
            kit_sealable_now=Subquery(designation.values("sealable")[:1]),
            slot_sealable_now=Subquery(revision.values("sealable")[:1]),
            slot_retired_now=Subquery(revision.values("retired")[:1]),
            kit_on_vehicle=Exists(on_vehicle),
        )
        .filter(kit_unsealable | slot_unsealable)
    )


def withdraw_unsealable(organization_id, report, *, dry_run=False):
    """Withdraw each outstanding audit whose subject is no longer sealable (KAUD-4), paging by
    (recorded_at, id) so a refused request never blocks the ones after it."""
    now = timezone.now()
    after = None
    attempted = 0
    while attempted < MAX_SWEEP:
        rows = withdrawable_requests(organization_id, now)
        if after is not None:
            rows = rows.filter(
                Q(recorded_at__gt=after[0]) | Q(recorded_at=after[0], id__gt=after[1])
            )
        page = list(rows.values_list("id", "recorded_at")[:SWEEP_PAGE])
        if not page:
            return
        for request_id, recorded_at in page:
            after = (recorded_at, request_id)
            attempted += 1
            if dry_run:
                report.withdrawn += 1
                continue
            try:
                result = _withdraw_one(organization_id, str(request_id))
            except CommandRefused:
                continue
            except Exception:  # one request never stops the sweep
                logger.exception("KIT_AUDIT_WITHDRAW_FAILED")
                report.errors += 1
                continue
            if result.replayed:
                report.already += 1
            else:
                report.withdrawn += 1
            if attempted >= MAX_SWEEP:
                break
    logger.warning("KIT_AUDIT_SWEEP_LIMIT: the rest wait for the next run")


def select_audits(organization_id, *, now=None, dry_run=False):
    """One pass: select each due program period, then withdraw unsealable audits.

    A failure in one program is logged with a fixed code and counted; the others continue."""
    now = now or timezone.now()
    report = SelectionReport()
    programs = {
        pid: row for pid, row in latest_programs(organization_id, at=now).items() if row.active
    }
    anchors = first_revisions(organization_id, programs)
    keys = {}
    for program_id, row in programs.items():
        index, _start, _end = program_period(row, anchors[program_id].recorded_at, now)
        keys[program_id] = (
            index,
            _operation(organization_id, SELECT_COMMAND, _key(program_id, index)),
        )
    done = {
        str(op)
        for chunk in _chunks([op for _i, op in keys.values()])
        for op in CommandReceipt.objects.filter(
            organization_id=organization_id, operation_id__in=chunk
        ).values_list("operation_id", flat=True)
    }
    current = Q(pk__in=[])
    for program_id, (index, _op) in keys.items():
        current |= Q(program_id=program_id, period_index=index)
    recorded = (
        {
            (str(p), i)
            for p, i in KitAuditSelection.objects.filter(organization_id=organization_id)
            .filter(current)
            .values_list("program_id", "period_index")
        }
        if keys
        else set()
    )
    for program_id, row in programs.items():
        index, operation = keys[program_id]
        if operation in done or (program_id, index) in recorded:
            report.already += 1
            continue
        try:
            found = candidates_for(organization_id, row, now)
            if not due(row, found):
                report.idle += 1
                continue
            if dry_run:
                report.periods.append((program_id, index, len(found)))
                continue
            result = _select_one(organization_id, row, anchors[program_id].recorded_at, now)
        except CommandRefused as refusal:
            logger.warning("KIT_AUDIT_SELECT_REFUSED %s", refusal.reason_code)
            report.errors += 1
            continue
        except Exception:  # one program never stops the others
            logger.exception("KIT_AUDIT_SELECT_FAILED")
            report.errors += 1
            continue
        if result.replayed:
            report.already += 1
        else:
            report.selected += 1
            report.requested += result.body.get("selected", 0)
            report.periods.append((program_id, index, result.body.get("selected", 0)))
    try:
        withdraw_unsealable(organization_id, report, dry_run=dry_run)
    except Exception:
        logger.exception("KIT_AUDIT_WITHDRAW_FAILED")
        report.errors += 1
    return report


def notify_fulfilled(
    receipt, *, event_id, audit_request, vehicle_id, kit_id, slot_id, actor_user_id
):
    """Inside a reseal's transaction: a program's audit was fulfilled (KAUD-9)."""
    program_id = (
        KitAuditSelection.objects.filter(pk=audit_request.audit_selection_id)
        .values_list("program_id", flat=True)
        .first()
    )
    notify(
        receipt,
        event_type=FULFILLED_EVENT,
        source_event_type=SOURCE,
        source_event_id=event_id,
        deep_link=f"/inspection/vehicles/{vehicle_id}/seals/",
        payload=_payload(program_id, vehicle_id, kit_id, slot_id),
        actor_user_id=actor_user_id,
        crew_vehicle_id=vehicle_id,
    )
