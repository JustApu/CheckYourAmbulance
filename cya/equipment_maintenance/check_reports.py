"""Reports of the checks and problems of assets (SPEC RPT-12, MRP-1, REG-4, REG-6, issue #844).

For users with *check equipment* or *view*. The checks and problems come from the shared records
through ``cya.vehicle_checks.facade``, as they were at the moment asked for; the names of assets,
their places and items are added here. No report about a vehicle reads any of this (RPT-5, RPT-5a).
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.accounts.models import User
from cya.authorization.backend import canonical_id
from cya.core.local_time import resolve_local
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance import assets
from cya.maintenance.check_policy import check_access
from cya.maintenance.reports import (
    MAX_REPORT_ROWS,
    MAX_SOURCE_ROWS,
    ReportAccessDenied,
    ReportError,
    ReportResult,
    ReportTooLarge,
)
from cya.maintenance.subjects import ASSET_SCOPE
from cya.shell.templatetags.station_time import station_strftime
from cya.vehicle_checks import facade as checks

LABELS = {
    "checks": "Checks",
    "due": "Due, late and missed",
    "people": "Checks by person",
    "problems": "Problems",
}
OUTCOMES = {
    "PASSED": "Passed",
    "FAILED": "Failed",
    "UNABLE_TO_INSPECT": "Unable to Inspect",
}
DONE = {**OUTCOMES, "SUPERVISOR_COMPLETED": "Completed by supervisor — unable to inspect"}
DUE_DAYS = 31  # when no first day is given
STANDINGS = {"VALID": "", "CORRECTED": "Corrected", "INVALIDATED": "Invalidated"}
FILTERS = {
    "checks": ("asset", "category", "place", "person", "result", "from", "to", "as_of", "later"),
    "due": ("asset", "category", "place", "state", "from", "to", "as_of"),
    "people": ("asset", "category", "place", "person", "from", "to", "as_of"),
    "problems": ("asset", "category", "place", "status", "from", "to", "as_of"),
}
COLUMNS = {
    "checks": (
        ("asset", "Asset"),
        ("category", "Category"),
        ("place", "Place at the time"),
        ("item", "Item"),
        ("result", "Result"),
        ("reading", "Count, reading or date"),
        ("note", "Note"),
        ("kind", "Kind"),
        ("person", "Saved by"),
        ("saved_at", "Saved"),
        ("due_at", "For the check due"),
        ("late", "Late"),
        ("standing", "Corrected or invalidated"),
    ),
    "due": (
        ("asset", "Asset"),
        ("category", "Category"),
        ("place", "Place at the time"),
        ("item", "Item"),
        ("due_at", "Due"),
        ("state", "State"),
        ("result", "Result"),
        ("checked_at", "Checked"),
        ("person", "By"),
    ),
    "people": (
        ("person", "Person"),
        ("asset", "Asset"),
        ("category", "Category"),
        ("checks", "Checks"),
        ("items", "Items"),
        ("first_at", "First check"),
        ("last_at", "Last check"),
    ),
    "problems": (
        ("asset", "Asset"),
        ("category", "Category"),
        ("place", "Place when reported"),
        ("item", "Item"),
        ("problem", "Problem"),
        ("problem_category", "Problem category"),
        ("severity", "Severity"),
        ("status", "Status"),
        ("overdue", "Overdue"),
        ("reported_at", "Reported"),
        ("reporter", "Reported by"),
        ("assignee", "Assigned to"),
        ("deadline", "Deadline"),
        ("corrected_at", "Correction recorded"),
        ("closed_at", "Closed"),
    ),
}
MAX_TEXT = 200


class InvalidFilter(ReportError):
    """A filter that the person can correct: its field and what to do."""

    def __init__(self, field, message):
        super().__init__("INVALID_FILTER")
        self.field, self.message = field, message


def _local_date(field, value):
    try:
        found = date.fromisoformat(value)
    except ValueError:
        found = None
    if found is None or found.isoformat() != value or not 1900 <= found.year <= 9000:
        raise InvalidFilter(field, "Enter a valid date.")
    return found


def _as_of(value, zone, now):
    try:
        local = datetime.fromisoformat(value)
        if local.tzinfo is not None or not 1900 <= local.year <= 9000:
            raise ValueError
    except ValueError:
        raise InvalidFilter("as_of", "Enter a valid date and time.") from None
    # The minute that was entered counts to its end.
    found = resolve_local(local.date(), local.time(), zone) + timedelta(seconds=59.999999)
    if found - timedelta(minutes=1) > now:
        raise InvalidFilter("as_of", "Enter a time that is not in the future.")
    return min(found, now)


def clean(kind, values, zone, now):
    """The filters that were given, in the types that the reads take."""
    if set(values) - set(FILTERS[kind]):
        raise InvalidFilter("", "Check the report and its filters, then try again.")
    values = {key: value for key, value in values.items() if value}
    if any(len(value) > MAX_TEXT for value in values.values()):
        raise InvalidFilter("", "Check the report and its filters, then try again.")
    for key in ("asset", "person"):
        if key in values:
            try:
                canonical_id(values[key])
            except ValueError:
                raise InvalidFilter(key, "Choose one from the list.") from None
    choices = {
        "result": OUTCOMES,
        "state": checks.asset_due_states(),
        "status": checks.asset_problem_statuses(),
        "later": {"1": ""},
    }
    for key, allowed in choices.items():
        if key in values and values[key] not in allowed:
            raise InvalidFilter(key, "Choose one from the list.")
    start = _local_date("from", values["from"]) if "from" in values else None
    end = _local_date("to", values["to"]) if "to" in values else None
    if start and end and start > end:
        raise InvalidFilter("from", "The first day must not be later than the last day.")
    at = _as_of(values["as_of"], zone, now) if "as_of" in values else now
    if kind == "due" and start is None:
        # Every due time since the first one is more than anyone asks for.
        start = (end or at.astimezone(ZoneInfo(zone)).date()) - timedelta(days=DUE_DAYS)
    midnight = datetime.min.time()
    return {
        **values,
        "since": start and resolve_local(start, midnight, zone),
        "until": end and resolve_local(end + timedelta(days=1), midnight, zone),
        "at": at,
    }


def _require_person(user, given):
    """The person of the filter is one of the agency's; an asset is looked up in ``_Assets``."""
    if "person" in given:
        people = User.objects.filter(organization_id=user.organization_id, pk=given["person"])
        if not people.exists():
            raise InvalidFilter("person", "Choose one from the list.")


