"""Bounded, organization-scoped ORM adapter for immutable obligation projections."""

import uuid
from datetime import UTC, timedelta
from functools import lru_cache
from itertools import islice

from django.db import connection
from django.db.models import F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Least

from cya.checklists.models import Vehicle
from cya.checks.models import (
    CheckEvent,
    CheckObligationLink,
    CheckRecord,
    DeterminationCheck,
)
from cya.checks.state import CheckDecision, CheckSnapshot
from cya.conditions.models import ObligationDetermination
from cya.deficiencies.models import (
    CheckSuspension,
    Deficiency,
    DeficiencyAffectedItem,
    DeficiencyEvent,
)
from cya.deficiencies.place_units import affected_unit, with_place
from cya.kits.models import VehicleKitRequirement
from cya.kits.presence import line_unit_key, line_unit_keys
from cya.obligations.history import (
    RecordedCheck,
    RecordedDeficiency,
    RecordedDeficiencyEvent,
    RecordedLink,
    RecordedSupport,
)
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.state import (
    NO_KIT,
    ActivityEvidence,
    CheckEvidence,
    DeterminationEvidence,
    ObligationEvidence,
    ProjectionHistory,
    RuleEvidence,
    SealInspectionEvidence,
    SealSubstitutionEvidence,
    SelectionEvidence,
    StatusEvidence,
    SuspensionEvidence,
    aware,
    rebuild_vehicle_projection,
)
from cya.operations.models import VehicleActivityEvent, VehicleStatusEvent
from cya.seals.models import SealInspectionObligation, SealSubstitutionObligation

MAX_ROWS = 10000
MAX_PAGE_VEHICLES = 50  # vehicles one batch read accepts (issue #33)
MAX_INTERVAL = timedelta(days=31)
LATEST_SPAN = timedelta(days=2)  # the first window of the attention search (issue #63)


class ProjectionBoundExceeded(ValueError):
    """One read found more rows than its bound (issue #347).

    A ValueError, so every existing handler still answers as before; readers that can split
    their work (the checklist reads its items in parts) catch this type alone, never another
    ValueError.
    """


def _bounded(rows, limit=None):
    limit = MAX_ROWS if limit is None else limit  # read at call time, so tests can lower it
    result = tuple(islice(iter(rows), limit + 1))
    if len(result) > limit:
        raise ProjectionBoundExceeded(
            "projection evidence exceeds 10000 rows; narrow the due interval"
        )
    return result


def read_in_parts(read, items, units_of=None, ranges_of=None, ids_of=None):
    """read(items, kit_keys, due_range, obligation_ids) for parts of `items`, halving any part
    that passes the row bound (issue #347).

    For readers whose result is combined per obligation: each obligation's state depends on its
    own evidence (issue #278), so the caller combines the parts (the best state per key, or
    counts). The levels, each tried when the one before cannot split further:
    - a set of items;
    - one item's kit units, listed by units_of(item);
    - one (item, kit) key's due-time span, a half-open (start, end) given by
      ranges_of(item, kit_key), halved (ad hoc orders accumulate without a lifetime cap);
    - the obligations of one key in a span that cannot be halved (orders may share one due
      instant): ids_of(item, kit_key, span) yields their ids in pages (id_pages), each read
      on its own and halved within the page while a part passes the bound.
    The parts are disjoint and together cover `items`. Only one obligation that alone passes
    the bound is still refused.
    """
    pending = [(list(items), None, None, None)]
    while pending:
        part, units, span, ids = pending.pop()
        try:
            result = read(
                frozenset(part),
                None if units is None else frozenset(units),
                span,
                None if ids is None else frozenset(ids),
            )
        except ProjectionBoundExceeded:
            if len(part) > 1:
                half = len(part) // 2
                pending.extend(((part[half:], None, None, None), (part[:half], None, None, None)))
                continue
            if units is None and units_of is not None:
                found = list(units_of(part[0]))
                if len(found) > 1:
                    pending.append((part, found, None, None))
                    continue
                units = found
            if units is not None and len(units) > 1:
                half = len(units) // 2
                pending.extend(((part, units[half:], None, None), (part, units[:half], None, None)))
                continue
            if units and ranges_of is not None and ids is None:
                if span is None:
                    span = ranges_of(part[0], units[0])
                start, end = span
                middle = start + (end - start) / 2
                if start < middle < end:
                    pending.extend(
                        (
                            (part, units, (middle, end), None),
                            (part, units, (start, middle), None),
                        )
                    )
                    continue
                if ids_of is not None:
                    # One page of ids at a time (a keyset cursor, id_pages), never all of them.
                    for page in ids_of(part[0], units[0], span):
                        yield from _read_ids(read, part, units, span, page)
                    continue
            raise
        yield result


def _read_ids(read, part, units, span, page):
    """read() for one page of obligation ids, halving it while a part passes the bound."""
    pending = [list(page)]
    while pending:
        ids = pending.pop()
        try:
            result = read(frozenset(part), frozenset(units), span, frozenset(ids))
        except ProjectionBoundExceeded:
            if len(ids) < 2:
                raise
            half = len(ids) // 2
            pending.extend((ids[half:], ids[:half]))
            continue
        yield result


ID_PAGE = 1000  # obligation ids one page of the last split level names (issue #347)


def id_pages(rows, page=None):
    """The ids of `rows` in pages of at most ID_PAGE, by a keyset cursor on the primary key.

    Each page is one bounded query, so discovering the ids of a very large set never reads
    them all at once, and each page's pk__in filter stays small (issue #347 Part D).
    """
    page = ID_PAGE if page is None else page
    last = None
    while True:
        query = rows.order_by("pk")
        if last is not None:
            query = query.filter(pk__gt=last)
        found = [str(pk) for pk in query.values_list("pk", flat=True)[:page]]
        if not found:
            return
        yield found
        last = found[-1]


def stored_seal_substitutions(organization_id, obligation_ids, instant, *, limit=None):
    """Read attributed substitution links known at an instant, refusing excess rows."""
    limit = MAX_ROWS if limit is None else limit
    ids = tuple(obligation_ids)
    if not ids:
        return ()
    from cya.paper.models import PaperEntryInvalidationEvent

    # SPEC 8.0.0 INV-8: a substitution is void from the invalidation, if known by T, of its own
    # paper-entry batch or of the batch of the paper reseal it relied on (live or paper).
    def invalidation(batch):
        return Subquery(
            PaperEntryInvalidationEvent.objects.filter(
                batch_id=OuterRef(batch), recorded_at__lte=instant
            ).values("recorded_at")[:1]
        )

    own = invalidation("substitution__paper_entry_batch_id")
    reseal = invalidation("substitution__seal_event__paper_entry_batch_id")
    voided = Least(Coalesce(own, reseal), Coalesce(reseal, own))
    rows = _bounded(
        SealSubstitutionObligation.objects.filter(
            organization_id=organization_id,
            obligation_id__in=ids,
            recorded_at__lte=instant,
        )
        .select_related("substitution")
        .annotate(voided_at=voided)
        .order_by("recorded_at", "id")[: limit + 1],
        limit,
    )
    return tuple(
        SealSubstitutionEvidence(
            str(row.substitution_id),
            str(row.organization_id),
            str(row.obligation_id),
            row.recorded_at,
            row.late_eligible,
            row.substitution.performed_at,
            row.voided_at,
        )
        for row in rows
    )


