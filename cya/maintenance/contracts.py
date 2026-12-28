"""Warranties and service contracts (SPEC 19.0.0 §11.8, MCO-1 to MCO-6; issue #813).

One contract may cover vehicles, assets or both. The views below are the only readers of its
tables: every page, list, report, email and file goes through them, so what MCO-6 withholds is
decided once and in one place. A withheld detail is absent from the result; the only trace is
``ContractView.withheld``, which depends on what the contract covers, never on what was found.

Every change holds the agency's row, so grants, subjects and terms cannot change under it, and
names the revision that its page showed.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandDenied, Plan
from cya.core.evidence import MAX_TEXT
from cya.core.expiry_warnings import effective_days
from cya.maintenance.access import has_group
from cya.maintenance.contract_state import (
    ENDED,
    EXPIRED,
    EXPIRING,
    STATES,
    State,
    SubjectEvent,
    Term,
    contract_state,
    in_force,
    needs_both_modules,
    overlap,
    shared_periods,
)
from cya.maintenance.costs import GROUP as COSTS
from cya.maintenance.costs import CostRefused, _number
from cya.maintenance.models import (
    CONTRACT_KINDS,
    COST_LIMIT,
    COST_PLACES,
    FIRST_START,
    LAST_START,
    MAX_PERFORMER,
    MaintenanceContract,
    MaintenanceContractCost,
    MaintenanceContractCoverage,
    MaintenanceContractReason,
    MaintenanceContractSubject,
    MaintenanceContractTerm,
    MaintenanceContractVersion,
)
from cya.maintenance.rules import RuleRefused, _evidence, _revision, _run, _snapshot, _text
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.vendors import hold_vendor, vendor_names
from cya.routing.modules import module_is_subscribed

GROUP = "contracts"
CREATE = "MAINTENANCE_CONTRACT_CREATE"
CHANGE = "MAINTENANCE_CONTRACT_CHANGE"
TERMS = "MAINTENANCE_CONTRACT_TERMS"
COVER = "MAINTENANCE_CONTRACT_COVER"
END = "MAINTENANCE_CONTRACT_END"
MAX_SUBJECTS = 500
SCOPES = {scope.kind: scope for scope in (VEHICLE_SCOPE, ASSET_SCOPE)}


class ContractRefused(RuleRefused):
    """A refusal a page can place: the field it is about."""


# What a reader gets


@dataclass(frozen=True)
class TermView:
    number: int
    revision: int
    start_on: date
    end_on: date | None
    # An unknown cost is None with ``cost_shown``; without it the page says costs are not shown.
    cost: Decimal | None = None
    cost_revision: int = 0
    cost_shown: bool = False


@dataclass(frozen=True)
class SubjectView:
    id: str
    name: str
    added_on: date
    removed_on: date | None = None


@dataclass(frozen=True)
class Section:
    """What one module says about the contract; only for someone with *contracts* in it."""

    subjects: tuple[SubjectView, ...] = ()
    coverage: str = ""
    coverage_revision: int = 0


@dataclass(frozen=True)
class ContractView:
    id: str
    kind: str
    name: str
    number: str
    vendor_id: str
    vendor_name: str
    revision: int
    recorded_at: datetime
    state: State
    terms: tuple[TermView, ...]
    sections: dict[str, Section]
    ended_on: date | None = None
    reason: str | None = None
    withheld: bool = False
    can: frozenset = field(default_factory=frozenset)


@dataclass(frozen=True)
class HistoryEntry:
    at: datetime
    actor_name: str
    what: str
    detail: str = ""
    # The contract's name and kind as they were recorded by then.
    name: str = ""
    kind: str = ""


# Reading


class _Access:
    """What the user holds in each module now; nothing in a module that the agency lacks."""

    def __init__(self, user):
        self.contracts = {kind: has_group(user, s.module, GROUP) for kind, s in SCOPES.items()}
        self.costs = {kind: has_group(user, s.module, COSTS) for kind, s in SCOPES.items()}
        self.has = {kind: module_is_subscribed(s.module) for kind, s in SCOPES.items()}

    def shared(self, periods, effective_from, replaced_at=None, *, costs=False):
        """Whether text or a cost of this interval may be seen by this user (MCO-6)."""
        if not needs_both_modules(periods, effective_from, replaced_at):
            return True
        return all(self.contracts.values()) and (not costs or all(self.costs.values()))


class _Records:
    """The rows of some contracts, read once. Not for use outside this module."""

    TABLES = {
        "versions": MaintenanceContractVersion,
        "terms": MaintenanceContractTerm,
        "costs": MaintenanceContractCost,
        "coverage": MaintenanceContractCoverage,
        "subjects": MaintenanceContractSubject,
    }

    def __init__(self, organization_id, contract_ids, *, at=None):
        for name, model in self.TABLES.items():
            found = defaultdict(list)
            rows = model.objects.filter(
                organization_id=organization_id, contract_id__in=contract_ids
            ).select_related("actor_user")
            for row in rows.order_by("recorded_at", "revision"):
                found[str(row.contract_id)].append(row)
            setattr(self, name, found)
        self.reasons = {
            str(row.version.contract_id): row
            for row in MaintenanceContractReason.objects.filter(
                organization_id=organization_id, version__contract_id__in=contract_ids
            ).select_related("version")
        }
        self.at = at

    def until(self, rows):
        return [row for row in rows if self.at is None or row.recorded_at <= self.at]

    def events(self, contract_id):
        return [
            SubjectEvent(
                row.recorded_at,
                "vehicle" if row.vehicle_id else "asset",
                str(row.vehicle_id or row.asset_id),
                row.event == "ADDED",
            )
            for row in self.subjects[contract_id]
        ]

    def covered(self, contract_id):
        """{kind: ids covered now}."""
        now = {kind: set() for kind in SCOPES}
        for event in self.events(contract_id):
            (now[event.kind].add if event.added else now[event.kind].discard)(event.subject_id)
        return now


def _newest(rows, *names):
    newest = {}
    for row in rows:
        newest[tuple(getattr(row, name) for name in names)] = row
    return newest


def _subject_views(rows, names, zone):
    """The covered times of each subject. One that was removed and added again has two."""
    views, open_ = [], {}
    for row in rows:
        subject_id = str(row.vehicle_id or row.asset_id)
        day = row.recorded_at.astimezone(zone).date()
        if row.event == "ADDED":
            open_[subject_id] = SubjectView(subject_id, names.get(subject_id, ""), day)
        else:
            began = open_.pop(subject_id)
            views.append(SubjectView(subject_id, began.name, began.added_on, day))
    current = sorted(open_.values(), key=lambda view: view.name.casefold())
    return (*current, *sorted(views, key=lambda view: view.removed_on, reverse=True))


def _may_change(access, covered):
    """What everyone sees may be changed with *contracts* wherever the contract has a subject,
    among the modules that the agency has."""
    kinds = [kind for kind in SCOPES if covered[kind] and access.has[kind]]
    return bool(kinds) and all(access.contracts[kind] for kind in kinds)


def _can(access, covered, periods, *, ended):
    can = set()
    common = _may_change(access, covered)
    kinds = [kind for kind in SCOPES if covered[kind]]
    if common and all(access.contracts[kind] and access.costs[kind] for kind in kinds):
        can.add("costs")
    if not ended:
        can |= {"basics", "terms", "end"} if common else set()
        can |= {kind for kind in SCOPES if access.contracts[kind]}
    return frozenset(can)


def _project(records, contract_id, scope, access, names, vendors, zone, today, intervals):
    periods = shared_periods(records.events(contract_id))
    covered = records.covered(contract_id)
    versions = records.until(records.versions[contract_id])
    if not versions:
        return None
    version = versions[-1]
    terms = []
    first = {}
    for row in records.until(records.terms[contract_id]):
        first.setdefault(row.number, row.recorded_at)
    costs = _newest(records.until(records.costs[contract_id]), "number")
    kinds = [kind for kind in SCOPES if covered[kind]]
    holds_costs = all(access.costs[kind] for kind in kinds)
    for (number,), row in sorted(
        _newest(records.until(records.terms[contract_id]), "number").items()
    ):
        if row.removed:
            continue
        cost = costs.get((number,))
        # Whether a cost was ever entered must not show, so a term without one is judged from the
        # day the term was recorded.
        since = cost.recorded_at if cost else first[number]
        replaced = _replaced_at(records.costs[contract_id], cost) if cost else None
        shown = holds_costs and access.shared(periods, since, replaced, costs=True)
        terms.append(
            TermView(
                number,
                row.revision,
                row.start_on,
                row.end_on,
                cost.amount if shown and cost else None,
                cost.revision if shown and cost else 0,
                shown,
            )
        )
    sections = {}
    coverage = _newest(records.until(records.coverage[contract_id]), "subject_kind")
    subjects = records.until(records.subjects[contract_id])
    for kind, one in SCOPES.items():
        if not access.contracts[kind]:
            continue
        own = [row for row in subjects if getattr(row, one.column)]
        text = coverage.get((kind,))
        sections[kind] = Section(
            _subject_views(own, names[kind], zone),
            text.text if text else "",
            text.revision if text else 0,
        )
    reason = records.reasons.get(contract_id) if version.event == "ENDED" else None
    plain = [Term(term.number, term.start_on, term.end_on) for term in terms]
    return ContractView(
        id=contract_id,
        kind=version.kind,
        name=version.name,
        number=version.number,
        vendor_id=str(version.vendor_id),
        vendor_name=vendors.get(str(version.vendor_id), ""),
        revision=version.revision,
        recorded_at=version.recorded_at,
        state=contract_state(plain, today, intervals, ended_on=version.ended_on),
        terms=tuple(terms),
        sections=sections,
        ended_on=version.ended_on,
        reason=reason.reason
        if reason and access.shared(periods, reason.version.recorded_at)
        else None,
        withheld=bool(periods) and not all(access.contracts.values()),
        can=_can(
            access, covered, periods, ended=records.versions[contract_id][-1].event == "ENDED"
        ),
    )


def _replaced_at(rows, row):
    later = [
        other.recorded_at
        for other in rows
        if other.number == row.number and other.revision == row.revision + 1
    ]
    return later[0] if later else None


def _views(user, scope, contract_ids, *, at=None):
    """The contracts among these that this module shows to this user (MCO-6)."""
    access = _Access(user)
    if not access.contracts[scope.kind] or not contract_ids:
        return []
    organization_id = str(user.organization_id)
    records = _Records(organization_id, contract_ids, at=at)
    # A contract appears in a module while it has one of its subjects.
    shown = [one for one in records.versions if records.covered(one)[scope.kind]]
    ids = {kind: set() for kind in SCOPES}
    for contract_id in shown:
        for event in records.events(contract_id):
            ids[event.kind].add(event.subject_id)
    names = {
        kind: {str(row.pk): row.display_name for row in one.subjects(organization_id, ids[kind])}
        if access.contracts[kind] and ids[kind]
        else {}
        for kind, one in SCOPES.items()
    }
    vendors = vendor_names(
        organization_id, {row.vendor_id for one in shown for row in records.versions[one]}
    )
    zone = ZoneInfo(user.organization.station_zone)
    today = timezone.now().astimezone(zone).date()
    intervals = effective_days(organization_id, scope.module.upper())
    found = (
        _project(records, one, scope, access, names, vendors, zone, today, intervals)
        for one in shown
    )
    return [view for view in found if view is not None]


def contract_view(user, scope, contract_id, *, at=None):
    """One contract as this user may see it in this module, or None.

    ``at`` shows what was recorded by then. What is withheld is decided as of today.
    """
    views = _views(user, scope, [str(canonical_id(str(contract_id)))], at=at)
    return views[0] if views else None


_ORDER = {name: position for position, name in enumerate(STATES)}


def _covering(organization_id, scope, subject_id=None):
    rows = scope.only(MaintenanceContractSubject.objects.filter(organization_id=organization_id))
    if subject_id is not None:
        rows = rows.filter(**{scope.column: subject_id})
    return {str(contract_id) for contract_id in rows.values_list("contract_id", flat=True)}


def contract_list(user, scope, *, search="", state="", subject_id="", vendor_id="", ended=False):
    """The module's contracts, the most urgent first. Filters see only what the user may see."""
    words = search.casefold().split()

    def wanted(view):
        section = view.sections[scope.kind]
        text = " ".join(
            [view.name, view.number, view.vendor_name]
            + [part.coverage for part in view.sections.values()]
            + [subject.name for part in view.sections.values() for subject in part.subjects]
        ).casefold()
        return (
            (ended or state == ENDED or view.state.name != ENDED)
            and (not state or view.state.name == state)
            and (not vendor_id or view.vendor_id == vendor_id)
            and (
                not subject_id
                or any(one.id == subject_id and not one.removed_on for one in section.subjects)
            )
            and all(word in text for word in words)
        )

    views = _views(user, scope, _covering(str(user.organization_id), scope))
    return tuple(
        sorted(
            filter(wanted, views),
            key=lambda view: (
                _ORDER[view.state.name],
                view.state.until or date.max,
                view.name.casefold(),
                view.id,
            ),
        )
    )