def item_names(organization_id, pins):
    """{(version id, item id): the item's name then} for the items that records pin."""
    return {
        (str(version_id), str(item_id)): name
        for version_id, item_id, name in EquipmentChecklistVersionItem.objects.filter(
            organization_id=organization_id, version_id__in={version_id for version_id, _ in pins}
        ).values_list("version_id", "item_id", "name")
    }


def _time(value):
    return station_strftime(value, "%Y-%m-%d %H:%M") if value else ""


def _bounded(found):
    """What was read, or the refusal of a read that says it would be more than MAX_SOURCE_ROWS."""
    if found is None:
        raise ReportTooLarge("Narrow the filters and try again.")
    return found


def _places_at(user, moments):
    return _bounded(assets.places_at(user, moments, limit=MAX_SOURCE_ROWS))


class _Assets:
    """The names and categories of the agency's assets, for one report."""

    def __init__(self, user, given):
        organization_id = str(user.organization_id)
        wanted = {given["asset"]} if "asset" in given else None
        self.names = {
            row.pk: row.display_name for row in assets.asset_subjects(organization_id, wanted)
        }
        if wanted and not self.names:
            raise InvalidFilter("asset", "Choose one from the list.")
        self.categories = {
            pk: record.category for pk, record in assets.asset_contexts(user, self.names).items()
        }
        self.wanted = None  # every asset of the agency
        if "category" in given:
            self.wanted = {pk for pk, name in self.categories.items() if name == given["category"]}
        elif wanted:
            self.wanted = set(self.names)

    def row(self, asset_id):
        return {
            "asset": self.names.get(asset_id, "Asset not shown"),
            "category": self.categories.get(asset_id, ""),
        }


