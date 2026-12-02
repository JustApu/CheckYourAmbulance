"""Fleet readiness for supervisors (SPEC 14 RPT-5 and RPT-7; issue 17).

One read-only picture per vehicle, now or as of an instant (AC-27): operational status, the
obligations in the standard window (7 days back to 48 hours ahead) with every state kept apart,
inspection progress, the deficiencies being worked with their deadlines, age, dependency and
acknowledgement, and the check suspensions in force. Nothing here writes or decides anything new:
each fact comes from an existing reader, evaluated at the instant. Current obligation reads use
disposable effective evidence; explicit historical reads replay the immutable events.

RPT-7: states are counted separately and never folded into one "compliant" flag. Passed, Failed,
Not Applicable (rule), Carried over (rule), other waivers, Suspended, Exempt (out of service),
supervisor-completed Unable and the open states come from the obligation evaluator; Unable (still
open), Invalidated, Superseded and Completed late come from the underlying check, correction and
determination histories, not from the checklist's one-row-per-item summary.

Bounds (owner decision 2026-11-01: a small fleet first): at most VEHICLE_LIMIT vehicles and
DEFICIENCY_LIMIT deficiencies per vehicle, each with an explicit `truncated` flag. The obligation
evidence of every listed vehicle comes from one page read (current_rows now, or
load_projection_histories for explicit as_of and missing-cache fallback), whose query count does
not depend on the number of vehicles. Past its row bound the page is read vehicle by vehicle,
and a vehicle still past it in parts of its items (issue #347), so nothing is cut and an
accepted configuration is not refused; only one item that alone passes the bound still is.
The status, the bounded deficiency list and the bounded list of
suspensions in force are still read per vehicle (a few queries each); the listed deficiencies'
events, the age rule and the suspension labels are read once for the page, so the query count does
not grow with the number of deficiencies or with the suspension history.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from django.db.models import Exists, OuterRef, Subquery

from cya.attention.readiness_counts import apply_rpt5a
from cya.checklists.models import Item, KitInstance, Vehicle
from cya.checks.state import effective_checks
from cya.conditions.models import ConditionalRule
from cya.deficiencies import deadlines, service
from cya.deficiencies.acknowledgement import acknowledgement_status
from cya.deficiencies.models import CheckSuspension, Deficiency, DeficiencyEvent
from cya.deficiencies.service import DeficiencyError
from cya.deficiencies.transitions import ACTIVE_STATUSES, AWAITING_EXTERNAL_DEPENDENCY
from cya.obligations.current import (
    current_states,
    window_due_span,
    window_item_ids,
    window_kit_keys,
    window_obligation_ids,
)
from cya.obligations.history import replay_checks
from cya.obligations.projections import (
    ProjectionBoundExceeded,
    load_projection_histories,
    load_projection_history,
    read_in_parts,
)
from cya.obligations.requirements import CARRY_OVER
from cya.obligations.state import State, aware, rebuild_vehicle_projection
from cya.operations.status import status_at

# RPT-5a (c), OQ-61: report outputs that contain fleet-readiness counts, as (name, render) pairs
# whose rendered text must include the Missed count. None exists yet; a report that adds the
# readiness counts must be listed here so scenario AC-36 checks it.
REPORT_OUTPUTS = ()

VEHICLE_LIMIT = 25
MAX_EVENTS = 10000  # deficiency events one picture replays; more is refused, never cut
FACT_EVENT_TYPES = (
    *service.DEADLINE_EVENT_TYPES,
    *service.DEPENDENCY_EVENT_TYPES,
    "SEVERITY_CHANGED",
    "ESCALATION_ACKNOWLEDGED",
)
DEFICIENCY_LIMIT = 100  # per vehicle
SUSPENSION_LIMIT = 100  # suspensions in force shown per vehicle
WINDOW_BACK = timedelta(days=7)
WINDOW_AHEAD = timedelta(hours=48)

# RPT-7 categories in display order. Open states are listed after the recorded outcomes.
CATEGORIES = (
    ("PASSED", "Passed"),
    ("FAILED", "Failed"),
    ("NOT_APPLICABLE", "Not Applicable (rule)"),
    ("CARRIED_OVER", "Carried over (rule)"),
    ("WAIVED", "Waived (other rule)"),
    ("SUSPENDED", "Suspended"),
    ("EXEMPT", "Exempt (out of service)"),
    ("UNABLE", "Unable to inspect"),
    ("UNABLE_COMPLETED", "Completed by supervisor — unable to inspect"),
    ("INVALIDATED", "Invalidated"),
    ("SUPERSEDED", "Superseded"),
    ("COMPLETED_LATE", "Completed late"),
    ("OVERDUE", "Overdue"),
    ("MISSED", "Missed"),
    ("DUE", "Due"),
    ("CURRENT", "Current"),
    ("UPCOMING", "Upcoming"),
)
OPEN = (State.CURRENT, State.DUE, State.OVERDUE)


@dataclass
class VehicleReadiness:
    vehicle_id: str
    display_name: str
    active: bool
    status: str
    restrictions: str | None
    counts: dict = field(default_factory=dict)
    progress: dict = field(default_factory=dict)
    deficiencies: list = field(default_factory=list)
    deficiencies_truncated: bool = False
    by_severity: dict = field(default_factory=dict)
    by_status: dict = field(default_factory=dict)
    suspensions: list = field(default_factory=list)
    suspensions_truncated: bool = False


@dataclass
class FleetReadiness:
    as_of: object
    window_start: object
    window_end: object
    vehicles: list
    truncated: bool
    # Each category summed over the listed vehicles (RPT-5a (c): Missed in the fleet totals).
    totals: dict = field(default_factory=dict)


def _carry_over_rules(organization_id, rule_ids):
    """The ids among these conditional rules that are carry-over rules (a waiver's kind)."""
    if not rule_ids:
        return set()
    return {
        str(pk)
        for pk in ConditionalRule.objects.filter(
            organization_id=organization_id, pk__in=rule_ids, rule_type=CARRY_OVER
        ).values_list("pk", flat=True)
    }


def _count_states(states, unable, rule_of, carry):
    counts = dict.fromkeys((key for key, _label in CATEGORIES), 0)
    for state in states:
        if state.state == State.SATISFIED:
            key = {
                "PASSED": "PASSED",
                "FAILED": "FAILED",
                "NOT_APPLICABLE": "NOT_APPLICABLE",
                "SUPERVISOR_COMPLETED": "UNABLE_COMPLETED",
            }[state.outcome]
            counts[key] += 1
            if state.late_seconds > 0:
                counts["COMPLETED_LATE"] += 1
        elif state.state == State.WAIVED:
            counts["CARRIED_OVER" if rule_of.get(state.evidence_id) in carry else "WAIVED"] += 1
        elif state.state in OPEN and state.obligation.id in unable:
            counts["UNABLE"] += 1
            counts[state.state.value] += 1
        else:
            counts[state.state.value] += 1

    satisfied = sum(1 for s in states if s.state == State.SATISFIED)
    owed = satisfied + sum(1 for s in states if s.state in OPEN)
    return counts, {"checked": satisfied, "owed": owed}


def _current_obligations(organization_id, at, facts, collect=None, states=None):
    """RPT-7 counts and progress from current facts; `states` are their states at `at` if known."""
    from cya.obligations.current import evaluate_facts

    if states is None:
        states = [evaluate_facts(f, at) for f in facts]
    if collect is not None:
        collect.extend(states)
    waived = {s.evidence_id for s in states if s.state == State.WAIVED}
    rule_of = {
        d["id"]: d["rule"]["id"]
        for f in facts
        for d in f["determinations"]
        if d["id"] in waived and d["rule"]
    }
    carry = _carry_over_rules(organization_id, set(rule_of.values()))
    unable = {
        c["obligation_id"]
        for f in facts
        for c in f["checks"]
        if c["outcome"] == "UNABLE_TO_INSPECT"
    }
    counts, progress = _count_states(states, unable, rule_of, carry)
    # One chain can satisfy several obligations under an explicit shared rule: count its
    # invalidation/corrections only once across the window, just as historical replay does.
    roots = {root: values for f in facts for root, values in f["roots"].items()}
    counts["INVALIDATED"] += sum(v[0] for v in roots.values())
    counts["SUPERSEDED"] += sum(v[1] for v in roots.values())
    for fact in facts:
        for determination in fact["determinations"]:
            kind = determination["determination_type"]
            if kind in ("INVALIDATED", "SUPERSEDED"):
                counts[kind] += 1
    return counts, progress


def _history_part(vehicle_id, at, history):
    """What one history of a vehicle (all of its window, or some items) adds to its counts.

    (states, waiver rule per determination, Unable obligations, {chain root: (invalidated,
    superseded)}, (invalidated, superseded) determinations). Chains are keyed by root so that a
    chain two parts both link is counted once (issue #347).
    """
    start, end = at - WINDOW_BACK, at + WINDOW_AHEAD
    states = rebuild_vehicle_projection(history, vehicle_id, at, start, end)
    window = {s.obligation.id for s in states}
    waived = {s.evidence_id for s in states if s.state == State.WAIVED}
    rule_of = {d.id: d.rule.id for d in history.determinations if d.id in waived and d.rule}
    linked, _facts = replay_checks(history, at)
    unable = {c.obligation_id for c in linked if c.outcome == "UNABLE_TO_INSPECT"}
    # Invalidated and superseded checks linked to this window's obligations (a whole chain
    # withdrawn, or entries a correction replaced), and withdrawn or replaced determinations.
    root_of = {r.snapshot.id: r.snapshot.root_id for r in history.check_records}
    roots = {
        root_of[link.check_id]
        for link in history.check_links
        if link.obligation_id in window and aware(link.recorded_at) <= at
    }
    chains = {
        chain.root_id: (int(chain.invalidated), len(chain.superseded_ids))
        for chain in effective_checks(
            (r.snapshot for r in history.check_records), history.check_decisions, as_of=at
        )
        if chain.root_id in roots
    }
    invalidated = superseded = 0
    for determination in history.determinations:
        if determination.obligation_id in window and determination.recorded_at <= at:
            if determination.determination_type == "INVALIDATED":
                invalidated += 1
            elif determination.determination_type == "SUPERSEDED":
                superseded += 1
    return states, rule_of, unable, chains, (invalidated, superseded)


def _obligations(organization_id, vehicle_id, at, history, collect=None):
    """RPT-7 counts and inspection progress for one vehicle's window, from its history."""
    return _obligations_in_parts(organization_id, vehicle_id, at, [history], collect)


def _obligations_in_parts(organization_id, vehicle_id, at, histories, collect=None):
    """_obligations over several histories of one vehicle, one per part of its items.

    For a window past the row bound (issue #347): the parts' obligations are disjoint, and a
    check chain is counted once however many parts link it.
    """
    states, rule_of, unable, chains = [], {}, set(), {}
    invalidated = superseded = 0
    for history in histories:
        part = _history_part(vehicle_id, at, history)
        states.extend(part[0])
        rule_of.update(part[1])
        unable |= part[2]
        chains.update(part[3])
        invalidated += part[4][0]
        superseded += part[4][1]
    if collect is not None:
        collect.extend(states)
    carry = _carry_over_rules(organization_id, set(rule_of.values()))
    counts, progress = _count_states(states, unable, rule_of, carry)
    counts["INVALIDATED"] += sum(v[0] for v in chains.values()) + invalidated
    counts["SUPERSEDED"] += sum(v[1] for v in chains.values()) + superseded
    return counts, progress


class _NotCurrent(Exception):
    """The current projection cannot serve a read: the page falls back to the histories."""


def _read(
    organization_id,
    vehicle_ids,
    at,
    current,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """{vehicle id: [(facts, state), ...]} from the current projection, or {vehicle id: history}.

    Raises _NotCurrent when the current projection cannot serve the read, and
    ProjectionBoundExceeded past the row bound. item_ids (kit_keys, due_range) are for one
    vehicle.
    """
    if current:
        found = current_states(
            organization_id,
            vehicle_ids,
            at,
            item_ids=item_ids,
            kit_keys=kit_keys,
            due_range=due_range,
            obligation_ids=obligation_ids,
        )
        if found is None:
            raise _NotCurrent
        return found
    if item_ids is None:
        return load_projection_histories(
            vehicle_ids,
            at,
            organization_id=organization_id,
            start=at - WINDOW_BACK,
            end=at + WINDOW_AHEAD,
        )
    (vehicle_id,) = vehicle_ids
    return {
        vehicle_id: load_projection_history(
            vehicle_id,
            at,
            organization_id=organization_id,
            start=at - WINDOW_BACK,
            end=at + WINDOW_AHEAD,
            item_ids=item_ids,
            kit_keys=kit_keys,
            due_range=due_range,
            obligation_ids=obligation_ids,
        )
    }


def _parts_by_vehicle(organization_id, vehicle_ids, at, current):
    """{vehicle id: [part, ...]}: one page read, or past the row bound smaller reads (#347).

    The page is read in one go (its query count does not grow with the vehicles). If that
    passes the bound, each vehicle is read alone, and a vehicle that still passes it is read in
    parts of its window's items (read_in_parts). Each part is a current read's [(facts, state)]
    or a history.
    """
    try:
        found = _read(organization_id, vehicle_ids, at, current)
        return {v: [found[v]] for v in vehicle_ids}
    except ProjectionBoundExceeded:
        pass
    result = {}
    for vehicle_id in vehicle_ids:
        try:
            result[vehicle_id] = [_read(organization_id, [vehicle_id], at, current)[vehicle_id]]
            continue
        except ProjectionBoundExceeded:
            pass

        def read(part, kit_keys=None, due_range=None, obligation_ids=None, vehicle_id=vehicle_id):
            return _read(
                organization_id,
                [vehicle_id],
                at,
                current,
                item_ids=part,
                kit_keys=kit_keys,
                due_range=due_range,
                obligation_ids=obligation_ids,
            )[vehicle_id]

        def units_of(item_id, vehicle_id=vehicle_id):
            return window_kit_keys(organization_id, vehicle_id, item_id, at)

        def ranges_of(item_id, kit_key, vehicle_id=vehicle_id):
            return window_due_span(organization_id, vehicle_id, item_id, kit_key, at)

        items = window_item_ids(organization_id, vehicle_id, at)

        def ids_of(item_id, kit_key, due_range, vehicle_id=vehicle_id):
            return window_obligation_ids(
                organization_id, vehicle_id, item_id, kit_key, due_range, at
            )

        result[vehicle_id] = list(read_in_parts(read, items, units_of, ranges_of, ids_of))
    return result


def _page_obligations(organization_id, vehicle_ids, at, current):
    """(parts by vehicle, whether they are current reads): the current projection when it serves
    every read, else the immutable histories, as before issue #347."""
    if current:
        try:
            return _parts_by_vehicle(organization_id, vehicle_ids, at, True), True
        except _NotCurrent:
            pass
    return _parts_by_vehicle(organization_id, vehicle_ids, at, False), False


def _active_deficiencies(organization_id, vehicle_id, at):
    """Up to DEFICIENCY_LIMIT + 1 deficiencies of this vehicle being worked at `at` (AC-27).

    The status is the newest event's by then; the extra row only says the list was cut short.
    """
    newest = DeficiencyEvent.objects.filter(
        deficiency_id=OuterRef("pk"), recorded_at__lte=at
    ).order_by("-sequence")
    return list(
        Deficiency.objects.filter(
            organization_id=organization_id, vehicle_id=vehicle_id, recorded_at__lte=at
        )
        .select_related("severity_version")
        .annotate(status_then=Subquery(newest.values("to_status")[:1]))
        .filter(status_then__in=ACTIVE_STATUSES)
        .order_by("recorded_at", "id")[: DEFICIENCY_LIMIT + 1]
    )


def _deficiency_facts(organization_id, rows, at):
    """{deficiency id: facts} for the listed deficiencies, from one bounded read of their events.

    The events are replayed with the same rules the per-deficiency readers use
    (deadlines.deadline_state, service.replay_dependency, acknowledgement_status, the newest
    re-grade), so the dashboard and the deficiency page agree. More than MAX_EVENTS events is
    refused (503), never cut.
    """
    if not rows:
        return {}
    events = list(
        DeficiencyEvent.objects.filter(
            organization_id=organization_id,
            deficiency_id__in=[row.pk for row in rows],
            recorded_at__lte=at,
            event_type__in=FACT_EVENT_TYPES,
        )
        .select_related("severity_version")
        .order_by("deficiency_id", "sequence")[: MAX_EVENTS + 1]
    )
    if len(events) > MAX_EVENTS:
        raise DeficiencyError(
            "CONFIGURATION_UNAVAILABLE", "the deficiency histories are too long", status=503
        )
    by_deficiency = {}
    for event in events:
        by_deficiency.setdefault(str(event.deficiency_id), []).append(event)
    rule = service.age_rule_at(organization_id, at)
    facts = {}
    for row in rows:
        deficiency_id = str(row.pk)
        mine = by_deficiency.get(deficiency_id, [])
        deadline = service.replay_deadlines(
            [e for e in mine if e.event_type in service.DEADLINE_EVENT_TYPES]
        )
        age = deadlines.age_seconds(row.reported_at, at)
        highlight = service.highlight_of(rule, age, deadline["extension_count"])
        record, _history = service.replay_dependency(
            [e for e in mine if e.event_type in service.DEPENDENCY_EVENT_TYPES]
        )
        dependency = record if row.status_then == AWAITING_EXTERNAL_DEPENDENCY else None
        acknowledged = [e for e in mine if e.event_type == "ESCALATION_ACKNOWLEDGED"]
        current = acknowledged[-1] if acknowledged else None
        regrades = [e for e in mine if e.event_type == "SEVERITY_CHANGED"]
        severity = regrades[-1].severity_version if regrades else row.severity_version
        facts[deficiency_id] = {
            "deficiency_id": deficiency_id,
            "summary": row.summary,
            "status": row.status_then,
            "severity": service.severity_level(severity),
            "governing_deadline": deadline["governing_deadline"],
            "overdue": deadlines.is_overdue(deadline["governing_deadline"], row.status_then, at),
            "age_days": age // 86400,
            "age_level": highlight["age_level"],
            "long_running": highlight["long_running"],
            "extension_count": deadline["extension_count"],
            "follow_up_at": dependency["follow_up_at"] if dependency else None,
            "awaiting_dependency": dependency is not None,
            "acknowledged_until": current.acknowledgement_until
            if acknowledgement_status(current, at) == "ACTIVE"
            else None,
        }
    return facts


def _suspensions_in_force(organization_id, vehicle_id, at):
    """Up to SUSPENSION_LIMIT + 1 suspensions of this vehicle in force at `at`, oldest first.

    In force: a START recorded by then with no END answering it by then (an END names its START
    in prior_suspension). The database selects them, so the append-only history is never read
    whole; the extra row only says the list was cut short.
    """
    ended = CheckSuspension.objects.filter(
        prior_suspension_id=OuterRef("pk"), action="END", recorded_at__lte=at
    )
    return list(
        CheckSuspension.objects.filter(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            action="START",
            recorded_at__lte=at,
        )
        .exclude(Exists(ended))
        .order_by("recorded_at", "id")[: SUSPENSION_LIMIT + 1]
    )


def _suspension_rows(organization_id, rows):
    """The shown suspensions with item and kit labels, read once for the page."""
    items = dict(
        Item.objects.filter(
            organization_id=organization_id, pk__in={r.item_id for r in rows}
        ).values_list("pk", "label")
    )
    kits = dict(
        KitInstance.objects.filter(
            organization_id=organization_id,
            pk__in={r.kit_instance_id for r in rows if r.kit_instance_id},
        ).values_list("pk", "label")
    )
    by_vehicle = {}
    for row in rows:
        label = items.get(row.item_id, "Item")
        if row.kit_instance_id:
            label += f" — {kits.get(row.kit_instance_id, 'Kit')}"
        by_vehicle.setdefault(str(row.vehicle_id), []).append(
            {
                "suspension_id": str(row.pk),
                "label": label,
                "deficiency_id": str(row.deficiency_id),
                "started_at": row.recorded_at,
            }
        )
    return by_vehicle


def fleet_readiness(organization_id, *, as_of=None, now):
    """The readiness picture at `as_of` (or `now`); as_of must not be in the future."""
    at = aware(as_of if as_of is not None else now, "as_of")
    if at > now:
        raise ValueError("as_of must not be in the future")
    organization_id = str(organization_id)
    vehicles = Vehicle.objects.filter(organization_id=organization_id)
    if as_of is None:
        # Now: the active fleet. As of an instant: every vehicle, since `active` has no history.
        vehicles = vehicles.filter(active=True)
    listed = list(vehicles.order_by("display_name", "id")[: VEHICLE_LIMIT + 1])
    truncated = len(listed) > VEHICLE_LIMIT
    listed = listed[:VEHICLE_LIMIT]
    listed_rows = {str(v.pk): _active_deficiencies(organization_id, str(v.pk), at) for v in listed}
    shown_rows = [row for rows in listed_rows.values() for row in rows[:DEFICIENCY_LIMIT]]
    facts = _deficiency_facts(organization_id, shown_rows, at)
    in_force = {str(v.pk): _suspensions_in_force(organization_id, str(v.pk), at) for v in listed}
    suspensions = _suspension_rows(
        organization_id, [row for rows in in_force.values() for row in rows[:SUSPENSION_LIMIT]]
    )
    # Now: each row's facts with its state at `at` from the current projection; unchanged rows
    # reuse their evaluated state while it cannot change (issue #278 Part I). As of an instant,
    # or when that projection cannot serve the page: the immutable histories. Past the row
    # bound, smaller reads (issue #347).
    parts, current = _page_obligations(
        organization_id, [str(v.pk) for v in listed], at, as_of is None
    )
    result, visible = [], []
    for vehicle in listed:
        vehicle_id = str(vehicle.pk)
        status = status_at(organization_id, vehicle_id, at)
        states = []
        if current:
            pairs = [pair for part in parts[vehicle_id] for pair in part]
            counts, progress = _current_obligations(
                organization_id,
                at,
                [row_facts for row_facts, _state in pairs],
                states,
                [state for _row_facts, state in pairs],
            )
        else:
            counts, progress = _obligations_in_parts(
                organization_id, vehicle_id, at, parts[vehicle_id], states
            )
        visible.append((states, counts))
        rows = listed_rows[vehicle_id]
        shown = [facts[str(row.pk)] for row in rows[:DEFICIENCY_LIMIT]]
        by_severity, by_status = {}, {}
        for item in shown:
            label = item["severity"]["label"]
            by_severity[label] = by_severity.get(label, 0) + 1
            by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        result.append(
            VehicleReadiness(
                vehicle_id=vehicle_id,
                display_name=vehicle.display_name,
                active=vehicle.active,
                status=status.status if status else "IN_SERVICE",
                restrictions=status.restrictions if status else None,
                counts=counts,
                progress=progress,
                deficiencies=shown,
                deficiencies_truncated=len(rows) > DEFICIENCY_LIMIT,
                by_severity=by_severity,
                by_status=by_status,
                suspensions=suspensions.get(vehicle_id, []),
                suspensions_truncated=len(in_force[vehicle_id]) > SUSPENSION_LIMIT,
            )
        )
    # RPT-5a (issue #80): one page-wide read for the later-satisfaction source, then Overdue
    # and Missed are adjusted in each vehicle's counts (the same dict the picture holds).
    apply_rpt5a(organization_id, at, visible, current=current)
    totals = {code: sum(v.counts[code] for v in result) for code, _label in CATEGORIES}
    return FleetReadiness(at, at - WINDOW_BACK, at + WINDOW_AHEAD, result, truncated, totals)