def contracts_in_force(user, scope, subject_id, day):
    """The contracts in force for this subject on the day of the work (MCO-5).

    A subject counts while the contract covers it, also for work from before it was entered here,
    and after that for the days until it was removed.
    """
    subject_id = str(canonical_id(str(subject_id)))
    views = _views(user, scope, _covering(str(user.organization_id), scope, subject_id))
    return tuple(
        view
        for view in sorted(views, key=lambda view: view.name.casefold())
        if in_force(
            [Term(term.number, term.start_on, term.end_on) for term in view.terms],
            day,
            ended_on=view.ended_on,
        )
        and any(
            one.id == subject_id
            and (one.removed_on is None or one.added_on <= day <= one.removed_on)
            for one in view.sections[scope.kind].subjects
        )
    )


def attention_contracts(user, scope):
    """Expiring and expired contracts, for as long as that lasts (MAL-2)."""
    return tuple(
        view for view in contract_list(user, scope) if view.state.name in (EXPIRING, EXPIRED)
    )


def contract_history(user, scope, contract_id):
    """What was recorded, newest first, without what this user may not see (MCO-4, MCO-6)."""
    contract_id = str(canonical_id(str(contract_id)))
    if not _views(user, scope, [contract_id]):
        return ()
    organization_id = str(user.organization_id)
    access, records = _Access(user), _Records(organization_id, [contract_id])
    periods = shared_periods(records.events(contract_id))
    kinds = [kind for kind, ids in records.covered(contract_id).items() if ids]
    entries = []

    def add(row, what, detail=""):
        at = row.recorded_at
        then = [one for one in records.versions[contract_id] if one.recorded_at <= at][-1]
        entries.append(
            HistoryEntry(at, row.actor_user.display_name, what, detail, then.name, then.kind)
        )

    vendors = vendor_names(
        organization_id, {row.vendor_id for row in records.versions[contract_id]}
    )
    for row in records.versions[contract_id]:
        reason = records.reasons.get(contract_id) if row.event == "ENDED" else None
        if row.event == "ENDED":
            shown = reason and access.shared(periods, row.recorded_at)
            add(row, "Ended", reason.reason if shown else "")
        else:
            parts = (row.name, row.number, vendors.get(str(row.vendor_id), ""))
            add(row, row.event.capitalize(), " · ".join(part for part in parts if part))
    for row in records.terms[contract_id]:
        dates = f"{row.start_on} to {row.end_on or 'no end date'}"
        what = "removed" if row.removed else "added" if row.revision == 1 else "changed"
        add(row, f"Term {row.number} {what}", dates)
    for row in records.costs[contract_id]:
        replaced = _replaced_at(records.costs[contract_id], row)
        if all(access.costs[kind] for kind in kinds) and access.shared(
            periods, row.recorded_at, replaced, costs=True
        ):
            amount = "Unknown" if row.amount is None else f"{row.amount.normalize():f}"
            add(row, f"Cost of term {row.number}", amount)
    for kind, one in SCOPES.items():
        if not access.contracts[kind]:
            continue
        for row in records.coverage[contract_id]:
            if row.subject_kind == kind:
                add(row, f"Coverage of {kind}s", row.text)
        own = [row for row in records.subjects[contract_id] if getattr(row, one.column)]
        found = one.subjects(organization_id, {one.of(row) for row in own}) if own else ()
        names = {str(subject.pk): subject.display_name for subject in found}
        for row in own:
            add(row, f"{kind.capitalize()} {row.event.lower()}", names.get(one.of(row), ""))
    return tuple(sorted(entries, key=lambda entry: entry.at, reverse=True))