def stored_seal_inspections(organization_id, obligation_ids, instant, *, limit=None):
    """Read inspected-item obligation links without fabricating individual checks."""
    limit = MAX_ROWS if limit is None else limit
    ids = tuple(obligation_ids)
    if not ids:
        return ()
    from cya.paper.models import PaperEntryInvalidationEvent

    # SPEC 8.0.0 INV-8: a paper reseal's inspection is void from its batch's invalidation.
    voided = PaperEntryInvalidationEvent.objects.filter(
        batch_id=OuterRef("inspection_item__inspection__reseal__paper_entry_batch_id"),
        recorded_at__lte=instant,
    ).values("recorded_at")[:1]
    rows = _bounded(
        SealInspectionObligation.objects.filter(
            organization_id=organization_id, obligation_id__in=ids, recorded_at__lte=instant
        )
        .select_related("inspection_item__inspection__reseal")
        .annotate(voided_at=Subquery(voided))
        .order_by("recorded_at", "id")[: limit + 1],
        limit,
    )
    return tuple(
        SealInspectionEvidence(
            str(row.inspection_item_id),
            str(row.organization_id),
            str(row.obligation_id),
            row.recorded_at,
            row.inspection_item.outcome,
            row.late_eligible,
            row.inspection_item.inspection.reseal.performed_at,
            row.voided_at,
        )
        for row in rows
    )


def _per_vehicle(split):
    """Refuse a page whose rows for any one vehicle exceed MAX_ROWS (the per-vehicle bound)."""
    for found in split.values():
        _bounded(found)
    return split


def _bounds(instant, start, end):
    aware(instant)
    start = instant - timedelta(days=7) if start is None else aware(start, "start")
    end = instant + timedelta(hours=48) if end is None else aware(end, "end")
    if not timedelta(0) <= end - start <= MAX_INTERVAL:
        raise ValueError("due interval must be ordered and at most 31 days")
    return start, end


def _mapped_requirements(rows):
    """{obligation id: requirement id} for pre-cutover NO_KIT obligations whose pinned row is mapped.

    Several obligations (due instants) pin the same item row, so the row's requirement is read once
    per row and given to each of them.
    """
    from cya.checklists.models import ItemRequirementMap

    pinned = {
        str(r.pk): str(r.requirement_version.item_def_id)
        for r in rows
        if r.kit_key == NO_KIT and r.requirement_version.item_def_id
    }
    if not pinned:
        return {}
    by_def = {
        str(item_def): str(requirement)
        for item_def, requirement in ItemRequirementMap.objects.filter(
            item_def_id__in=sorted(set(pinned.values())), requirement__isnull=False
        ).values_list("item_def_id", "requirement_id")
    }
    return {pk: by_def[item_def] for pk, item_def in pinned.items() if item_def in by_def}


def _obligation(row, mapped=None):
    version = row.requirement_version
    return ObligationEvidence(
        str(row.pk),
        str(row.organization_id),
        str(row.vehicle_id),
        str(row.item_id),
        str(version.pk),
        str(version.publication_id),
        str(version.schedule_rule_id) if version.schedule_rule_id else None,
        str(version.conditional_rule_id) if version.conditional_rule_id else None,
        row.recorded_at,
        row.early_at,
        row.due_at,
        row.grace_at,
        row.routine,
        str(row.kit_instance_id) if row.kit_instance_id else None,
        row.explanation,
        str(row.actor_user_id) if row.actor_user_id else None,
        str(row.command_id),
        late_limit_at=row.late_limit_at,
        # Only a presence unit key is carried; a kit or NO_KIT follows from kit_instance_id.
        kit_key=None if row.kit_key in (NO_KIT, str(row.kit_instance_id)) else row.kit_key,
        mapped_requirement_id=(mapped or {}).get(str(row.pk)),
    )


def _selection(row):
    return SelectionEvidence(
        str(row.vehicle_id),
        str(row.item_id),
        row.due_at,
        row.sequence,
        row.recorded_at,
        str(row.selected_obligation_id) if row.selected_obligation_id else None,
        row.kit_key,
    )


def _determination(row):
    return DeterminationEvidence(
        str(row.pk),
        str(row.obligation_id),
        row.recorded_at,
        row.determination_type,
        str(row.prior_determination_id) if row.prior_determination_id else None,
        RuleEvidence(str(row.rule_id), row.rule.recorded_at, row.rule.effective_at)
        if row.rule_id
        else None,
        str(row.actor_user_id) if row.actor_user_id else None,
    )


def _status(row):
    return StatusEvidence(
        str(row.pk), str(row.vehicle_id), row.sequence, row.recorded_at, row.status
    )


def _activity(row):
    return ActivityEvidence(
        str(row.pk), str(row.vehicle_id), row.sequence, row.recorded_at, row.active
    )


def requirement_streams(by_key):
    """{item id: [unit keys that are item requirement ids]} among (item, unit) keys.

    Requirement ids are uuid5 (cya.checklists.item_requirements.new_requirement_id), as are kit
    presence line unit keys, so only uuid5 units are looked up, and nothing is read otherwise.
    """
    candidates = {unit for _item, unit in by_key if unit != NO_KIT and uuid.UUID(unit).version == 5}
    if not candidates:
        return {}
    from cya.checklists.models import VehicleItemRequirement

    found = {}
    for pk, item in VehicleItemRequirement.objects.filter(pk__in=candidates).values_list(
        "pk", "item_id"
    ):
        found.setdefault(str(item), []).append(str(pk))
    return found


def stored_suspensions(*, organization_id, vehicle_id, obligation_ids, as_of):
    """Supervisor check suspensions known at as_of for the requested obligations (SPEC 8.9).

    The default suspension adapter. A suspension names an item (and physical kit instance) of the
    vehicle; it covers each routine obligation of that item and instance whose window it can
    touch. Its end is the END row recorded by as_of, so a later closure never changes an earlier
    answer. The evaluator decides whether it is in force at min(T, G). Bounded like every other
    evidence collection: too much evidence raises rather than returning a partial answer.
    """
    wanted = _bounded(
        Obligation.objects.filter(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            routine=True,
            pk__in=obligation_ids,
        )
        .order_by("id")
        .values_list("pk", "item_id", "kit_key", "recorded_at", "grace_at")[: MAX_ROWS + 1]
    )
    by_key = {}
    for pk, item_id, kit_key, recorded_at, grace_at in wanted:
        # kit_key: the kit, NO_KIT, or a kit presence line's unit key (KDEF-12).
        by_key.setdefault((str(item_id), str(kit_key)), []).append((str(pk), recorded_at, grace_at))
    if not by_key:
        return ()
    rows = _bounded(
        CheckSuspension.objects.filter(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            item_id__in={key[0] for key in by_key},
            recorded_at__lte=as_of,
        ).order_by("recorded_at", "id")[: MAX_ROWS + 1]
    )
    ended = {str(r.prior_suspension_id): r.recorded_at for r in rows if r.action == "END"}
    # A suspension of a kit presence line covers that line's obligations only (KDEF-12).
    units = line_unit_keys({r.kit_requirement_id for r in rows if r.kit_requirement_id})
    # A suspension of an item outside a kit (NO_KIT, no line) is per item until deficiencies are
    # per place (issue #256 C3): it covers every item requirement stream of that item too.
    streams = requirement_streams(by_key)
    result = []
    for row in rows:
        if row.action != "START":
            continue
        end = ended.get(str(row.pk))
        key = units[str(row.kit_requirement_id)] if row.kit_requirement_id else row.instance_key
        keys = [key]
        if key == NO_KIT and not row.kit_requirement_id:
            keys += streams.get(str(row.item_id), [])
        covered = [entry for k in keys for entry in by_key.get((str(row.item_id), k), ())]
        for obligation_id, recorded_at, grace_at in covered:
            # In force at some min(T, G) with T at or after the obligation was recorded.
            if row.recorded_at <= grace_at and (end is None or end > min(recorded_at, grace_at)):
                result.append(
                    SuspensionEvidence(
                        obligation_id,
                        row.recorded_at,
                        end,
                        str(row.pk),
                        str(row.deficiency_id),
                    )
                )
    return tuple(result)


