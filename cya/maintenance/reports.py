"""Filtered vehicle and equipment maintenance reports (SPEC 19.0.0 MRP-1 and RPT-2).

Reports are read-only projections of current rule state and the immutable work history. The
permission check lives here as well as at the page boundary, so an export cannot widen access.
Vehicle and equipment reports share one contract while remaining isolated by trusted subject
scope. Contract reports are supplied by the shared contract module.
"""

import csv
import datetime
import io
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Exists, OuterRef

from cya.authorization.backend import canonical_id
from cya.core.csv_safety import neutralize
from cya.maintenance import assets, rule_forms, work_forms
from cya.maintenance import costs as work_costs
from cya.maintenance.access import has_group
from cya.maintenance.costs import GROUP as COSTS_GROUP
from cya.maintenance.due_list import current_versions, due_items, rule_items
from cya.maintenance.models import MaintenanceWorkVersion
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, SubjectScope
from cya.routing.modules import module_is_subscribed
from cya.shell.templatetags.station_time import station_strftime

MAX_SOURCE_ROWS = 20_000
MAX_REPORT_ROWS = 5_000

REPORTS = ("due", "rules", "work", "costs", "contracts")
ASSET_REPORT = "assets"
DATE_RANGE_REVERSED = "DATE_RANGE_REVERSED"
SUMMARY_GROUP_LABELS = {"subject": "Vehicle", "performer": "Done by", "period": "Period"}
LABELS = {
    "due": "What is due",
    "rules": "Rules",
    "work": "Work history",
    "costs": "Costs by subject, vendor and period",
    "contracts": "Contracts",
    "assets": "Assets with their places",
}
FILTERS = {
    "due": ("vehicle", "state"),
    "rules": ("vehicle", "state"),
    "work": ("vehicle", "vendor", "from", "to"),
    "costs": ("vehicle", "vendor", "from", "to"),
}
STATUS_LABELS = {
    "IN_SERVICE": "In service",
    "OUT_OF_SERVICE": "Out of service",
    "PERMANENTLY_ISSUED": "Permanently issued",
    "RETIRED": "Retired",
    "WRITTEN_OFF": "Written off",
}


def filter_names(scope, kind):
    """Filter names for one trusted subject scope, preserving the vehicle-facing API."""
    if scope not in {VEHICLE_SCOPE, ASSET_SCOPE}:
        raise TypeError("reports require a supported maintenance scope")
    if kind == ASSET_REPORT:
        return ("place",) if scope == ASSET_SCOPE else ()
    if kind == "contracts":
        return ("search", "state", scope.kind, "vendor", "ended")
    keys = FILTERS[kind]
    if scope == VEHICLE_SCOPE:
        return keys
    scoped = tuple(scope.kind if key == "vehicle" else key for key in keys)
    if kind == "due":
        return (*scoped, "place")
    return scoped


def subject_label(scope):
    if scope == VEHICLE_SCOPE:
        return "Vehicle"
    if scope == ASSET_SCOPE:
        return "Asset"
    raise TypeError("reports require a supported maintenance scope")


def label_for(scope, kind):
    if kind == "costs":
        return f"Costs by {subject_label(scope).lower()}, vendor and period"
    if kind == "contracts":
        return "Contracts"
    return LABELS[kind]


def columns_for(scope, kind):
    if kind == ASSET_REPORT:
        if scope != ASSET_SCOPE:
            raise TypeError("asset reports require the equipment maintenance scope")
        return (
            ("asset_id", "Asset ID"),
            ("name", "Name"),
            ("category", "Category"),
            ("serial_number", "Serial number"),
            ("make", "Make"),
            ("model", "Model"),
            ("place", "Place"),
            ("status", "Status"),
        )
    if kind == "contracts":
        return (
            ("kind", "Kind"),
            ("name", "Contract"),
            ("vendor", "Provider"),
            ("number", "Number"),
            ("subjects", subject_label(scope)),
            ("term", "Term"),
            ("start_on", "Starts"),
            ("end_on", "Ends"),
            ("state", "State"),
            ("withheld", "Details"),
        )
    label = subject_label(scope)
    field = scope.kind
    columns = tuple(
        (field, label) if key == "vehicle" else (key, heading) for key, heading in _COLUMNS[kind]
    )
    if scope == ASSET_SCOPE and kind == "due":
        columns += (("place", "Place"),)
    return columns


class ReportError(ValueError):
    """A safe, correctable report request error."""


class ReportTooLarge(ReportError):
    """A bounded source read would be incomplete."""


class ReportAccessDenied(ReportError):
    """The user may not read this report kind."""