# Changing


@dataclass(frozen=True)
class ContractText:
    """What everyone with *contracts* in either module sees; the form says so (MCO-6)."""

    kind: str
    name: str
    vendor_id: str
    number: str = ""


@dataclass(frozen=True)
class TermChange:
    """One term to add (without a number), change or remove. ``cost`` is left alone when KEEP."""

    start_on: date
    end_on: date | None = None
    number: int | None = None
    revision: int = 0
    removed: bool = False
    cost: object = ...
    cost_revision: int = 0


KEEP = ...


@dataclass(frozen=True)
class CoverChange:
    """The subjects to add and remove and the text of one kind. A text of None is left alone."""

    kind: str
    add: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()
    text: str | None = None
    text_revision: int = 0


def _words(value, name, limit, *, required=False):
    try:
        return _text(value, name, limit, required=required)
    except RuleRefused:
        raise ContractRefused("INVALID_CONTRACT", name) from None


def clean_contract(text):
    if not isinstance(text, ContractText) or text.kind not in CONTRACT_KINDS:
        raise ContractRefused("INVALID_CONTRACT", "kind")
    try:
        vendor_id = str(canonical_id(text.vendor_id))
    except (TypeError, ValueError):
        raise ContractRefused("INVALID_CONTRACT", "vendor") from None
    return ContractText(
        text.kind,
        _words(text.name, "name", MAX_PERFORMER, required=True),
        vendor_id,
        _words(text.number, "number", MAX_PERFORMER),
    )