def _adapter_evidence(lookup, kind, organization_id, vehicle_id, ids, instant):
    if lookup is None or not ids:
        return ()
    result = _bounded(
        lookup(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            obligation_ids=ids,
            as_of=instant,
        )
    )
    requested = set(ids)
    for row in result:
        if not isinstance(row, kind) or row.obligation_id not in requested:
            raise ValueError("adapter returned unsupported or unrequested evidence")
        if isinstance(row, CheckEvidence) and (
            row.organization_id != organization_id or row.vehicle_id != vehicle_id
        ):
            raise ValueError("check adapter returned evidence outside the requested scope")
    return result


def _key(vehicle_id, item_id, kit_id):
    return (str(vehicle_id), str(item_id), str(kit_id) if kit_id else NO_KIT)


class _Units:
    """Which check keys are kit presence lines (SPEC 2.0.0 KDEF-12), and their line rows.

    A presence check has no kit; it names its kit list line, and every revision's row of that
    line (same vehicle, definition and slot) shares one unit key. A key whose kit_key is neither
    NO_KIT nor a kit instance is such a unit key.
    """

    def __init__(self, keys):
        # Unit keys are uuid5 (cya.kits.presence.line_unit_key); kit ids are uuid4 (new_id). Only
        # a uuid5 key can be a unit, and it is one only if a real line yields it, so ordinary
        # keys cost no query.
        candidates = {k[2] for k in keys if k[2] != NO_KIT and uuid.UUID(k[2]).version == 5}
        self.units = set()
        self.lines = {}  # unit key -> line ids
        self.unit_of = {}  # line id -> unit key
        if candidates:
            vehicles = {k[0] for k in keys if k[2] in candidates}
            for pk, vehicle, definition, slot in VehicleKitRequirement.objects.filter(
                version__vehicle_id__in=vehicles
            ).values_list(
                "pk", "version__vehicle_id", "definition_id", "compartment__stable_slot_id"
            ):
                unit = line_unit_key(vehicle, definition, slot)
                if unit in candidates:
                    self.units.add(unit)
                    self.lines.setdefault(unit, []).append(str(pk))
                    self.unit_of[str(pk)] = unit
        # SPEC 6.0.0 CHK-11: an item requirement's stream is keyed by its id, a uuid5 like a line's
        # unit key (cya.checklists.item_requirements.new_requirement_id) and never a kit's uuid4,
        # so only a uuid5 key that is not a line can be one, and ordinary keys cost no query.
        others = candidates - self.units
        self.requirements = set()
        self.versions = {}  # requirement id -> its version ids
        if others:
            from cya.checklists.models import VehicleItemRequirementVersion

            for pk, requirement in VehicleItemRequirementVersion.objects.filter(
                requirement_id__in=others
            ).values_list("pk", "requirement_id"):
                self.requirements.add(str(requirement))
                self.versions.setdefault(str(requirement), []).append(str(pk))

    def key(
        self, vehicle_id, item_id, kit_id, kit_requirement_id, item_requirement_version_id=None
    ):
        """A check row's key: its kit, presence line, item requirement, or NO_KIT."""
        if kit_id:
            return _key(vehicle_id, item_id, kit_id)
        if item_requirement_version_id:
            return (
                str(vehicle_id),
                str(item_id),
                requirement_of_version(item_requirement_version_id),
            )
        unit = self.unit_of.get(str(kit_requirement_id)) if kit_requirement_id else None
        return (str(vehicle_id), str(item_id), unit or NO_KIT)


def _exact_keys(keys, units):
    """Rows of exactly these (vehicle, item, kit) keys; each is one range of the check index."""
    condition = Q(pk__in=())
    for vehicle_id, item_id, kit_key in sorted(keys):
        if kit_key in units.units:
            condition |= Q(
                vehicle_id=vehicle_id,
                item_id=item_id,
                kit_requirement_id__in=units.lines.get(kit_key, ()),
            )
            continue
        if kit_key in units.requirements:
            condition |= Q(
                vehicle_id=vehicle_id,
                item_id=item_id,
                item_requirement_version_id__in=units.versions.get(kit_key, ()),
            )
            continue
        condition |= Q(
            vehicle_id=vehicle_id,
            item_id=item_id,
            kit_id=None if kit_key == NO_KIT else kit_key,
            kit_requirement_id=None,
            item_requirement_version_id=None,
        )
    return condition


LOOKUP_CHUNK = 200  # keys per statement, so a page of vehicles is not one enormous statement


def _instant(value):
    """A datetime as the raw cursor must receive it (naive UTC), as the ORM would send it."""
    return connection.ops.adapt_datetimefield_value(value)


def _aware(value):
    """A raw cursor returns naive UTC datetimes; the ORM path returns aware ones."""
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