@dataclass(frozen=True)
class ReportResult:
    scope: SubjectScope
    kind: str
    filters: dict
    columns: tuple[tuple[str, str], ...]
    rows: tuple[dict, ...]
    total: int
    unknown_costs: int = 0
    summaries: tuple[dict, ...] = ()
    note: str = ""  # what the rows count, as the first line of a file


_COLUMNS = {
    "due": (
        ("vehicle", "Vehicle"),
        ("rule", "Rule"),
        ("state", "State"),
        ("due_on", "Due on"),
        ("due_basis", "Due reading or missing information"),
    ),
    "rules": (
        ("vehicle", "Vehicle"),
        ("rule", "Rule"),
        ("active", "Active"),
        ("start_on", "Started"),
        ("state", "State"),
        ("due_on", "Due on"),
        ("due_basis", "Due reading or missing information"),
    ),
    "work": (
        ("vehicle", "Vehicle"),
        ("performed_at", "Performed"),
        ("recorded_at", "Recorded"),
        ("kind", "Kind"),
        ("description", "Description"),
        ("performed_by", "Performed by"),
        ("event", "History event"),
        ("reason", "Correction or void reason"),
        ("revision", "Revision"),
    ),
    "costs": (
        ("vehicle", "Vehicle"),
        ("performed_at", "Performed"),
        ("vendor", "Done by"),
        ("description", "Work"),
        ("total", "Total"),
        ("cost_status", "Cost status"),
    ),
}


def _filters(kind, values, scope=VEHICLE_SCOPE):
    allowed = filter_names(scope, kind)
    if not isinstance(values, dict) or set(values) - set(allowed):
        raise ReportError("INVALID_FILTER")
    cleaned = {}
    for key, value in values.items():
        if value in (None, ""):
            continue
        max_length = 200 if key == "place" else 100
        if not isinstance(value, str) or len(value) > max_length:
            raise ReportError("INVALID_FILTER")
        if key in {"vehicle", "asset"}:
            try:
                canonical_id(value)
            except ValueError:
                raise ReportError("INVALID_FILTER") from None
        elif key == "vendor":
            try:
                canonical_id(value)
            except ValueError:
                raise ReportError("INVALID_FILTER") from None
        elif key == "state":
            states = {"overdue", "due_soon", "unknown", "not_due"}
            if kind == "rules":
                states.add("ended")
            elif kind == "contracts":
                states = {"not_started", "active", "expiring", "expired", "ended"}
            if value not in states:
                raise ReportError("INVALID_FILTER")
        elif key == "ended":
            if value != "1":
                raise ReportError("INVALID_FILTER")
        elif key == "search":
            if len(value) > 100:
                raise ReportError("INVALID_FILTER")
        elif key in {"from", "to"}:
            try:
                parsed = datetime.date.fromisoformat(value)
            except ValueError:
                raise ReportError("INVALID_FILTER") from None
            if parsed.isoformat() != value:
                raise ReportError("INVALID_FILTER")
        cleaned[key] = value
    if cleaned.get("from") and cleaned.get("to") and cleaned["from"] > cleaned["to"]:
        raise ReportError(DATE_RANGE_REVERSED)
    return cleaned


def available_reports(user, scope):
    if not isinstance(scope, SubjectScope):
        raise TypeError("reports require an explicit maintenance subject scope")
    if not module_is_subscribed(scope.module) or not has_group(user, scope.module, "view"):
        return ()
    reports_for_scope = ("due", "rules", "work")
    if has_group(user, scope.module, COSTS_GROUP):
        reports_for_scope += ("costs",)
    if has_group(user, scope.module, "contracts"):
        reports_for_scope += ("contracts",)
    if scope == ASSET_SCOPE:
        return (*reports_for_scope, ASSET_REPORT)
    return reports_for_scope


def _current_work(organization_id):
    newer = MaintenanceWorkVersion.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        revision__gt=OuterRef("revision"),
    )
    return (
        MaintenanceWorkVersion.objects.filter(organization_id=organization_id)
        .filter(~Exists(newer))
        .exclude(event="VOIDED")
        .select_related("work")
        .order_by("-performed_at", "work_id")
    )


def _subject_names(scope, organization_id, wanted=None):
    return {str(row.pk): row.display_name for row in scope.subjects(organization_id, wanted)}