def _day(value, name):
    if type(value) is not date or not FIRST_START <= value <= LAST_START:
        raise ContractRefused("INVALID_CONTRACT", name)
    return value


def clean_terms(changes):
    if not isinstance(changes, tuple) or not changes:
        raise ContractRefused("INVALID_CONTRACT", "terms")
    cleaned = []
    for change in changes:
        if not isinstance(change, TermChange) or type(change.removed) is not bool:
            raise ContractRefused("INVALID_CONTRACT", "terms")
        _day(change.start_on, "start_on")
        if change.end_on is not None and _day(change.end_on, "end_on") < change.start_on:
            raise ContractRefused("TERM_ENDS_FIRST", "end_on")
        _revision(change.revision)
        _revision(change.cost_revision)
        if change.number is None:
            if change.removed or change.revision or change.cost_revision:
                raise ContractRefused("INVALID_CONTRACT", "terms")
        else:
            _revision(change.number)
        cost = change.cost
        if cost is not KEEP:
            try:
                cost = _number(cost, "cost", COST_PLACES, COST_LIMIT)
            except CostRefused:
                raise ContractRefused("INVALID_COST", "cost") from None
        cleaned.append(TermChange(**{**change.__dict__, "cost": cost}))
    numbers = [change.number for change in cleaned if change.number is not None]
    if len(set(numbers)) != len(numbers):
        raise ContractRefused("INVALID_CONTRACT", "terms")
    return tuple(cleaned)