def _reading(check):
    if check.quantity is not None:
        return str(check.quantity)
    if check.measurement is not None:
        return f"{check.measurement.normalize():f} {check.unit}"
    return check.observed_date.isoformat() if check.observed_date else ""


def _checks(user, given, known):
    found = _bounded(
        checks.asset_check_history(
            str(user.organization_id),
            given["at"],
            later="later" in given,
            limit=MAX_SOURCE_ROWS,
            asset_ids=known.wanted,
            outcome=given.get("result", ""),
            actor_id=given.get("person", ""),
            since=given["since"],
            until=given["until"],
        )
    )
    places = assets.recorded_places(user, {check.id: check.place for check in found})
    if "place" in given:
        found = [check for check in found if places[check.id] == given["place"]]
    return found, places


def _check_rows(user, given, known):
    found, places = _checks(user, given, known)
    names = item_names(user.organization_id, {(check.version_id, check.item_id) for check in found})
    return [
        {
            **known.row(check.asset_id),
            "place": places[check.id],
            "item": names.get((check.version_id, check.item_id), ""),
            "result": OUTCOMES.get(check.outcome, check.outcome),
            "reading": _reading(check),
            "note": check.explanation or "",
            "kind": ", ".join(
                word
                for word, holds in (
                    ("Correction", check.correction),
                    ("Verification", check.verification),
                )
                if holds
            )
            or "Check",
            "person": check.actor_name,
            "saved_at": _time(check.recorded_at),
            "due_at": _time(check.due_at),
            "late": "Late" if check.late else "",
            "standing": STANDINGS[check.standing],
        }
        for check in found
    ]


def _due_rows(user, given, known):
    """Each item and due time with its own state; nothing is added up to one figure (RPT-7)."""
    organization_id = str(user.organization_id)
    found = _bounded(
        checks.asset_due_history(
            organization_id,
            given["at"],
            # Named one by one: the index is by asset and then by due time.
            asset_ids=set(known.names) if known.wanted is None else known.wanted,
            since=given["since"],
            until=given["until"],
            limit=MAX_SOURCE_ROWS,
        )
    )
    if "state" in given:
        found = [due for due in found if due.state == given["state"]]
    found = dict(enumerate(found))
    # A check has the place where it was made. Without one it is where the asset was when due.
    places = assets.recorded_places(
        user, {key: due.place for key, due in found.items() if due.place is not None}
    )
    places |= _places_at(
        user,
        {
            key: (due.asset_id, min(due.due_at, given["at"]))
            for key, due in found.items()
            if due.place is None
        },
    )
    if "place" in given:
        found = {key: due for key, due in found.items() if places[key] == given["place"]}
    names = item_names(organization_id, {(due.version_id, due.item_id) for due in found.values()})
    states = checks.asset_due_states()
    return [
        {
            **known.row(due.asset_id),
            "place": places[key],
            "item": names.get((due.version_id, due.item_id), ""),
            "due_at": _time(due.due_at),
            "state": states[due.state],
            "result": DONE.get(due.result, ""),
            "checked_at": _time(due.checked_at),
            "person": due.actor_name,
        }
        for key, due in found.items()
    ]


def _people_rows(user, given, known):
    """Who checked which asset, how often and when; no quota or target (RPT-4)."""
    found, _places = _checks(user, given, known)
    of = defaultdict(list)
    for check in found:
        # A correction is no further check, and one that was invalidated is none.
        if not check.correction and not check.withdrawn:
            of[check.actor_id, check.asset_id].append(check)
    rows = []
    for (_actor_id, asset_id), made in of.items():
        times = [check.recorded_at for check in made]
        rows.append(
            {
                "person": made[0].actor_name,
                **known.row(asset_id),
                "checks": len(made),
                "items": len({check.item_id for check in made}),
                "first_at": _time(min(times)),
                "last_at": _time(max(times)),
            }
        )
    return sorted(rows, key=lambda row: (row["person"].casefold(), row["asset"].casefold()))