def _newest_older_by_key(organization_id, keys, lower, units=None):
    """{key: newest recorded_at at or before `lower`} for each (vehicle, item, kit) key with a check.

    Each key's answer is one backward step on the (organization, vehicle, item, kit, time) index:
    ORDER BY recorded_at DESC LIMIT 1 reads one row per key whatever the history, where a MAX over
    the same index would read every row of the key. The statement names check_record once, as a
    correlated lookup over a derived table of the keys. The former form was one UNION ALL arm per
    key, and MariaDB opens a table instance for every reference in a statement: 150 instances per
    checklist read, each large because the table has 27 indexes, which filled the open-table cache
    and held gigabytes (issue #70).
    A key with no check at or before `lower` is absent. Only the time is returned, so rows that
    tie on recorded_at cannot change the answer (the former form's `-id` tie-break selected among
    rows with the same time and returned that same time). Key ids are bound as the hyphenated
    strings the char(36) id columns hold, so the correlated lookup uses the key index.
    Visibility: under READ COMMITTED each statement sees what is committed when it starts, so
    chunks (and the no-kit and kit statements) can see different commits, which the former
    single union could not. A read that overlaps two late commits can therefore return a later
    key's check and miss an earlier key's, a pair no single snapshot holds. The guarantee is per
    key: a key's time comes from exactly one statement, so it is a state that key really had
    during the call, and nothing the callers do relies on a relation between two keys (a check
    belongs to one key; the roots depend only on the evidence, not on how the windows fell).
    The missed key is simply stale, as for any read that overlaps a commit, and the next read
    has it. This does not promise a request-wide snapshot: no read path here does, under the
    mandatory READ COMMITTED (tests: late commits between two chunk statements, with and
    without earlier history).
    """
    units = units if units is not None else _Units(keys)
    table = CheckRecord._meta.db_table
    instant = _instant(lower)
    found = {}
    # A kit presence line's key (KDEF-12) is a few rows per inspection: one indexed lookup each.
    for vehicle_id, item_id, unit in sorted(k for k in keys if k[2] in units.units):
        newest = (
            CheckRecord.objects.filter(
                organization_id=organization_id,
                vehicle_id=vehicle_id,
                item_id=item_id,
                kit_requirement_id__in=units.lines.get(unit, ()),
                recorded_at__lte=lower,
            )
            .order_by("-recorded_at")
            .values_list("recorded_at", flat=True)
            .first()
        )
        if newest is not None:
            found[(vehicle_id, item_id, unit)] = newest
    # An item requirement's key (SPEC 6.0.0 CHK-11), which every item outside a kit has after the
    # cutover: one statement per chunk, as for the plain keys below, instead of one query per key
    # (issue #278 Part G). Each derived row is one (key, version) pair; its lookup is the same
    # backward step the per-key query made, and the key's answer is the newest over its versions.
    group = [
        (key, version)
        for key in sorted(k for k in keys if k[2] in units.requirements)
        for version in sorted(units.versions.get(key[2], ()))
    ]
    for start in range(0, len(group), LOOKUP_CHUNK):
        chunk = group[start : start + LOOKUP_CHUNK]
        sql = (
            "SELECT k.n, (SELECT c.recorded_at FROM "
            + table
            + " c WHERE c.organization_id = %s AND c.vehicle_id = k.vehicle_id"
            + " AND c.item_id = k.item_id AND c.item_requirement_version_id = k.version_id"
            + " AND c.recorded_at <= %s ORDER BY c.recorded_at DESC LIMIT 1) AS recorded_at FROM ("
            + " UNION ALL ".join(
                ["SELECT %s AS n, %s AS vehicle_id, %s AS item_id, %s AS version_id"]
                + ["SELECT %s, %s, %s, %s"] * (len(chunk) - 1)
            )
            + ") k"
        )
        params = [organization_id, instant]
        for n, ((vehicle_id, item_id, _unit), version) in enumerate(chunk):
            params += [n, vehicle_id, item_id, version]
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            for n, newest in cursor.fetchall():
                if newest is None:
                    continue
                key, newest = chunk[n][0], _aware(newest)
                if key not in found or newest > found[key]:
                    found[key] = newest
    special = units.units | units.requirements
    for kitted in (False, True):
        group = sorted(k for k in keys if k[2] not in special and (k[2] != NO_KIT) == kitted)
        for start in range(0, len(group), LOOKUP_CHUNK):
            chunk = group[start : start + LOOKUP_CHUNK]
            width = 3 if kitted else 2
            first = "SELECT %s AS vehicle_id, %s AS item_id" + (", %s AS kit_id" if kitted else "")
            rest = "SELECT %s, %s" + (", %s" if kitted else "")
            kit = (
                "c.kit_id = k.kit_id"
                if kitted
                else "c.kit_id IS NULL AND c.kit_requirement_id IS NULL"
                " AND c.item_requirement_version_id IS NULL"
            )
            sql = (
                "SELECT k.vehicle_id, k.item_id, "
                + ("k.kit_id, " if kitted else "")
                + "(SELECT c.recorded_at FROM "
                + table
                + " c WHERE c.organization_id = %s AND c.vehicle_id = k.vehicle_id"
                + " AND c.item_id = k.item_id AND "
                + kit
                + " AND c.recorded_at <= %s ORDER BY c.recorded_at DESC LIMIT 1) AS recorded_at FROM ("
                + " UNION ALL ".join([first] + [rest] * (len(chunk) - 1))
                + ") k"
            )
            params = [organization_id, instant]
            for vehicle_id, item_id, kit_key in chunk:
                params += [vehicle_id, item_id] + ([kit_key] if kitted else [])
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                for row in cursor.fetchall():
                    newest = row[width]
                    if newest is not None:
                        found[_key(*row[:width], *([] if kitted else [None]))] = _aware(newest)
    return found


def _attention_roots(organization_id, keys, since, instant, limit):
    """Roots of the check chains attention needs at every instant in [since, instant].

    Attention uses each (vehicle, item, kit) key's latest effective check: a chain grows only by
    corrections, so its effective check is its newest row, and attention takes the greatest of
    those over chains not invalidated (attention.state.latest_checks). A history loaded at
    `instant` must replay exactly, without the database, at any earlier instant of its window, so
    this returns every chain with a row in (since, instant], and for each key the chains before
    `since`, newest first, down to and including the first one still valid at `instant` (that
    one is valid at every earlier instant too). The walk back reads (lower, upper] windows and
    jumps to each unresolved key's next older check, so a key's settled history before that
    chain is never read (issue #63). The result depends only on the evidence, never on how the
    windows fell, so a page and a single vehicle agree.

    Chains rank by normalized performance time (SPEC 8.0.0 19.4): a paper chain ranks by its
    performance instant, then its newest server instant and id. A key is resolved by a valid
    chain only once that chain outranks everything not yet read: rows before `lower` were
    recorded, and so performed, no later than `lower`. A recently entered paper chain performed
    long ago therefore keeps the walk going to the older live check that outranks it. For live
    chains the ranking is the old newest-first order, so their reads are unchanged.
    """
    since = min(since, instant)  # never read a check recorded after the instant
    units = _Units(keys)
    recent = _bounded(
        CheckRecord.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=sorted({k[0] for k in keys}),
            item_id__in=sorted({k[1] for k in keys}),
            recorded_at__gt=since,
            recorded_at__lte=instant,
        )
        .order_by("recorded_at", "id")
        .values_list(
            "root_check_id",
            "vehicle_id",
            "item_id",
            "kit_id",
            "kit_requirement_id",
            "item_requirement_version_id",
        )[: limit + 1],
        limit,
    )
    roots = {str(root) for root, *key in recent if units.key(*key) in keys}
    # key -> {root: (rank instant, newest recorded_at, newest id)}, chains before `since`; the
    # rank instant is the chain's performance instant (paper) or its newest recorded_at.
    older_chains = {}
    invalidated = set()
    unresolved = set(keys)
    upper = lower = since
    while unresolved:
        # Each key's own newest older check, from the (organization, vehicle, item, kit, time)
        # index alone. Grouped by the exact key: a kit instance with no checks of its own has
        # nothing older and stops here, never walking a sibling kit's history.
        newest_by_key = _newest_older_by_key(organization_id, unresolved, lower, units)
        older = {key: newest_by_key[key] for key in unresolved if key in newest_by_key}
        unresolved &= set(older)  # a key with nothing older has nothing more to find
        if not unresolved:
            break
        upper, lower = lower, max(older[k] for k in unresolved) - LATEST_SPAN
        window = _bounded(
            # Only the unresolved keys' own rows: a resolved sibling kit or another item can
            # have any amount of settled history inside a wide gap.
            CheckRecord.objects.filter(
                _exact_keys(unresolved, units),
                organization_id=organization_id,
                recorded_at__gt=lower,
                recorded_at__lte=upper,
            )
            .order_by("recorded_at", "id")
            .values_list(
                "pk",
                "root_check_id",
                "vehicle_id",
                "item_id",
                "kit_id",
                "kit_requirement_id",
                "item_requirement_version_id",
                "recorded_at",
                "performed_at",
            )[: limit + 1],
            limit,
        )
        seen = set()
        for pk, root, vehicle_id, item_id, kit_id, line, version, recorded_at, performed in window:
            key = units.key(vehicle_id, item_id, kit_id, line, version)
            if key not in unresolved:
                continue
            by_root = older_chains.setdefault(key, {})
            # A correction repeats its chain's performance instant (cya_checks 0022).
            root, newest = str(root), (performed or recorded_at, recorded_at, str(pk))
            if root not in by_root or newest[1:] > by_root[root][1:]:
                by_root[root] = newest
            seen.add(root)
        if seen:
            invalidated.update(
                str(root)
                for root in _bounded(
                    CheckEvent.objects.filter(
                        organization_id=organization_id,
                        root_check_id__in=sorted(seen),
                        event_type="INVALIDATION",
                        recorded_at__lte=instant,
                    ).values_list("root_check_id", flat=True)[: limit + 1],
                    limit,
                )
            )
        unresolved = {
            k
            for k in unresolved
            if not any(
                rank[0] > lower
                for r, rank in older_chains.get(k, {}).items()
                if r not in invalidated
            )
        }
    for by_root in older_chains.values():
        valid = [rank for r, rank in by_root.items() if r not in invalidated]
        best = max(valid) if valid else None
        # Every chain that outranks the best valid one, and that one: for live chains, the
        # newest chains down to and including the first valid one, as before.
        roots.update(r for r, rank in by_root.items() if best is None or rank >= best)
    return roots