def clean_cover(changes):
    if not isinstance(changes, tuple) or not changes:
        raise ContractRefused("INVALID_CONTRACT", "subjects")
    cleaned = {}
    for change in changes:
        if (
            not isinstance(change, CoverChange)
            or change.kind not in SCOPES
            or change.kind in cleaned
        ):
            raise ContractRefused("INVALID_CONTRACT", "subjects")
        try:
            add = tuple(sorted({str(canonical_id(one)) for one in change.add}))
            remove = tuple(sorted({str(canonical_id(one)) for one in change.remove}))
        except (TypeError, ValueError):
            raise ContractRefused("INVALID_CONTRACT", change.kind) from None
        if set(add) & set(remove) or len(add) > MAX_SUBJECTS:
            raise ContractRefused("INVALID_CONTRACT", change.kind)
        text = change.text
        if text is not None:
            text = _words(text, f"{change.kind}_coverage", MAX_TEXT)
        cleaned[change.kind] = CoverChange(
            change.kind, add, remove, text, _revision(change.text_revision)
        )
    return tuple(cleaned[kind] for kind in SCOPES if kind in cleaned)


def _vendor(organization_id, vendor_id, *, kept=None):
    """Refuse a vendor out of use, unless the contract named it before (MVN-1)."""
    if vendor_id == kept:
        return
    vendor = hold_vendor(organization_id, vendor_id)
    if vendor is None or not vendor["service_vendor"]:
        raise ContractRefused("VENDOR_NOT_FOUND", "vendor")
    if not vendor["active"]:
        raise ContractRefused("VENDOR_INACTIVE", "vendor")


def _command(command_type, scope, request, prepare, context):
    return _run(
        command_type,
        scope.module,
        {"scope": scope.key, **request},
        prepare,
        agency_lock=True,
        context=context,
        group=GROUP,
    )