def _due_rows(user, scope, filters):
    organization = user.organization
    subject_filter = filters.get(scope.kind)
    if subject_filter and not scope.subjects(str(organization.pk), {subject_filter}):
        raise ReportError("INVALID_FILTER")
    versions = scope.only(current_versions(str(organization.pk)), path="rule__").filter(active=True)
    if subject_filter:
        versions = versions.filter(**{f"rule__{scope.column}": subject_filter})
    if versions.count() > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    rows = due_items(organization, scope=scope, subject_id=subject_filter)
    if filters.get("state"):
        rows = [row for row in rows if row.state == filters["state"]]
    place_labels = {}
    if scope == ASSET_SCOPE:
        place_labels = assets.asset_contexts(user, {str(row.subject.pk) for row in rows})
    output = [
        {
            scope.kind: row.subject.display_name,
            "rule": row.version.name,
            "state": _state_label(row.state),
            "due_on": _date_label(row.due_on),
            "due_basis": _due_basis(row),
            **(
                {"place": place_labels[str(row.subject.pk)].place_label}
                if scope == ASSET_SCOPE and str(row.subject.pk) in place_labels
                else {"place": "Place not visible"}
                if scope == ASSET_SCOPE
                else {}
            ),
        }
        for row in rows
    ]
    if scope == ASSET_SCOPE and filters.get("place"):
        output = [row for row in output if row["place"] == filters["place"]]
    return output


def _asset_rows(user, filters):
    rows = []
    offset = 0
    scanned = 0
    while True:
        batch = assets.asset_options(user, active_only=False, limit=500, offset=offset)
        if not batch:
            break
        contexts = assets.asset_contexts(user, {asset.id for asset in batch})
        scanned += len(batch)
        if scanned > MAX_SOURCE_ROWS:
            raise ReportTooLarge("Narrow the filters and try again.")
        for asset in batch:
            context = contexts.get(asset.id)
            place = context.place_label if context else "Place not visible"
            if filters.get("place") and place != filters["place"]:
                continue
            rows.append(
                {
                    "asset_id": asset.asset_tag,
                    "name": asset.name,
                    "category": asset.category,
                    "serial_number": asset.serial_number,
                    "make": asset.make,
                    "model": asset.model_name,
                    "place": place,
                    "status": STATUS_LABELS.get(asset.status, asset.status),
                }
            )
        if len(batch) < 500:
            break
        offset += len(batch)
    return rows


def _rule_rows(organization, scope, filters):
    subject_filter = filters.get(scope.kind)
    if subject_filter and not scope.subjects(str(organization.pk), {subject_filter}):
        raise ReportError("INVALID_FILTER")
    versions = scope.only(current_versions(str(organization.pk)), path="rule__")
    if subject_filter:
        versions = versions.filter(**{f"rule__{scope.column}": subject_filter})
    if versions.count() > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    items = rule_items(
        organization,
        scope=scope,
        subject_ids={subject_filter} if subject_filter else None,
    )
    items.sort(
        key=lambda item: (item.subject.display_name.casefold(), item.version.name.casefold())
    )
    if filters.get("state"):
        items = [item for item in items if item.state == filters["state"]]
    return [
        {
            scope.kind: item.subject.display_name,
            "rule": item.version.name,
            "active": "Yes" if item.version.active else "No",
            "start_on": _date_label(item.version.start_on),
            "state": _state_label(item.state),
            "due_on": _date_label(item.due_on),
            "due_basis": _due_basis(item),
        }
        for item in items
    ]


def _work_records(user, scope, filters, *, current_only):
    organization_id = str(user.organization_id)
    subject_filter = filters.get(scope.kind)
    wanted = {subject_filter} if subject_filter else None
    names = _subject_names(scope, organization_id, wanted)
    if subject_filter and subject_filter not in names:
        raise ReportError("INVALID_FILTER")
    query = (
        _current_work(organization_id)
        if current_only
        else MaintenanceWorkVersion.objects.filter(organization_id=organization_id)
        .select_related("work")
        .order_by("-performed_at", "work_id", "-revision")
    )
    query = query.filter(**{f"work__{scope.column}__in": names})
    zone = ZoneInfo(user.organization.station_zone)
    if filters.get("from"):
        start = datetime.datetime.combine(
            datetime.date.fromisoformat(filters["from"]), datetime.time.min, tzinfo=zone
        )
        query = query.filter(performed_at__gte=start)
    if filters.get("to"):
        end_day = datetime.date.fromisoformat(filters["to"]) + datetime.timedelta(days=1)
        end = datetime.datetime.combine(end_day, datetime.time.min, tzinfo=zone)
        query = query.filter(performed_at__lt=end)
    if filters.get("vendor"):
        query = query.filter(vendor_id=filters["vendor"])
        from cya.maintenance.vendors import vendor_names as names_for_vendors

        if filters["vendor"] not in names_for_vendors(organization_id, {filters["vendor"]}):
            raise ReportError("INVALID_FILTER")
    versions = list(query[: MAX_SOURCE_ROWS + 1])
    if len(versions) > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    return versions, names


