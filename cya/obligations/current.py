"""Disposable current evidence for checklist/readiness reads (SPEC 17.4).

Immutable events remain authoritative. Writers call refresh_obligations inside their own
transaction, after domain writes. Projection rows are the final lock group, acquired by
obligation ID, and replay occurs AFTER acquiring them. No vehicle/item/deficiency lock is
acquired here. Under the configured READ COMMITTED isolation a waiting refresh sees the
preceding commit, so concurrent source writers leave a serially reproducible projection.
"""

import json
import sys
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import asdict
from datetime import datetime, timedelta
from functools import lru_cache
from threading import Lock

from django.conf import settings
from django.db import connection
from django.db.models import BooleanField, Exists, ExpressionWrapper, F, Max, Min, OuterRef, Q
from django.utils import timezone

from cya.checks.state import effective_checks
from cya.conditions.models import ObligationDetermination
from cya.obligations.history import replay_checks
from cya.obligations.models import Obligation, ObligationProjection, ObligationSelection
from cya.obligations.projections import (
    MAX_ROWS,
    _activity,
    _bounded,
    _determination,
    _history,
    _obligation,
    _status,
    stored_seal_inspections,
    stored_seal_substitutions,
    stored_suspensions,
)
from cya.obligations.state import (
    ActivityEvidence,
    CheckEvidence,
    DeterminationEvidence,
    ObligationEvidence,
    ProjectionHistory,
    RuleEvidence,
    SealInspectionEvidence,
    SealSubstitutionEvidence,
    StatusEvidence,
    SuspensionEvidence,
    aware,
    evaluate_obligation,
)
from cya.operations.models import VehicleActivityEvent, VehicleStatusEvent

BATCH_SIZE = 250
# Version 2 adds the obligation's pinned late limit (issue #80); version-1 rows need a rebuild.
FACTS_VERSION = 2
DATE_FIELDS = frozenset(
    (
        "recorded_at",
        "early_at",
        "due_at",
        "grace_at",
        "late_limit_at",
        "voided_at",
        "effective_at",
        "ended_at",
        "performed_at",
    )
)


def _json(value):
    # DjangoJSONEncoder rounds datetimes to milliseconds; keep all six digits for boundaries.
    return json.loads(json.dumps(value, default=lambda v: v.isoformat(), sort_keys=True))


@lru_cache(maxsize=65536)
def _instant(text):
    # Datetimes are immutable, so rows that share an instant can share one object (issue #99).
    return datetime.fromisoformat(text)