def _open(organization_id, scope, contract_id, *, costs_only=False):
    """The contract's rows for a change made in this module, or the same refusal as for none."""
    records = _Records(organization_id, [contract_id])
    if not records.versions[contract_id] or not records.covered(contract_id)[scope.kind]:
        raise ContractRefused("CONTRACT_NOT_FOUND")
    if records.versions[contract_id][-1].event == "ENDED" and not costs_only:
        raise ContractRefused("CONTRACT_ENDED")
    return records


def _require_common(actor, records, contract_id):
    access = _Access(actor.user)
    if not _may_change(access, records.covered(contract_id)):
        raise CommandDenied(actor)
    return access


def _require_costs(actor, access, covered):
    """A cost needs both groups in every module the contract is about, also one that is off."""
    kinds = [kind for kind in SCOPES if covered[kind]]
    if not kinds or not all(access.contracts[kind] and access.costs[kind] for kind in kinds):
        raise CommandDenied(actor)


def _plan_cover(actor, access, organization_id, changes, records=None, contract_id=None):
    """(rows to write, what will be covered). Each kind needs *contracts* in its own module."""
    covered = records.covered(contract_id) if records else {kind: set() for kind in SCOPES}
    subjects = records.subjects[contract_id] if records else []
    texts = _newest(records.coverage[contract_id], "subject_kind") if records else {}
    rows = []
    for change in changes:
        scope = SCOPES[change.kind]
        if not access.contracts[change.kind]:
            raise CommandDenied(actor)
        if set(change.add) & covered[change.kind] or set(change.remove) - covered[change.kind]:
            raise ContractRefused("STALE_CONTRACT", change.kind)
        found = scope.hold(organization_id, change.add) if change.add else {}
        if set(found) != set(change.add):
            raise ContractRefused(scope.not_found, change.kind)
        if any(not subject.active for subject in found.values()):
            raise ContractRefused("SUBJECT_INACTIVE", change.kind)
        for event, ids in (("ADDED", change.add), ("REMOVED", change.remove)):
            for subject_id in ids:
                before = sum(scope.of(row) == subject_id for row in subjects)
                rows.append(
                    (
                        MaintenanceContractSubject,
                        {scope.column: subject_id, "event": event, "revision": before + 1},
                    )
                )
        covered[change.kind] = (covered[change.kind] | set(change.add)) - set(change.remove)
        text = texts.get((change.kind,))
        if change.text is not None and change.text != (text.text if text else ""):
            if change.text_revision != (text.revision if text else 0):
                raise ContractRefused("STALE_CONTRACT", f"{change.kind}_coverage")
            rows.append(
                (
                    MaintenanceContractCoverage,
                    {
                        "subject_kind": change.kind,
                        "text": change.text,
                        "revision": change.text_revision + 1,
                    },
                )
            )
    if not any(covered.values()):
        raise ContractRefused("NO_SUBJECT", "subjects")
    # For each module alone: a limit on both would tell how many withheld ones there are.
    if any(len(ids) > MAX_SUBJECTS for ids in covered.values()):
        raise ContractRefused("TOO_MANY_SUBJECTS", "subjects")
    return rows, covered


def _plan_terms(actor, access, covered, changes, records=None, contract_id=None):
    known = _newest(records.terms[contract_id], "number") if records else {}
    costs = _newest(records.costs[contract_id], "number") if records else {}
    ended = bool(records) and records.versions[contract_id][-1].event == "ENDED"
    terms = {number: row for (number,), row in known.items()}
    after = {
        number: Term(number, row.start_on, row.end_on)
        for number, row in terms.items()
        if not row.removed
    }
    rows, following = [], max(terms, default=0)
    for change in changes:
        number = change.number
        if number is None:
            following += 1
            number = following
        elif number not in after or terms[number].revision != change.revision:
            raise ContractRefused("STALE_CONTRACT", "terms")
        wanted = Term(number, change.start_on, change.end_on)
        if change.removed or after.get(number) != wanted:
            if ended:
                raise ContractRefused("CONTRACT_ENDED")
            rows.append(
                (
                    MaintenanceContractTerm,
                    {
                        "number": number,
                        "start_on": change.start_on,
                        "end_on": change.end_on,
                        "removed": change.removed,
                        "revision": change.revision + 1,
                    },
                )
            )
        if change.removed:
            del after[number]
            continue
        after[number] = wanted
        if change.cost is KEEP:
            continue
        # Asked before the amounts are compared, so that nothing can be learned from an answer.
        _require_costs(actor, access, covered)
        cost = costs.get((number,))
        if (cost.revision if cost else 0) != change.cost_revision:
            raise ContractRefused("STALE_CONTRACT", "cost")
        if change.cost != (cost.amount if cost else None):
            rows.append(
                (
                    MaintenanceContractCost,
                    {
                        "number": number,
                        "amount": change.cost,
                        "revision": change.cost_revision + 1,
                    },
                )
            )
    if not after:
        raise ContractRefused("NO_TERM", "terms")
    if overlap(after.values()):
        raise ContractRefused("TERMS_OVERLAP", "terms")
    return rows