def latest_check_roots(organization_id, keys, instant):
    """Roots of each (vehicle, item, kit) key's chains, newest first, down to its latest check
    still valid at `instant`: what latest effective checks need, without old history (#63)."""
    return _attention_roots(organization_id, set(keys), instant, instant, MAX_ROWS)


def _history(organization_id, obligations, since, instant, limit, *, current_facts=False):
    """{vehicle id: check and deficiency evidence} for the obligations of one or more vehicles.

    Reads only the checks the projection of those obligations needs at `instant` (issue #63):
    the correction chains linked to them, the chains attention needs (_attention_roots), and the
    decisions and determination supports of those. A vehicle's whole check history is never
    read. Deficiencies are read in full, as before: states list resolved ones too.
    `limit` bounds each query; every vehicle's rows are also bounded by MAX_ROWS.
    """
    vehicle_ids = list(obligations)
    owner = {oid: vehicle_id for vehicle_id, by_id in obligations.items() for oid in by_id}
    keys = {
        (str(vehicle_id), str(o.item_id), o.unit_key)
        for vehicle_id, by_id in obligations.items()
        for o in by_id.values()
    }
    links = _per_vehicle(
        _by_vehicle(
            _bounded(
                CheckObligationLink.objects.filter(
                    organization_id=organization_id,
                    obligation_id__in=sorted(owner),
                    check_record__vehicle_id__in=vehicle_ids,
                    recorded_at__lte=instant,
                )
                .annotate(record_vehicle_id=F("check_record__vehicle_id"))
                .order_by("recorded_at", "id")[: limit + 1],
                limit,
            ),
            # The obligation and the check must be on the same vehicle.
            lambda link: (
                owner[str(link.obligation_id)]
                if owner.get(str(link.obligation_id)) == str(link.record_vehicle_id)
                else None
            ),
            vehicle_ids,
        )
    )
    linked = sorted({str(link.check_record_id) for found in links.values() for link in found})
    roots = {
        str(root)
        for root in _bounded(
            CheckRecord.objects.filter(organization_id=organization_id, pk__in=linked).values_list(
                "root_check_id", flat=True
            )[: limit + 1],
            limit,
        )
    }
    if not current_facts:
        roots |= _attention_roots(organization_id, keys, since, instant, limit)
    records = _bounded(
        CheckRecord.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=vehicle_ids,
            root_check_id__in=sorted(roots),
            recorded_at__lte=instant,
        ).order_by("recorded_at", "id")[: limit + 1],
        limit,
    )
    rows = _per_vehicle(_by_vehicle(records, lambda r: str(r.vehicle_id), vehicle_ids))
    root_owner = {str(r.root_check_id): str(r.vehicle_id) for r in records}
    decisions = _per_vehicle(
        _by_vehicle(
            _bounded(
                CheckEvent.objects.filter(
                    organization_id=organization_id,
                    root_check_id__in=sorted(root_owner),
                    recorded_at__lte=instant,
                ).order_by("recorded_at", "id")[: limit + 1],
                limit,
            ),
            lambda e: root_owner.get(str(e.root_check_id)),
            vehicle_ids,
        )
    )
    supports = _per_vehicle(
        _by_vehicle(
            _bounded(
                DeterminationCheck.objects.filter(
                    organization_id=organization_id,
                    determination__obligation_id__in=sorted(owner),
                    recorded_at__lte=instant,
                )
                .annotate(for_obligation_id=F("determination__obligation_id"))
                .order_by("recorded_at", "id")[: limit + 1],
                limit,
            ),
            lambda s: owner.get(str(s.for_obligation_id)),
            vehicle_ids,
        )
    )
    if current_facts:
        return {
            v: _history_fields(rows[v], decisions[v], links[v], supports[v], (), {}, ())
            for v in vehicle_ids
        }
    # Every deficiency of the vehicle by the instant: projection states list each one that
    # applies to their item, resolved ones too. Deficiencies are rare next to checks, so this
    # stays far below the bound for years (issue #63 bounds the check reads).
    header_rows = _bounded(
        with_place(
            Deficiency.objects.filter(
                organization_id=organization_id,
                vehicle_id__in=vehicle_ids,
                recorded_at__lte=instant,
            ),
            instant,
        ).order_by("recorded_at", "id")[: limit + 1],
        limit,
    )
    places = {
        str(d.pk): (str(d.item_id), str(d.place_requirement_id))
        for d in header_rows
        if d.place_requirement_id
    }
    headers = _per_vehicle(_by_vehicle(header_rows, lambda d: str(d.vehicle_id), vehicle_ids))
    deficiency_owner = {str(d.pk): str(d.vehicle_id) for d in header_rows}
    scope = _per_vehicle(
        _by_vehicle(
            _bounded(
                DeficiencyAffectedItem.objects.filter(
                    organization_id=organization_id,
                    deficiency_id__in=sorted(deficiency_owner),
                    recorded_at__lte=instant,
                )
                .annotate(requirement_id=F("item_requirement_version__requirement_id"))
                .order_by("id")[: limit + 1],
                limit,
            ),
            lambda r: deficiency_owner.get(str(r.deficiency_id)),
            vehicle_ids,
        )
    )
    affected = {}
    presence_lines = {}  # deficiency id -> its kit presence line (KDEF-12)
    for found in scope.values():
        for row in found:
            # A row of a place (SPEC 6.0.0 7.5) is kept as (item, requirement) in a unit set.
            unit = affected_unit(
                places.get(str(row.deficiency_id)),
                str(row.item_id),
                row.kit_requirement_id,
                row.requirement_id,
            )
            affected.setdefault(str(row.deficiency_id), set()).add(
                (str(row.item_id), unit) if unit else str(row.item_id)
            )
            if row.kit_requirement_id:
                presence_lines[str(row.deficiency_id)] = str(row.kit_requirement_id)
    line_units = line_unit_keys(set(presence_lines.values()))
    deficiency_units = {pk: line_units[line] for pk, line in presence_lines.items()}
    events = _per_vehicle(
        _by_vehicle(
            _bounded(
                DeficiencyEvent.objects.filter(
                    organization_id=organization_id,
                    deficiency_id__in=sorted(deficiency_owner),
                    recorded_at__lte=instant,
                ).order_by("sequence", "id")[: limit + 1],
                limit,
            ),
            lambda e: deficiency_owner.get(str(e.deficiency_id)),
            vehicle_ids,
        )
    )
    return {
        v: _history_fields(
            rows[v],
            decisions[v],
            links[v],
            supports[v],
            headers[v],
            affected,
            events[v],
            deficiency_units,
        )
        for v in vehicle_ids
    }