def _shared(value):
    """The same decoded JSON with equal strings shared, so cached rows hold one copy of each."""
    if isinstance(value, str):
        return sys.intern(value)
    if isinstance(value, dict):
        return {sys.intern(k): _shared(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shared(v) for v in value]
    return value


def _obligation_facts(obligation):
    """The obligation's stored facts; kit_key only when it is a presence unit key (KDEF-12), so
    every other obligation's facts, and so its digest, are unchanged."""
    facts = asdict(obligation)
    for optional in ("kit_key", "mapped_requirement_id"):  # absent when unset: digests unchanged
        if facts.get(optional) is None:
            facts.pop(optional, None)
    return facts


def _check_facts(check):
    """A check's stored facts; performed_at only for a paper check (SPEC 8.0.0), so every live
    check's facts, and so its obligation's digest, are unchanged."""
    facts = asdict(check)
    if facts.get("performed_at") is None:
        facts.pop("performed_at", None)
    return facts


def _seal_facts(substitution):
    """A substitution's or inspection's stored facts; performed_at only for a paper one (SPEC
    8.0.0 and 8.5.0 LATE-7) and voided_at only once its batch is invalidated (INV-8), so every
    live record's facts and digests are unchanged."""
    facts = asdict(substitution)
    for optional in ("performed_at", "voided_at"):
        if facts.get(optional) is None:
            facts.pop(optional, None)
    return facts


def _restore(kind, values):
    values = dict(values)
    for key in DATE_FIELDS & values.keys():
        if values[key] is not None:
            values[key] = _instant(values[key])
    for key in ("rule", "na_rule"):
        if values.get(key) is not None:
            values[key] = _restore(RuleEvidence, values[key])
    return kind(**values)


class CurrentFacts(dict):
    """Stored projection facts as decoded once, with their evidence restored once (issue #99).

    The per-process cache below hands the SAME object to later reads, so treat it as read-only.
    `evidence` holds obligation, checks, determinations, suspensions, statuses, seals and inspections
    evidence objects; statuses stay empty until attach_status_fact gives a copy the status
    applicable to its read. Equality is the plain dict's, so the facts compare as before.
    """

    # instants: the sorted evidence instants the evaluator compares the read instant with,
    # computed once for a cached row by the evaluated-state cache (issue #278 Part I).
    __slots__ = ("evidence", "instants")


def _evidence(facts, statuses=(), activities=()):
    return (
        _restore(ObligationEvidence, facts["obligation"]),
        tuple(_restore(CheckEvidence, r) for r in facts["checks"]),
        tuple(_restore(DeterminationEvidence, r) for r in facts["determinations"]),
        tuple(_restore(SuspensionEvidence, r) for r in facts["suspensions"]),
        statuses,
        tuple(_restore(SealSubstitutionEvidence, r) for r in facts.get("seal_substitutions", ())),
        tuple(_restore(SealInspectionEvidence, r) for r in facts.get("seal_inspections", ())),
        activities,
    )


class _FactsCache:
    """A bounded, least-recently-used map from (obligation id, facts digest) to CurrentFacts.

    The key is the content of the stored row (a SHA-256 of its facts text computed by the
    database), never its refresh time, so a changed row can never be served from here: its new
    content has a new key. Old keys simply age out. Each worker process has its own cache.
    """

    def __init__(self):
        self._entries = OrderedDict()
        self._lock = Lock()

    def lookup(self, keys):
        found = {}
        with self._lock:
            for key in keys:
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                    found[key] = entry
        return found

    def store(self, entries, limit):
        if limit <= 0:
            return
        with self._lock:
            for key, value in entries.items():
                self._entries[key] = value
                self._entries.move_to_end(key)
            while len(self._entries) > limit:
                self._entries.popitem(last=False)

    def clear(self):
        with self._lock:
            self._entries.clear()

    def __len__(self):
        return len(self._entries)


FACTS_CACHE = _FactsCache()
FETCH_BATCH = 2000  # stored facts fetched per query on a cache miss

# Evaluated states of cached rows (issue #278 Part I): {(obligation id, facts digest, applicable
# status event id, applicable activity event id): (state, valid from, valid until)}. The same
# bounded least-recently-used map as the facts cache, sized by CYA_CURRENT_STATES_CACHE_ROWS.
STATES_CACHE = _FactsCache()


def evidence_instants(evidence):
    """Every instant of this evidence that evaluate_obligation compares the read instant with.

    The evaluator reads the instant T only through comparisons with these (E, D and G; check,
    determination, rule, suspension and seal instants; L is added although only the read's own
    Missed rule compares with it). A status or activity event is compared at min(D, T), so its
    own instant matters only through D and through which event applies, which the cache key
    names. The list is deliberately over-inclusive: an extra instant only ends an entry sooner.
    """
    obligation, checks, determinations, suspensions, _statuses, seals, inspections, _a = evidence
    found = {obligation.recorded_at, obligation.early_at, obligation.due_at, obligation.grace_at}
    found.add(obligation.late_limit_at)
    for check in checks:
        found.update((check.recorded_at, check.voided_at))
        if check.na_rule is not None:
            found.update((check.na_rule.recorded_at, check.na_rule.effective_at))
    for determination in determinations:
        found.add(determination.recorded_at)
        if determination.rule is not None:
            found.update((determination.rule.recorded_at, determination.rule.effective_at))
    for suspension in suspensions:
        found.update((suspension.recorded_at, suspension.ended_at))
    for seal in (*seals, *inspections):
        found.add(seal.recorded_at)
    for seal in (*seals, *inspections):
        found.add(getattr(seal, "voided_at", None))
    found.discard(None)
    return tuple(sorted(found))


def state_validity(instants, instant):
    """(valid from, valid until) of a state evaluated at `instant`, or None if it is a boundary.

    Between two consecutive instants every comparison the evaluator makes has the same result,
    so a state evaluated at T holds for every T' with T <= T' < the next instant after T (None:
    no later instant, so it holds from T on). At an instant itself a comparison such as
    T <= G may differ from just after it, so a state evaluated exactly there is not cached.
    """
    index = bisect_right(instants, instant)
    if index and instants[index - 1] == instant:
        return None
    return instant, instants[index] if index < len(instants) else None


def facts_digest():
    """The content identity of a stored facts row: SHA-256 of its text, stored by MariaDB.

    A collision-resistant hash, so a changed row cannot share its old key (PR #116 review). MariaDB
    returns NULL where SHA2 is unavailable; stored_facts then replays those rows and caches none.
    """
    # The stored generated column (migration 0014): MariaDB hashes each row once when it is
    # written, so a read no longer hashes every row in its window (issue #99).
    return F("facts_digest")


def stored_facts(organization_id, digests):
    """({obligation id: CurrentFacts}, changed ids, outdated ids) for {id: expected digest}.

    Cached rows are served by content key; the others are fetched in bounded batches, decoded,
    restored and cached under the digest read with them. A row whose content no longer has the
    expected digest (a refresh committed after the caller read it) is reported as changed and
    not returned; a row of another facts version is reported as outdated and never cached.
    """
    organization_id = str(organization_id)
    # Without a digest there is no content identity: neither serve nor cache such a row, and
    # report it as changed so the caller replays it at T (fail safe, never stale).
    unknown = {str(oid) for oid, digest in digests.items() if not digest}
    keys = {str(oid): (str(oid), digest) for oid, digest in digests.items() if digest}
    limit = settings.CYA_CURRENT_FACTS_CACHE_ROWS
    found = FACTS_CACHE.lookup(keys.values()) if limit > 0 else {}
    result = {oid: found[key] for oid, key in keys.items() if key in found}
    missing = sorted(oid for oid in keys if oid not in result)
    changed, outdated, fresh = set(unknown), set(), {}
    for offset in range(0, len(missing), FETCH_BATCH):
        batch = missing[offset : offset + FETCH_BATCH]
        rows = _bounded(
            ObligationProjection.objects.filter(
                organization_id=organization_id, obligation_id__in=batch
            )
            .annotate(digest=facts_digest())
            .values_list("obligation_id", "facts", "digest")[: len(batch) + 1],
            len(batch),
        )
        seen = set()
        for oid, facts, digest in rows:
            oid = str(oid)
            seen.add(oid)
            if not isinstance(facts, dict) or facts.get("version") != FACTS_VERSION:
                outdated.add(oid)
                continue
            entry = CurrentFacts(_shared(facts))
            entry.evidence = _evidence(entry)
            if not digest:  # no identity for what was fetched: replay it, cache nothing
                changed.add(oid)
                continue
            fresh[(oid, digest)] = entry
            if digest == keys[oid][1]:
                result[oid] = entry
            else:
                changed.add(oid)
        changed.update(oid for oid in batch if oid not in seen)
    FACTS_CACHE.store(fresh, limit)
    return result, changed, outdated


def evaluate_facts(facts, instant):
    """Use the SAME pure evaluator as historical replay, without replaying check chains."""
    if facts.get("version") != FACTS_VERSION:
        raise ValueError("unsupported obligation projection; rebuild required")
    evidence = getattr(facts, "evidence", None)
    if evidence is None:
        evidence = _evidence(
            facts,
            tuple(_restore(StatusEvidence, r) for r in facts.get("statuses", ())),
            tuple(_restore(ActivityEvidence, r) for r in facts.get("activities", ())),
        )
    return _evaluate(evidence, instant)


def _evaluate(evidence, instant):
    obligation, checks, determinations, suspensions, statuses, seals, inspections, activities = (
        evidence
    )
    if not (
        checks or determinations or statuses or suspensions or seals or inspections or activities
    ):
        return evaluate_obligation(obligation, instant)
    return evaluate_obligation(
        obligation,
        instant,
        checks=checks,
        determinations=determinations,
        status_events=statuses,
        suspensions=suspensions,
        seal_substitutions=seals,
        seal_inspections=inspections,
        activity_events=activities,
    )


def selected_ids(organization_id, ids, instant):
    later = ObligationSelection.objects.filter(
        organization_id=organization_id,
        vehicle_id=OuterRef("vehicle_id"),
        item_id=OuterRef("item_id"),
        kit_key=OuterRef("kit_key"),
        due_at=OuterRef("due_at"),
        sequence__gt=OuterRef("sequence"),
        recorded_at__lte=instant,
    )
    return set(
        ObligationSelection.objects.filter(
            organization_id=organization_id,
            selected_obligation_id__in=ids,
            recorded_at__lte=instant,
        )
        .exclude(Exists(later))
        .values_list("selected_obligation_id", flat=True)
    )


def compile_history(history, instant):
    """Reduce source evidence to effective facts; preserve all RPT-7 counting semantics."""
    linked, _ = replay_checks(history, instant)
    by_check = {}
    for check in linked:
        by_check.setdefault(check.obligation_id, []).append(check)
    determinations, suspensions, roots = {}, {}, {}
    for row in history.determinations:
        determinations.setdefault(row.obligation_id, []).append(row)
    for row in history.suspensions:
        suspensions.setdefault(row.obligation_id, []).append(row)
    seals = {}
    for row in history.seal_substitutions:
        if row.recorded_at <= instant:
            seals.setdefault(row.obligation_id, []).append(row)
    inspections = {}
    for row in history.seal_inspections:
        if row.recorded_at <= instant:
            inspections.setdefault(row.obligation_id, []).append(row)
    root_of = {r.snapshot.id: r.snapshot.root_id for r in history.check_records}
    chains = {
        c.root_id: [int(c.invalidated), len(c.superseded_ids)]
        for c in effective_checks(
            (r.snapshot for r in history.check_records), history.check_decisions, as_of=instant
        )
    }
    for link in history.check_links:
        if link.recorded_at <= instant:
            root = root_of[link.check_id]
            roots.setdefault(link.obligation_id, {})[root] = chains[root]
    result = {}
    for obligation in history.obligations:
        status = max(
            (s for s in history.statuses if s.recorded_at <= min(instant, obligation.due_at)),
            key=lambda s: s.sequence,
            default=None,
        )
        result[obligation.id] = _json(
            {
                "version": FACTS_VERSION,
                "obligation": _obligation_facts(obligation),
                "checks": [_check_facts(c) for c in by_check.get(obligation.id, ())],
                "determinations": [asdict(d) for d in determinations.get(obligation.id, ())],
                "statuses": [asdict(status)] if status else [],
                "suspensions": [asdict(s) for s in suspensions.get(obligation.id, ())],
                "roots": roots.get(obligation.id, {}),
            }
        )
        if obligation.id in seals:
            result[obligation.id]["seal_substitutions"] = _json(
                [_seal_facts(s) for s in seals[obligation.id]]
            )
        if obligation.id in inspections:
            result[obligation.id]["seal_inspections"] = _json(
                [_seal_facts(s) for s in inspections[obligation.id]]
            )
    return result


def _source_facts(organization_id, rows, instant):
    """Bounded replay of exactly the affected obligations; no attention/deficiency history."""
    vehicle_id = str(rows[0].vehicle_id)
    obligations = {str(r.pk): _obligation(r) for r in rows}
    ids = tuple(obligations)
    database = _history(
        organization_id,
        {vehicle_id: obligations},
        instant,
        instant,
        MAX_ROWS,
        current_facts=True,
    )[vehicle_id]
    determinations = _bounded(
        ObligationDetermination.objects.filter(
            organization_id=organization_id,
            obligation_id__in=ids,
            recorded_at__lte=instant,
        )
        .select_related("rule")
        .order_by("recorded_at", "id")[: MAX_ROWS + 1]
    )
    history = ProjectionHistory(
        organization_id=organization_id,
        obligations=tuple(obligations.values()),
        determinations=tuple(_determination(d) for d in determinations),
        # Status is joined at read time. Persisting it would make a single status change
        # refresh every future obligation while the command holds the vehicle lock.
        statuses=(),
        suspensions=stored_suspensions(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            obligation_ids=ids,
            as_of=instant,
        ),
        seal_substitutions=stored_seal_substitutions(organization_id, ids, instant),
        seal_inspections=stored_seal_inspections(organization_id, ids, instant),
        **database,
    )
    return compile_history(history, instant)


def refresh_obligations(organization_id, obligation_ids, *, dry_run=False):
    """Compare/rebuild affected rows in the caller's transaction; return differing IDs.

    A dry run locks existing rows but never creates or updates anything. Missing rows and
    retired selections are differences too. The caller must supply organization scope.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("projection refresh requires a transaction")
    organization_id = str(organization_id)
    ids = sorted(set(str(i) for i in obligation_ids if i is not None))
    differences = []
    # Lock the entire requested set in global ID order before replaying any batch. Missing
    # row creation uses the same order, so first-use and rebuild races serialize too.
    cached = {}
    for oid in ids:
        row = (
            ObligationProjection.objects.select_for_update()
            .filter(
                organization_id=organization_id,
                obligation_id=oid,
            )
            .first()
        )
        if row is None and not dry_run:
            source = Obligation.objects.get(organization_id=organization_id, pk=oid)
            ObligationProjection.objects.get_or_create(
                obligation=source,
                defaults={
                    "organization_id": organization_id,
                    "vehicle_id": source.vehicle_id,
                    "due_at": source.due_at,
                    "routine": source.routine,
                    "refreshed_at": timezone.now(),
                },
            )
            row = ObligationProjection.objects.select_for_update().get(
                organization_id=organization_id,
                obligation_id=oid,
            )
        if row is not None:
            cached[oid] = row
    instant = timezone.now()  # after lock waits; never replay with a stale receipt timestamp
    for offset in range(0, len(ids), BATCH_SIZE):
        rows = list(
            Obligation.objects.filter(
                organization_id=organization_id,
                pk__in=ids[offset : offset + BATCH_SIZE],
            )
            .select_related("requirement_version")
            .order_by("vehicle_id", "id")
        )
        by_vehicle = {}
        for row in rows:
            by_vehicle.setdefault(str(row.vehicle_id), []).append(row)
        facts = {}
        for vehicle_rows in by_vehicle.values():
            facts.update(_source_facts(organization_id, vehicle_rows, instant))
        selected = selected_ids(organization_id, [r.pk for r in rows], instant)
        changed = []
        for source in rows:
            expected_selected = not source.routine or source.pk in selected
            row = cached.get(source.pk)
            expected = (
                facts[source.pk],
                expected_selected,
                source.vehicle_id,
                source.due_at,
                source.routine,
            )
            if (
                row is None
                or (row.facts, row.selected, row.vehicle_id, row.due_at, row.routine) != expected
            ):
                differences.append(str(source.pk))
                if not dry_run:
                    row.facts, row.selected, row.vehicle_id, row.due_at, row.routine = expected
                    row.refreshed_at = instant
                    changed.append(row)
        if changed:
            ObligationProjection.objects.bulk_update(
                changed, ("facts", "selected", "vehicle_id", "due_at", "routine", "refreshed_at")
            )
    return differences


def status_timeline(events, convert=_status):
    """Build a searchable, sequence-correct status timeline for current reads/rebuild checks.

    Activity events (SPEC 4.8 CFG-1) use the same timeline with convert=_activity.
    """
    grouped = {}
    for row in events:
        grouped.setdefault(str(row.vehicle_id), []).append(convert(row))
    result = {}
    for vehicle, timeline in grouped.items():
        timeline.sort(key=lambda event: (event.recorded_at, event.sequence))
        # Current reads attach a status to many obligations. Serialize each immutable event
        # once per read instead of repeating the dataclass/JSON conversion per obligation.
        facts_by_event = {event.id: _json(asdict(event)) for event in timeline}
        times, newest_by_sequence = [], []
        newest = None
        for event in timeline:
            times.append(event.recorded_at)
            if newest is None or event.sequence > newest.sequence:
                newest = event
            # The facts and the evidence object of the same event (issue #99).
            newest_by_sequence.append((facts_by_event[newest.id], newest))
        result[vehicle] = (times, newest_by_sequence)
    return result


def _due_at(facts):
    """The obligation's due instant: from restored evidence when cached, else from its facts."""
    evidence = getattr(facts, "evidence", None)
    if evidence is not None:
        return evidence[0].due_at
    return _instant(facts["obligation"]["due_at"])


def activity_timeline(events):
    """The activity timeline of vehicle_activity_event rows (SPEC 4.8 CFG-1)."""
    return status_timeline(events, convert=_activity)


def _at(timelines, vehicle_id, due_at, instant):
    timeline = (timelines or {}).get(str(vehicle_id))
    if timeline:
        times, newest_by_sequence = timeline
        index = bisect_right(times, min(instant, due_at))
        if index:
            fact, event = newest_by_sequence[index - 1]
            return [fact], (event,)
    return [], ()


def attach_status_fact(facts, vehicle_id, due_at, instant, timelines, activity_timelines=None):
    """Return projection facts with the immutable status event applicable to this read.

    The input is never changed. A cached CurrentFacts gives a CurrentFacts copy whose evidence
    carries the same status, so its evaluation restores nothing.
    """
    status_facts, status_events = _at(timelines, vehicle_id, due_at, instant)
    activity_facts, activity_events = _at(activity_timelines, vehicle_id, due_at, instant)
    evidence = getattr(facts, "evidence", None)
    if evidence is None:
        result = dict(facts)
        result["statuses"] = status_facts
        result["activities"] = activity_facts
        return result
    result = CurrentFacts(facts)
    result["statuses"] = status_facts
    result["activities"] = activity_facts
    result.evidence = (*evidence[:4], status_events, *evidence[5:7], activity_events)
    return result


def _scope(instant, include_all_ad_hoc):
    """The current read's window: due T-7 days through T+48 hours, plus every ad hoc order."""
    start, end = instant - timedelta(days=7), instant + timedelta(hours=48)
    scope = Q(due_at__gte=start, due_at__lte=end)
    if include_all_ad_hoc:
        scope |= Q(routine=False)
    return scope


def window_item_ids(organization_id, vehicle_id, instant, *, include_all_ad_hoc=False):
    """The items with source obligations in one vehicle's current window, sorted (issue #347).

    A reader whose whole window passes the row bound splits these items into parts and reads
    each part with current_rows(item_ids=...), whose result for those items is the whole
    read's. One id per item, so far fewer rows than the window's obligations.
    """
    aware(instant)
    return sorted(
        str(item_id)
        for item_id in Obligation.objects.filter(
            _scope(instant, include_all_ad_hoc),
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            recorded_at__lte=instant,
        )
        .order_by()
        .values_list("item_id", flat=True)
        .distinct()
    )


def window_kit_keys(organization_id, vehicle_id, item_id, instant, *, include_all_ad_hoc=False):
    """One item's kit units with source obligations in the vehicle's current window, sorted.

    For an item that alone passes the row bound (issue #347 Part D): its units are read in
    parts, each (item, kit) key's state depending on its own obligations alone.
    """
    aware(instant)
    return sorted(
        str(kit_key)
        for kit_key in Obligation.objects.filter(
            _scope(instant, include_all_ad_hoc),
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            item_id=item_id,
            recorded_at__lte=instant,
        )
        .order_by()
        .values_list("kit_key", flat=True)
        .distinct()
    )


def window_due_span(
    organization_id, vehicle_id, item_id, kit_key, instant, *, include_all_ad_hoc=False
):
    """(first due, just after the last due) of one (item, kit) key in the current window.

    For one key that alone passes the row bound (issue #347 Part D; ad hoc orders have no
    lifetime cap): its obligations are read in halves of this half-open span.
    """
    aware(instant)
    found = Obligation.objects.filter(
        _scope(instant, include_all_ad_hoc),
        organization_id=organization_id,
        vehicle_id=vehicle_id,
        item_id=item_id,
        kit_key=kit_key,
        recorded_at__lte=instant,
    ).aggregate(first=Min("due_at"), last=Max("due_at"))
    return found["first"], found["last"] + timedelta(microseconds=1)


def window_obligation_ids(
    organization_id, vehicle_id, item_id, kit_key, due_range, instant, *, include_all_ad_hoc=False
):
    """The ids of one (item, kit) key's source obligations due in a half-open span, in pages.

    The last level of a read past the row bound (issue #347 Part D): ad hoc orders may share
    one due instant, so a span that cannot be halved is read one page of ids at a time
    (projections.id_pages: a keyset cursor, each page one bounded query). Ids only.
    """
    from cya.obligations.projections import id_pages

    aware(instant)
    return id_pages(
        _due_span(
            Obligation.objects.filter(
                _scope(instant, include_all_ad_hoc),
                organization_id=organization_id,
                vehicle_id=vehicle_id,
                item_id=item_id,
                kit_key=kit_key,
                recorded_at__lte=instant,
            ),
            due_range,
        )
    )


def _due_span(rows, due_range, field="due_at"):
    """Rows due in the half-open (start, end), or all of them when due_range is None."""
    if due_range is None:
        return rows
    start, end = due_range
    return rows.filter(**{f"{field}__gte": start, f"{field}__lt": end})


def _current_read(
    organization_id,
    vehicle_ids,
    instant,
    *,
    include_all_ad_hoc=False,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """The reads behind current_rows and current_states (see current_rows), or None.

    Returns (rows, selected, newer, stored, replayed, status timelines, activity timelines).
    """
    aware(instant)
    if len(vehicle_ids) > 50:
        raise ValueError("current projection accepts at most 50 vehicles")
    scope = _scope(instant, include_all_ad_hoc)
    sources = Obligation.objects.filter(
        scope,
        organization_id=organization_id,
        vehicle_id__in=vehicle_ids,
        recorded_at__lte=instant,
    )
    projections = ObligationProjection.objects.filter(
        scope,
        organization_id=organization_id,
        vehicle_id__in=vehicle_ids,
    )
    if item_ids is not None:
        sources = sources.filter(item_id__in=sorted(item_ids))
        projections = projections.filter(obligation__item_id__in=sorted(item_ids))
    if kit_keys is not None:
        sources = sources.filter(kit_key__in=sorted(kit_keys))
        projections = projections.filter(obligation__kit_key__in=sorted(kit_keys))
    sources, projections = _due_span(sources, due_range), _due_span(projections, due_range)
    if obligation_ids is not None:
        sources = sources.filter(pk__in=sorted(obligation_ids))
        projections = projections.filter(obligation_id__in=sorted(obligation_ids))
    page_limit = MAX_ROWS * max(1, len(vehicle_ids))
    # Limit in SQL before QuerySet iteration, which otherwise buffers every matching row.
    source_rows = _bounded(sources.values_list("pk", "routine")[: page_limit + 1], page_limit)
    # The facts themselves are not read here, only a digest of each row's content: unchanged
    # rows come from the per-process cache, and only the others are fetched (issue #99).
    rows = _bounded(
        projections.annotate(digest=facts_digest())
        # "Refreshed after T" is decided in SQL, and the due instant comes from each row's facts:
        # no datetime is converted per row (issue #99).
        .annotate(newer=ExpressionWrapper(Q(refreshed_at__gt=instant), output_field=BooleanField()))
        .values_list("obligation_id", "vehicle_id", "digest", "newer", "selected")[
            : page_limit + 1
        ],
        page_limit,
    )
    source_ids = {oid for oid, _routine in source_rows}
    if {r[0] for r in rows} != source_ids:
        return None
    newer = {r[0] for r in rows if r[3]}
    # The projection's selected flag is maintained in the same transaction as each
    # selection event. Only re-read the immutable stream when a row refreshed after this
    # request's captured instant could contain a later selection change.
    if newer:
        routine_ids = [oid for oid, routine in source_rows if routine]
        selected = selected_ids(organization_id, routine_ids, instant)
        selected.update(oid for oid, routine in source_rows if not routine)
    else:
        selected = {row[0] for row in rows if row[4]}
    if not selected.issubset(source_ids):
        return None
    stored, changed, outdated = stored_facts(
        organization_id, {r[0]: r[2] for r in rows if r[0] in selected and r[0] not in newer}
    )
    # Rows written by an older facts version (for example before the pinned late limit of
    # issue #80) are treated like a missing cache: the caller replays the immutable events.
    # A reader never rebuilds rows; that remains the writers' and the rebuild command's job.
    if outdated:
        return None
    # A refresh that committed after the digests were read is replayed at T like a newer row.
    newer = newer | {r[0] for r in rows if str(r[0]) in changed}
    # A save can commit between the reader capturing T and loading this table. Replay ONLY
    # those newer rows at T, rather than making a busy vehicle replay its whole nine-day
    # window on every live-update reload. Explicit as_of readers never enter this adapter.
    replayed = {}
    for vehicle in vehicle_ids:
        wanted = sorted(
            r[0] for r in rows if str(r[1]) == vehicle and r[0] in newer and r[0] in selected
        )
        for offset in range(0, len(wanted), BATCH_SIZE):
            sources = list(
                Obligation.objects.filter(
                    organization_id=organization_id,
                    vehicle_id=vehicle,
                    pk__in=wanted[offset : offset + BATCH_SIZE],
                )
                .select_related("requirement_version")
                .order_by("id")
            )
            replayed.update(_source_facts(str(organization_id), sources, instant))
    statuses = _bounded(
        VehicleStatusEvent.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=vehicle_ids,
            recorded_at__lte=instant,
        ).order_by("vehicle_id", "recorded_at", "sequence")[: page_limit + 1],
        page_limit,
    )
    timelines = status_timeline(statuses)
    activities = _bounded(
        VehicleActivityEvent.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=vehicle_ids,
            recorded_at__lte=instant,
        ).order_by("vehicle_id", "recorded_at", "sequence")[: page_limit + 1],
        page_limit,
    )
    activity_timelines = activity_timeline(activities)
    return rows, selected, newer, stored, replayed, timelines, activity_timelines