def _write(rows, contract_id, receipt, actor):
    for model, values in rows:
        model.objects.create(contract_id=contract_id, **values, **_evidence(receipt, actor))


def _shown(contract_id, **values):
    """An audit snapshot without what MCO-6 withholds: it says that a cost, a reason or a text
    was recorded, and by whom, but not what it says."""
    return _snapshot({"contract_id": contract_id, **values})


def _term_values(rows):
    return {
        "terms": [
            {
                "number": values["number"],
                "start_on": str(values["start_on"]),
                "end_on": values["end_on"] and str(values["end_on"]),
                "removed": values["removed"],
            }
            for model, values in rows
            if model is MaintenanceContractTerm
        ],
        "costs_recorded": any(model is MaintenanceContractCost for model, _values in rows),
    }


def _asked_terms(changes):
    return [
        {
            "number": change.number,
            "revision": change.revision,
            "start_on": str(change.start_on),
            "end_on": change.end_on and str(change.end_on),
            "removed": change.removed,
            "cost": "kept" if change.cost is KEEP else [change.cost and str(change.cost)],
            "cost_revision": change.cost_revision,
        }
        for change in changes
    ]


def _asked_cover(changes):
    return [
        {
            "kind": change.kind,
            "add": list(change.add),
            "remove": list(change.remove),
            "text": change.text,
            "text_revision": change.text_revision,
        }
        for change in changes
    ]


def create_contract(*, scope, text, terms, cover, **context):
    """Record a contract with its first terms and what it covers."""
    organization_id = context["organization_id"]
    text, terms, cover = clean_contract(text), clean_terms(terms), clean_cover(cover)
    if any(change.number is not None for change in terms) or any(
        change.remove or change.text_revision for change in cover
    ):
        raise ContractRefused("INVALID_CONTRACT")

    def prepare(actor):
        access = _Access(actor.user)
        covering, covered = _plan_cover(actor, access, organization_id, cover)
        if not covered[scope.kind]:
            # It would not appear in the module whose page this is.
            raise ContractRefused("NO_SUBJECT", scope.kind)
        dated = _plan_terms(actor, access, covered, terms)
        _vendor(organization_id, text.vendor_id)
        contract_id = new_id()

        def apply(receipt, current):
            MaintenanceContract.objects.create(
                id=contract_id,
                organization_id=organization_id,
                command=receipt,
                actor_user=current.user,
                recorded_at=receipt.recorded_at,
            )
            version = (
                MaintenanceContractVersion,
                {"event": "CREATED", "revision": 1, **text.__dict__},
            )
            _write([version, *covering, *dated], contract_id, receipt, current)

        return Plan(
            response_body={"code": "CONTRACT_CREATED", "contract_id": contract_id},
            apply=apply,
            response_status=201,
            new_snapshot=_shown(contract_id, **text.__dict__, **_term_values(dated)),
        )

    request = {
        "text": text.__dict__,
        "terms": _asked_terms(terms),
        "cover": _asked_cover(cover),
    }
    return _command(CREATE, scope, request, prepare, context)