def _database_history(organization_id, vehicle_id, obligations, since, instant):
    return _history(organization_id, {vehicle_id: obligations}, since, instant, MAX_ROWS)[
        vehicle_id
    ]


@lru_cache(maxsize=4096)
def requirement_of_version(version_id):
    """The item requirement of a requirement version (append-only, so cacheable)."""
    from cya.checklists.models import VehicleItemRequirementVersion

    return str(
        VehicleItemRequirementVersion.objects.values_list("requirement_id", flat=True).get(
            pk=version_id
        )
    )


def check_unit_key(row, units):
    """A check's stream key: its kit, presence line unit key (KDEF-12), item requirement
    (SPEC 6.0.0 CHK-11), or NO_KIT."""
    if row.kit_id:
        return str(row.kit_id)
    if getattr(row, "kit_requirement_id", None):
        return units[str(row.kit_requirement_id)]
    if getattr(row, "item_requirement_version_id", None):
        return requirement_of_version(str(row.item_requirement_version_id))
    return NO_KIT


def _history_fields(
    rows, decisions, links, supports, headers, items, events, deficiency_units=None
):
    """The check and deficiency evidence of one vehicle, from its database rows.

    deficiency_units maps a deficiency opened for a kit presence line to that line's unit key,
    so it applies to that line's obligations only, never to another line of the definition.
    """
    deficiency_units = deficiency_units or {}
    rows = list(rows)
    units = line_unit_keys({r.kit_requirement_id for r in rows if r.kit_requirement_id})
    return dict(
        check_records=tuple(
            RecordedCheck(
                CheckSnapshot(
                    str(r.pk),
                    str(r.root_check_id),
                    str(r.predecessor_check_id) if r.predecessor_check_id else None,
                    r.recorded_at,
                    r.outcome,
                    r.performed_at,
                ),
                str(r.item_id),
                check_unit_key(r, units),
                str(r.actor_user_id) if r.actor_user_id else None,
                str(r.item_requirement_version_id) if r.item_requirement_version_id else None,
                (
                    requirement_of_version(str(r.item_requirement_version_id))
                    if r.item_requirement_version_id
                    else None
                ),
            )
            for r in rows
        ),
        check_decisions=tuple(
            CheckDecision(
                str(e.root_check_id),
                str(e.selected_check_id),
                e.event_type,
                e.recorded_at,
                str(e.replacement_check_id) if e.replacement_check_id else None,
            )
            for e in decisions
        ),
        check_links=tuple(
            RecordedLink(str(link.check_record_id), str(link.obligation_id), link.recorded_at)
            for link in links
        ),
        check_supports=tuple(
            RecordedSupport(str(s.check_record_id), str(s.determination_id), s.recorded_at)
            for s in supports
        ),
        deficiency_headers=tuple(
            RecordedDeficiency(
                str(d.pk),
                d.recorded_at,
                frozenset(i for i in items.get(str(d.pk), ()) if isinstance(i, str)),
                str(d.kit_id) if d.kit_id else deficiency_units.get(str(d.pk), NO_KIT),
                frozenset(i for i in items.get(str(d.pk), ()) if isinstance(i, tuple)),
            )
            for d in headers
        ),
        deficiency_events=tuple(
            RecordedDeficiencyEvent(
                str(e.pk),
                str(e.deficiency_id),
                e.sequence,
                str(e.predecessor_event_id) if e.predecessor_event_id else None,
                e.recorded_at,
                e.from_status,
                e.to_status,
            )
            for e in events
        ),
    )