def current_rows(
    organization_id,
    vehicle_ids,
    instant,
    *,
    include_all_ad_hoc=False,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """Read current facts, or return None for a missing, partially selected or outdated cache.

    Comparing all in-scope source IDs protects first deployment/recovery from a partial
    cache. Selection flags are transactional projection facts; the immutable selection stream
    is re-read only when a row refreshed after the captured instant may be newer than it.
    Rows refreshed after the captured instant are replayed individually at that instant.
    Historical requests never call this function. No cache population occurs in a reader.

    With item_ids, both the source and the projection reads are limited to those items'
    obligations, so a one-row checklist read does not load the vehicle's whole window
    (issue #278 Part H). Every check above then holds per item: the result is the full
    read's rows for those items. Only the row bound sees fewer rows.
    """
    vehicle_ids = [str(v) for v in vehicle_ids]
    read = _current_read(
        organization_id,
        vehicle_ids,
        instant,
        include_all_ad_hoc=include_all_ad_hoc,
        item_ids=item_ids,
        kit_keys=kit_keys,
        due_range=due_range,
        obligation_ids=obligation_ids,
    )
    if read is None:
        return None
    rows, selected, newer, stored, replayed, timelines, activity_timelines = read
    result = {v: [] for v in vehicle_ids}
    for oid, vehicle, _digest, _newer, _selected in rows:
        if oid not in selected:
            continue
        facts = replayed[oid] if oid in newer else stored[str(oid)]
        result[str(vehicle)].append(
            attach_status_fact(
                facts, vehicle, _due_at(facts), instant, timelines, activity_timelines
            )
        )
    for found in result.values():
        _bounded(found)
    return result


def current_states(
    organization_id,
    vehicle_ids,
    instant,
    *,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """{vehicle id: [(facts, state at instant), ...]} for the window, or None like current_rows.

    The rows, their order and every fallback are current_rows' own; each state equals
    evaluate_facts of the row current_rows returns. For readers that need the evaluated states
    (the readiness picture, issue #278 Part I). A row served from stored facts is evaluated at
    most once while its state cannot change: its state is cached under the row's content digest
    and the status and activity events that apply to it, until the next instant of its evidence
    (state_validity). The facts given back are the stored ones, without the read's status and
    activity attached; replayed rows are evaluated as current_rows would give them, and are
    never cached. With item_ids, only those items' rows, as for current_rows (issue #347).
    """
    vehicle_ids = [str(v) for v in vehicle_ids]
    read = _current_read(
        organization_id,
        vehicle_ids,
        instant,
        item_ids=item_ids,
        kit_keys=kit_keys,
        due_range=due_range,
        obligation_ids=obligation_ids,
    )
    if read is None:
        return None
    rows, selected, newer, stored, replayed, timelines, activity_timelines = read
    limit = settings.CYA_CURRENT_STATES_CACHE_ROWS
    wanted = []
    for oid, vehicle, digest, _newer, _selected in rows:
        if oid not in selected:
            continue
        if oid in newer:
            facts = attach_status_fact(
                replayed[oid],
                vehicle,
                _due_at(replayed[oid]),
                instant,
                timelines,
                activity_timelines,
            )
            wanted.append((str(vehicle), facts, None, None))
            continue
        facts = stored[str(oid)]
        due_at = _due_at(facts)
        _status, statuses = _at(timelines, vehicle, due_at, instant)
        _activity, activities = _at(activity_timelines, vehicle, due_at, instant)
        key = (
            str(oid),
            digest,
            statuses[0].id if statuses else None,
            activities[0].id if activities else None,
        )
        wanted.append((str(vehicle), facts, key, (statuses, activities)))
    found = STATES_CACHE.lookup(w[2] for w in wanted if w[2] is not None) if limit > 0 else {}
    result, fresh = {v: [] for v in vehicle_ids}, {}
    for vehicle, facts, key, events in wanted:
        if key is None:
            result[vehicle].append((facts, evaluate_facts(facts, instant)))
            continue
        entry = found.get(key)
        if entry is not None:
            state, valid_from, valid_until = entry
            if valid_from <= instant and (valid_until is None or instant < valid_until):
                result[vehicle].append((facts, state))
                continue
        evidence = facts.evidence
        state = _evaluate((*evidence[:4], events[0], *evidence[5:7], events[1]), instant)
        result[vehicle].append((facts, state))
        instants = getattr(facts, "instants", None)
        if instants is None:
            instants = facts.instants = evidence_instants(evidence)
        validity = state_validity(instants, instant)
        if validity is not None:
            fresh[key] = (state, *validity)
    STATES_CACHE.store(fresh, limit)
    for states in result.values():
        _bounded(states)
    return result