def change_contract(*, scope, contract_id, expected_revision, text, **context):
    """Change the kind, name, provider or number, which both modules see."""
    organization_id = context["organization_id"]
    contract_id = str(canonical_id(contract_id))
    text, _expected = clean_contract(text), _revision(expected_revision)

    def prepare(actor):
        records = _open(organization_id, scope, contract_id)
        _require_common(actor, records, contract_id)
        last = records.versions[contract_id][-1]
        if last.revision != expected_revision:
            raise ContractRefused("STALE_CONTRACT")
        before = ContractText(last.kind, last.name, str(last.vendor_id), last.number)
        if before == text:
            raise ContractRefused("NO_CHANGE")
        _vendor(organization_id, text.vendor_id, kept=before.vendor_id)
        row = {"event": "CHANGED", "revision": last.revision + 1, **text.__dict__}
        return Plan(
            response_body={"code": "CONTRACT_CHANGED", "contract_id": contract_id},
            apply=lambda receipt, current: _write(
                [(MaintenanceContractVersion, row)], contract_id, receipt, current
            ),
            prior_snapshot=_shown(contract_id, **before.__dict__),
            new_snapshot=_shown(contract_id, **text.__dict__),
        )

    request = {
        "contract_id": contract_id,
        "expected_revision": expected_revision,
        "text": text.__dict__,
    }
    return _command(CHANGE, scope, request, prepare, context)


def save_terms(*, scope, contract_id, terms, **context):
    """Renew a contract, change or remove terms, and say what they cost (MCO-2).

    A renewal whose user may not see costs says nothing about its cost, so it stays unknown.
    """
    organization_id = context["organization_id"]
    contract_id, terms = str(canonical_id(contract_id)), clean_terms(terms)

    def prepare(actor):
        records = _open(organization_id, scope, contract_id, costs_only=True)
        access = _require_common(actor, records, contract_id)
        rows = _plan_terms(actor, access, records.covered(contract_id), terms, records, contract_id)
        if not rows:
            raise ContractRefused("NO_CHANGE")
        return Plan(
            response_body={"code": "CONTRACT_TERMS_SAVED", "contract_id": contract_id},
            apply=lambda receipt, current: _write(rows, contract_id, receipt, current),
            new_snapshot=_shown(contract_id, **_term_values(rows)),
        )

    request = {"contract_id": contract_id, "terms": _asked_terms(terms)}
    return _command(TERMS, scope, request, prepare, context)


def save_cover(*, scope, contract_id, cover, **context):
    """Add or remove covered subjects and change what is covered, each in its own module."""
    organization_id = context["organization_id"]
    contract_id, cover = str(canonical_id(contract_id)), clean_cover(cover)

    def prepare(actor):
        records = _open(organization_id, scope, contract_id)
        rows, _covered = _plan_cover(
            actor, _Access(actor.user), organization_id, cover, records, contract_id
        )
        if not rows:
            raise ContractRefused("NO_CHANGE")
        return Plan(
            response_body={"code": "CONTRACT_COVER_SAVED", "contract_id": contract_id},
            apply=lambda receipt, current: _write(rows, contract_id, receipt, current),
            new_snapshot=_shown(contract_id, cover_changed=True),
        )

    request = {"contract_id": contract_id, "cover": _asked_cover(cover)}
    return _command(COVER, scope, request, prepare, context)


def end_contract(*, scope, contract_id, expected_revision, reason, **context):
    """End a contract early, today and for good, with a reason (MCO-3)."""
    organization_id = context["organization_id"]
    contract_id = str(canonical_id(contract_id))
    _revision(expected_revision)
    reason = _words(reason, "reason", MAX_TEXT, required=True)

    def prepare(actor):
        records = _open(organization_id, scope, contract_id)
        _require_common(actor, records, contract_id)
        last = records.versions[contract_id][-1]
        if last.revision != expected_revision:
            raise ContractRefused("STALE_CONTRACT")
        now = timezone.now()
        zone = ZoneInfo(actor.user.organization.station_zone)
        ended_on = now.astimezone(zone).date()

        def apply(receipt, current):
            version = MaintenanceContractVersion.objects.create(
                contract_id=contract_id,
                revision=last.revision + 1,
                event="ENDED",
                kind=last.kind,
                name=last.name,
                number=last.number,
                vendor_id=last.vendor_id,
                ended_on=ended_on,
                **_evidence(receipt, current),
            )
            MaintenanceContractReason.objects.create(
                organization_id=organization_id, version=version, reason=reason
            )

        return Plan(
            response_body={"code": "CONTRACT_ENDED", "contract_id": contract_id},
            apply=apply,
            new_snapshot=_shown(contract_id, ended_on=str(ended_on), reason_recorded=True),
            recorded_at=now,
        )

    request = {
        "contract_id": contract_id,
        "expected_revision": expected_revision,
        "reason": reason,
    }
    return _command(END, scope, request, prepare, context)