def load_projection_history(
    vehicle_id,
    instant_T,
    *,
    organization_id,
    start=None,
    end=None,
    check_lookup=None,
    suspension_lookup=None,
    include_all_ad_hoc=False,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """Read evidence recorded by T. Empty adapters fail closed to unsatisfied, never Pass.

    Supervisor check suspensions are read from storage (stored_suspensions) unless a
    suspension_lookup adapter is supplied in its place.
    No mutable Vehicle.active filter is used: deactivation cannot erase historical answers.
    The caller supplies trusted organization scope and performs request authorization.

    With item_ids, only those items' obligations are read (issue #347): every other read
    follows from the obligations, so the history is the whole one's for those items, and a
    reader past the row bound can read a vehicle in parts. With kit_keys as well, only those
    kit units of the items, and with due_range (a half-open (start, end)) only obligations due
    in it (Part D). The vehicle's status and activity events are read in full either way.
    """
    start, end = _bounds(instant_T, start, end)
    organization_id, vehicle_id = str(organization_id), str(vehicle_id)
    Vehicle.objects.get(pk=vehicle_id, organization_id=organization_id)
    selections = ObligationSelection.objects.filter(
        organization_id=organization_id,
        vehicle_id=vehicle_id,
        due_at__gte=start,
        due_at__lte=end,
        recorded_at__lte=instant_T,
    )
    adhoc_rows = Obligation.objects.filter(
        organization_id=organization_id,
        vehicle_id=vehicle_id,
        routine=False,
        recorded_at__lte=instant_T,
    )
    if item_ids is not None:
        selections = selections.filter(item_id__in=sorted(item_ids))
        adhoc_rows = adhoc_rows.filter(item_id__in=sorted(item_ids))
    if kit_keys is not None:
        selections = selections.filter(kit_key__in=sorted(kit_keys))
        adhoc_rows = adhoc_rows.filter(kit_key__in=sorted(kit_keys))
    if due_range is not None:
        selections = selections.filter(due_at__gte=due_range[0], due_at__lt=due_range[1])
        adhoc_rows = adhoc_rows.filter(due_at__gte=due_range[0], due_at__lt=due_range[1])
    if obligation_ids is not None:
        selections = selections.filter(selected_obligation_id__in=sorted(obligation_ids))
        adhoc_rows = adhoc_rows.filter(pk__in=sorted(obligation_ids))
    events = _bounded(
        selections.select_related("selected_obligation__requirement_version").order_by(
            "sequence", "id"
        )[: MAX_ROWS + 1]
    )
    selected = [e.selected_obligation for e in events if e.selected_obligation_id is not None]
    if not include_all_ad_hoc:
        adhoc_rows = adhoc_rows.filter(due_at__gte=start, due_at__lte=end)
    adhoc = _bounded(
        adhoc_rows.select_related("requirement_version").order_by("id")[: MAX_ROWS + 1]
    )
    mapped = _mapped_requirements(selected + list(adhoc))
    obligations = {str(o.pk): _obligation(o, mapped) for o in selected}
    obligations.update({str(o.pk): _obligation(o, mapped) for o in adhoc})
    _bounded(obligations.values())
    ids = tuple(sorted(obligations))
    determinations = _bounded(
        ObligationDetermination.objects.filter(
            organization_id=organization_id,
            obligation_id__in=ids,
            recorded_at__lte=instant_T,
        )
        .select_related("rule")
        .order_by("recorded_at", "id")[: MAX_ROWS + 1]
    )
    statuses = _bounded(
        VehicleStatusEvent.objects.filter(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            recorded_at__lte=instant_T,
        ).order_by("sequence")[: MAX_ROWS + 1]
    )
    activities = _bounded(
        VehicleActivityEvent.objects.filter(
            organization_id=organization_id,
            vehicle_id=vehicle_id,
            recorded_at__lte=instant_T,
        ).order_by("sequence")[: MAX_ROWS + 1]
    )
    return ProjectionHistory(
        **_database_history(organization_id, vehicle_id, obligations, start, instant_T),
        organization_id=organization_id,
        use_stored_checks=check_lookup is None,
        obligations=tuple(obligations.values()),
        selections=tuple(_selection(e) for e in events),
        determinations=tuple(_determination(d) for d in determinations),
        statuses=tuple(_status(s) for s in statuses),
        activities=tuple(_activity(a) for a in activities),
        seal_substitutions=stored_seal_substitutions(organization_id, ids, instant_T),
        seal_inspections=stored_seal_inspections(organization_id, ids, instant_T),
        checks=(
            ()
            if check_lookup is None
            else _adapter_evidence(
                check_lookup, CheckEvidence, organization_id, vehicle_id, ids, instant_T
            )
        ),
        suspensions=_adapter_evidence(
            stored_suspensions if suspension_lookup is None else suspension_lookup,
            SuspensionEvidence,
            organization_id,
            vehicle_id,
            ids,
            instant_T,
        ),
    )


def _by_vehicle(rows, vehicle_of, vehicle_ids):
    """Split rows into {vehicle id: tuple}, keeping their order; vehicle_of None drops a row.

    A page-wide query ordered like the per-vehicle one yields, for each vehicle, the same rows in
    the same order as that vehicle's own query.
    """
    split = {vehicle_id: [] for vehicle_id in vehicle_ids}
    for row in rows:
        vehicle_id = vehicle_of(row)
        if vehicle_id in split:
            split[vehicle_id].append(row)
    return {vehicle_id: tuple(found) for vehicle_id, found in split.items()}


def _page_suspensions(organization_id, obligations, instant):
    """stored_suspensions for every vehicle of a page, from two queries."""
    vehicle_ids = list(obligations)
    owner = {oid: vehicle_id for vehicle_id, by_id in obligations.items() for oid in by_id}
    result = {vehicle_id: [] for vehicle_id in vehicle_ids}
    if not owner:
        return {vehicle_id: () for vehicle_id in vehicle_ids}
    page = MAX_ROWS * len(vehicle_ids)
    wanted = _bounded(
        Obligation.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=vehicle_ids,
            routine=True,
            pk__in=sorted(owner),
        )
        .order_by("id")
        .values_list(
            "pk", "vehicle_id", "item_id", "kit_instance_id", "kit_key", "recorded_at", "grace_at"
        )[: page + 1],
        page,
    )
    # by_key: (vehicle, item, unit), the unit being the kit instance, else the obligation's stream
    # (an item requirement after the cutover, SPEC 6.0.0 SUS-2). loose: every obligation of an
    # item outside a kit, which a per-item suspension (the all-zero key) covers, as before.
    by_key, loose = {}, {}
    for pk, vehicle_id, item_id, kit_id, kit_key, recorded_at, grace_at in wanted:
        entry = (str(pk), recorded_at, grace_at)
        unit = str(kit_id) if kit_id else str(kit_key)
        by_key.setdefault((str(vehicle_id), str(item_id), unit), []).append(entry)
        if not kit_id:
            loose.setdefault((str(vehicle_id), str(item_id)), []).append(entry)
    if not by_key:
        return {vehicle_id: () for vehicle_id in vehicle_ids}
    rows = _bounded(
        CheckSuspension.objects.filter(
            organization_id=organization_id,
            vehicle_id__in=vehicle_ids,
            item_id__in={key[1] for key in by_key},
            recorded_at__lte=instant,
        ).order_by("recorded_at", "id")[: page + 1],
        page,
    )
    ended = {str(r.prior_suspension_id): r.recorded_at for r in rows if r.action == "END"}
    for row in rows:
        if row.action != "START":
            continue
        end = ended.get(str(row.pk))
        vehicle_id = str(row.vehicle_id)
        covered = (
            loose.get((vehicle_id, str(row.item_id)), ())
            if row.instance_key == NO_KIT
            else by_key.get((vehicle_id, str(row.item_id), row.instance_key), ())
        )
        for obligation_id, recorded_at, grace_at in covered:
            # The same in-force test as stored_suspensions.
            if row.recorded_at <= grace_at and (end is None or end > min(recorded_at, grace_at)):
                result[vehicle_id].append(
                    SuspensionEvidence(
                        obligation_id, row.recorded_at, end, str(row.pk), str(row.deficiency_id)
                    )
                )
    return {vehicle_id: _bounded(found) for vehicle_id, found in result.items()}


def _page_database_history(organization_id, obligations, since, instant):
    """_database_history for every vehicle of a page, from one query per evidence kind."""
    limit = MAX_ROWS * max(1, len(obligations))
    return _history(organization_id, obligations, since, instant, limit)