def _problem_rows(user, given, known):
    organization_id = str(user.organization_id)
    found = _bounded(
        checks.asset_problem_history(
            organization_id,
            given["at"],
            limit=MAX_SOURCE_ROWS,
            asset_ids=known.wanted,
            since=given["since"],
            until=given["until"],
        )
    )
    if "status" in given:
        found = [problem for problem in found if problem.status == given["status"]]
    places = _places_at(
        user, {problem.id: (problem.asset_id, problem.reported_at) for problem in found}
    )
    if "place" in given:
        found = [problem for problem in found if places[problem.id] == given["place"]]
    names = item_names(
        organization_id,
        {(problem.version_id, problem.item_id) for problem in found if problem.item_id},
    )
    statuses = checks.asset_problem_statuses()
    return [
        {
            **known.row(problem.asset_id),
            "place": places[problem.id],
            "item": names.get((problem.version_id, problem.item_id), ""),
            "problem": problem.summary,
            "problem_category": problem.category,
            "severity": problem.severity,
            "status": statuses[problem.status],
            "overdue": "Overdue" if problem.overdue else "",
            "reported_at": _time(problem.reported_at),
            "reporter": problem.reporter_name,
            "assignee": problem.assignee_name,
            "deadline": _time(problem.deadline),
            "corrected_at": _time(problem.corrected_at),
            "closed_at": _time(problem.closed_at),
        }
        for problem in found
    ]


_ROWS = {
    "checks": _check_rows,
    "due": _due_rows,
    "people": _people_rows,
    "problems": _problem_rows,
}


def _note(kind, values, given):
    """What the report counts, for the page and the first line of the file (REG-6)."""
    at = _time(given["at"])
    if "as_of" not in given:
        note = f"As recorded by {at}."
    elif "later" in given:
        note = f"Checks as of {at}. Corrections and invalidations made after that are included."
    else:
        note = (
            f"As of {at}, with only what was recorded by then. What was corrected or invalidated "
            "later is shown as it was."
        )
    if kind == "due" and not values.get("from"):
        note += f" Due times from {_time(given['since'])[:10]}, because no first day was chosen."
    return note


def run_report(user, kind, values, *, now=None):
    if not check_access(user).may("see_equipment_checks"):
        raise ReportAccessDenied("REPORT_NOT_AVAILABLE")
    if kind not in LABELS:
        raise ReportError("UNKNOWN_REPORT")
    now = timezone.now() if now is None else now
    given = clean(kind, values, user.organization.station_zone, now)
    _require_person(user, given)
    rows = _ROWS[kind](user, given, _Assets(user, given))
    if len(rows) > MAX_REPORT_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    shown = {key: value for key, value in values.items() if value}
    return ReportResult(
        ASSET_SCOPE,
        kind,
        shown,
        COLUMNS[kind],
        tuple(rows),
        len(rows),
        note=_note(kind, values, given),
    )


def choices(user):
    """What the filters offer: assets, their categories and places, and people."""
    organization_id = str(user.organization_id)
    names = {row.pk: row.display_name for row in assets.asset_subjects(organization_id)}
    records = assets.asset_contexts(user, names)
    return {
        "asset": list(names.items()),
        "category": _named(record.category for record in records.values()),
        "place": _named(record.place_label for record in records.values()),
        "person": [
            (str(pk), name)
            for pk, name in User.objects.filter(organization_id=organization_id)
            .order_by("display_name", "pk")
            .values_list("pk", "display_name")
        ],
        "result": list(OUTCOMES.items()),
        "state": list(checks.asset_due_states().items()),
        "status": list(checks.asset_problem_statuses().items()),
    }


def _named(names):
    return [(name, name) for name in sorted({name for name in names if name}, key=str.casefold)]