def run_report(user, scope, kind, filters=None):
    if scope not in {VEHICLE_SCOPE, ASSET_SCOPE}:
        raise TypeError("reports require a supported maintenance scope")
    if kind not in {*REPORTS, ASSET_REPORT}:
        raise ReportError("UNKNOWN_REPORT")
    if kind not in available_reports(user, scope):
        raise ReportAccessDenied("REPORT_NOT_AVAILABLE")
    filters = _filters(kind, {} if filters is None else filters, scope)
    if kind == "contracts":
        rows = _contract_rows(user, scope, filters)
        return ReportResult(
            scope,
            kind,
            filters,
            columns_for(scope, kind),
            tuple(rows),
            len(rows),
        )
    if kind == ASSET_REPORT:
        rows = _asset_rows(user, filters)
    elif kind == "due":
        rows = _due_rows(user, scope, filters)
    elif kind == "rules":
        rows = _rule_rows(user.organization, scope, filters)
    else:
        current_only = kind == "costs"
        versions, names = _work_records(user, scope, filters, current_only=current_only)
        zone = ZoneInfo(user.organization.station_zone)
        vendor_names = {}
        if any(version.vendor_id for version in versions):
            from cya.maintenance.vendors import vendor_names as names_for_vendors

            vendor_names = names_for_vendors(
                str(user.organization_id),
                {str(version.vendor_id) for version in versions if version.vendor_id},
            )
        costs_by_version = {}
        if kind == "costs":
            # This function is the one approved access path to the cost-line table.
            costs_by_version = work_costs.costs_of(
                str(user.organization_id), [version.pk for version in versions]
            )
        rows = []
        unknown = 0
        summaries = defaultdict(lambda: {"known_total": Decimal("0"), "unknown": 0, "records": 0})
        for version in versions:
            subject_name = names.get(str(getattr(version.work, scope.column)))
            if subject_name is None:
                continue
            performed_at = version.performed_at.astimezone(zone)
            recorded_at = version.recorded_at.astimezone(zone)
            row = {
                scope.kind: subject_name,
                "performed_at": _datetime_label(performed_at),
                "recorded_at": _datetime_label(recorded_at),
                "kind": dict(work_forms.KIND_LABELS).get(version.kind, version.kind),
                "description": version.description,
                "performed_by": vendor_names.get(str(version.vendor_id), "")
                if version.vendor_id
                else version.performed_by,
                "event": {
                    "POSTED": "Posted",
                    "CORRECTED": "Corrected",
                    "VOIDED": "Voided",
                }.get(version.event, version.event),
                "revision": version.revision,
                "reason": version.reason or "",
            }
            if kind == "costs":
                amount = costs_by_version[str(version.pk)]
                total = amount.total if amount.total is not None else amount.lines_total
                if total is None:
                    unknown += 1
                period = performed_at.strftime("%Y-%m")
                groups = (
                    ("subject", subject_name),
                    ("performer", row["performed_by"] or "Not recorded"),
                    ("period", period),
                )
                for key in groups:
                    aggregate = summaries[key]
                    aggregate["records"] += 1
                    if total is None:
                        aggregate["unknown"] += 1
                    else:
                        aggregate["known_total"] += total
                row = {
                    scope.kind: subject_name,
                    "performed_at": _date_label(performed_at.date()),
                    "vendor": row["performed_by"],
                    "description": version.description,
                    "total": total,
                    "cost_status": "Unknown" if total is None else "Known",
                }
            rows.append(row)
        if len(rows) > MAX_REPORT_ROWS:
            raise ReportTooLarge("Narrow the filters and try again.")
        grouped = tuple(
            {
                "group": group,
                "name": name,
                "known_total": values["known_total"],
                "records": values["records"],
                "unknown": values["unknown"],
            }
            for (group, name), values in sorted(summaries.items())
        )
        return ReportResult(
            scope, kind, filters, columns_for(scope, kind), tuple(rows), len(rows), unknown, grouped
        )
    if len(rows) > MAX_REPORT_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    return ReportResult(scope, kind, filters, columns_for(scope, kind), tuple(rows), len(rows))