def load_projection_histories(vehicle_ids, instant_T, *, organization_id, start=None, end=None):
    """load_projection_history for a page of vehicles, in a fixed number of queries (issue #33).

    Each query of the per-vehicle loader runs once for the page (vehicle_id__in, or the page's
    obligation, check and deficiency ids) and its rows are split by vehicle in the same order, so
    each vehicle's ProjectionHistory equals the per-vehicle loader's with its default adapters
    (stored checks and suspensions, ad hoc orders due in the interval). The row bound is per
    vehicle, as for the per-vehicle loader: a page-wide query reads at most MAX_ROWS rows for each
    vehicle of the page, and more than MAX_ROWS rows for any one vehicle is refused, never cut
    (issue #63; before, one bound for the whole page refused pages of large vehicles). At most MAX_PAGE_VEHICLES distinct vehicles; an unknown or
    other organization's vehicle raises Vehicle.DoesNotExist, as the per-vehicle loader does. The
    caller supplies trusted organization scope and performs request authorization.
    """
    start, end = _bounds(instant_T, start, end)
    organization_id = str(organization_id)
    vehicle_ids = tuple(dict.fromkeys(str(v) for v in vehicle_ids))
    if len(vehicle_ids) > MAX_PAGE_VEHICLES:
        raise ValueError(f"a batch read takes at most {MAX_PAGE_VEHICLES} vehicles")
    if not vehicle_ids:
        return {}
    known = Vehicle.objects.filter(organization_id=organization_id, pk__in=vehicle_ids)
    if {str(pk) for pk in known.values_list("pk", flat=True)} != set(vehicle_ids):
        raise Vehicle.DoesNotExist("a requested vehicle does not exist in this organization")
    page = MAX_ROWS * len(vehicle_ids)
    selections = _per_vehicle(
        _by_vehicle(
            _bounded(
                ObligationSelection.objects.filter(
                    organization_id=organization_id,
                    vehicle_id__in=vehicle_ids,
                    due_at__gte=start,
                    due_at__lte=end,
                    recorded_at__lte=instant_T,
                )
                .select_related("selected_obligation__requirement_version")
                .order_by("sequence", "id")[: page + 1],
                page,
            ),
            lambda e: str(e.vehicle_id),
            vehicle_ids,
        )
    )
    adhoc = _per_vehicle(
        _by_vehicle(
            _bounded(
                Obligation.objects.filter(
                    organization_id=organization_id,
                    vehicle_id__in=vehicle_ids,
                    routine=False,
                    recorded_at__lte=instant_T,
                    due_at__gte=start,
                    due_at__lte=end,
                )
                .select_related("requirement_version")
                .order_by("id")[: page + 1],
                page,
            ),
            lambda o: str(o.vehicle_id),
            vehicle_ids,
        )
    )
    obligations = {}
    # The same mapped-requirement evidence as load_projection_history, in one query for the page.
    mapped = _mapped_requirements(
        [
            e.selected_obligation
            for vehicle_id in vehicle_ids
            for e in selections[vehicle_id]
            if e.selected_obligation_id is not None
        ]
        + [o for vehicle_id in vehicle_ids for o in adhoc[vehicle_id]]
    )
    for vehicle_id in vehicle_ids:
        # Built exactly as load_projection_history builds it, so the order matches too.
        by_id = {
            str(e.selected_obligation_id): _obligation(e.selected_obligation, mapped)
            for e in selections[vehicle_id]
            if e.selected_obligation_id is not None
        }
        by_id.update({str(o.pk): _obligation(o, mapped) for o in adhoc[vehicle_id]})
        _bounded(by_id.values())
        obligations[vehicle_id] = by_id
    owner = {oid: vehicle_id for vehicle_id, by_id in obligations.items() for oid in by_id}
    determinations = _per_vehicle(
        _by_vehicle(
            _bounded(
                ObligationDetermination.objects.filter(
                    organization_id=organization_id,
                    obligation_id__in=sorted(owner),
                    recorded_at__lte=instant_T,
                )
                .select_related("rule")
                .order_by("recorded_at", "id")[: page + 1],
                page,
            ),
            lambda d: owner.get(str(d.obligation_id)),
            vehicle_ids,
        )
    )
    statuses = _per_vehicle(
        _by_vehicle(
            _bounded(
                VehicleStatusEvent.objects.filter(
                    organization_id=organization_id,
                    vehicle_id__in=vehicle_ids,
                    recorded_at__lte=instant_T,
                ).order_by("sequence", "id")[: page + 1],
                page,
            ),
            lambda s: str(s.vehicle_id),
            vehicle_ids,
        )
    )
    activities = _per_vehicle(
        _by_vehicle(
            _bounded(
                VehicleActivityEvent.objects.filter(
                    organization_id=organization_id,
                    vehicle_id__in=vehicle_ids,
                    recorded_at__lte=instant_T,
                ).order_by("sequence", "id")[: page + 1],
                page,
            ),
            lambda a: str(a.vehicle_id),
            vehicle_ids,
        )
    )
    database = _page_database_history(organization_id, obligations, start, instant_T)
    suspensions = _page_suspensions(organization_id, obligations, instant_T)
    seal_links = _per_vehicle(
        _by_vehicle(
            stored_seal_substitutions(organization_id, sorted(owner), instant_T, limit=page),
            lambda s: owner.get(s.obligation_id),
            vehicle_ids,
        )
    )
    inspection_links = _per_vehicle(
        _by_vehicle(
            stored_seal_inspections(organization_id, sorted(owner), instant_T, limit=page),
            lambda s: owner.get(s.obligation_id),
            vehicle_ids,
        )
    )
    return {
        vehicle_id: ProjectionHistory(
            **database[vehicle_id],
            organization_id=organization_id,
            use_stored_checks=True,
            obligations=tuple(obligations[vehicle_id].values()),
            selections=tuple(_selection(e) for e in selections[vehicle_id]),
            determinations=tuple(_determination(d) for d in determinations[vehicle_id]),
            statuses=tuple(_status(s) for s in statuses[vehicle_id]),
            activities=tuple(_activity(a) for a in activities[vehicle_id]),
            checks=(),
            suspensions=suspensions[vehicle_id],
            seal_substitutions=tuple(seal_links[vehicle_id]),
            seal_inspections=tuple(inspection_links[vehicle_id]),
        )
        for vehicle_id in vehicle_ids
    }


def get_vehicle_obligations_as_of(
    vehicle_id,
    instant_T,
    *,
    organization_id,
    start=None,
    end=None,
    check_lookup=None,
    suspension_lookup=None,
    include_all_ad_hoc=False,
    item_ids=None,
    kit_keys=None,
    due_range=None,
    obligation_ids=None,
):
    """Derive states at T, using immutable selection/requirement pins and evidence known at T.

    Defaults to due instants T-7 days through T+48 hours. Supply bounds for older history.
    Does not regenerate obligations or evaluate/write fresh carry-over determinations.
    With item_ids (and kit_keys), only those keys' states (see load_projection_history; #347).
    """
    start, end = _bounds(instant_T, start, end)
    history = load_projection_history(
        vehicle_id,
        instant_T,
        organization_id=organization_id,
        start=start,
        end=end,
        check_lookup=check_lookup,
        suspension_lookup=suspension_lookup,
        include_all_ad_hoc=include_all_ad_hoc,
        item_ids=item_ids,
        kit_keys=kit_keys,
        due_range=due_range,
        obligation_ids=obligation_ids,
    )
    return rebuild_vehicle_projection(
        history, str(vehicle_id), instant_T, start, end, include_all_ad_hoc=include_all_ad_hoc
    )