def _contract_rows(user, scope, filters):
    """The MRP-1 view of contracts, using the module-owned MCO-6 projection."""
    from cya.maintenance.contracts import contract_list

    views = contract_list(
        user,
        scope,
        search=filters.get("search", ""),
        state=filters.get("state", ""),
        subject_id=filters.get(scope.kind, ""),
        vendor_id=filters.get("vendor", ""),
        ended=filters.get("ended") == "1" or filters.get("state") == "ended",
    )
    rows = []
    for view in views:
        section = view.sections.get(scope.kind)
        subjects = tuple(
            subject
            for subject in (section.subjects if section else ())
            if subject.removed_on is None
        )
        subject_names = ", ".join(subject.name for subject in subjects)
        for term in view.terms:
            rows.append(
                {
                    "kind": {"WARRANTY": "Warranty", "SERVICE": "Service contract"}.get(
                        view.kind, "Contract"
                    ),
                    "name": view.name,
                    "vendor": view.vendor_name,
                    "number": view.number,
                    "subjects": subject_names,
                    "term": term.number,
                    "start_on": _date_label(term.start_on),
                    "end_on": _date_label(term.end_on) if term.end_on else "No end date",
                    "state": view.state.name.replace("_", " ").capitalize(),
                    "withheld": "Some details are not shown." if view.withheld else "",
                }
            )
            if len(rows) > MAX_REPORT_ROWS:
                raise ReportTooLarge("Narrow the filters and try again.")
    return rows


def render_csv(result):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    keys = [key for key, _label in result.columns]
    if result.note:
        writer.writerow([neutralize(result.note)])
    writer.writerow([label for _key, label in result.columns])
    for row in result.rows:
        writer.writerow([_csv_cell(result.kind, key, row.get(key)) for key in keys])
    if result.summaries:
        writer.writerow([])
        writer.writerow([f"Totals by {subject_label(result.scope).lower()}, done by and period"])
        writer.writerow(["Group", "Name", "Known total", "Records", "Unknown costs"])
        for row in result.summaries:
            writer.writerow(
                [
                    _summary_group_label(result.scope, row["group"]),
                    neutralize(str(row["name"])),
                    neutralize(_plain_money(row["known_total"])),
                    row["records"],
                    row["unknown"],
                ]
            )
    return output.getvalue().encode("utf-8")


def render_xlsx(result):
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Maintenance report")
    keys = [key for key, _label in result.columns]
    if result.note:
        sheet.append([neutralize(result.note)])
    sheet.append([label for _key, label in result.columns])
    for row in result.rows:
        values = []
        for key in keys:
            value = row.get(key, "")
            if result.kind == "costs" and key == "total" and value is None:
                value = ""
            values.append(
                value if isinstance(value, (int, float, Decimal)) else neutralize(str(value))
            )
        sheet.append(values)
    if result.summaries:
        sheet.append([])
        sheet.append([f"Totals by {subject_label(result.scope).lower()}, done by and period"])
        sheet.append(["Group", "Name", "Known total", "Records", "Unknown costs"])
        for row in result.summaries:
            sheet.append(
                [
                    _summary_group_label(result.scope, row["group"]),
                    neutralize(str(row["name"])),
                    row["known_total"],
                    row["records"],
                    row["unknown"],
                ]
            )
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _state_label(state):
    return rule_forms.STATE_LABELS.get(state, (state, "neutral"))[0]


def _date_label(value):
    return value.isoformat() if value else ""


def _datetime_label(value):
    return station_strftime(value, "%Y-%m-%d %H:%M")


def _summary_group_label(scope, group):
    if group == "subject":
        return subject_label(scope)
    return SUMMARY_GROUP_LABELS.get(group, group)


def _plain_money(value):
    places = max(2, -value.normalize().as_tuple().exponent)
    return f"{value:.{places}f}"


def _csv_cell(kind, key, value):
    if value is None:
        return ""
    if kind == "costs" and key == "total" and isinstance(value, Decimal):
        return neutralize(_plain_money(value))
    return neutralize(str(value))


def _due_basis(item):
    if item.result is None:
        return "Ended"
    parts = []
    for part in item.result.parts:
        if part.state == "not_due":
            continue
        if part.kind == "time":
            parts.append(f"Due {_date_label(part.due_on)}")
        elif part.due_value is not None:
            unit = "engine hours" if part.unit == "engine_hours" else part.unit
            current = "Unknown" if part.current_value is None else f"{part.current_value} {unit}"
            reading_date = f" on {_date_label(part.reading_on)}" if part.reading_on else ""
            parts.append(f"Due at {part.due_value} {unit}; current {current}{reading_date}")
        else:
            parts.append(part.next_action or "Usage reading is Unknown")
    return "; ".join(parts)
