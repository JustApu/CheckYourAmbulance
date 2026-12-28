"""Filtered vehicle-maintenance reports (SPEC 19.0.0 MRP-1 and RPT-2).

Reports are read-only projections of current rule state and the immutable work history. The
permission check lives here as well as at the page boundary, so an export cannot widen access.
The first implementation is vehicle-scoped. Equipment uses the same report contract when its
asset pages are integrated, while contract reports are supplied by the shared contract module.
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
from cya.maintenance import costs as work_costs
from cya.maintenance import rule_forms, work_forms
from cya.maintenance.access import has_group
from cya.maintenance.costs import GROUP as COSTS_GROUP
from cya.maintenance.due_list import current_versions, due_items, rule_items
from cya.maintenance.models import MaintenanceWorkVersion
from cya.maintenance.subjects import VEHICLE_SCOPE, SubjectScope  # noqa: F401
from cya.maintenance.vehicles import vehicles
from cya.routing.modules import module_is_subscribed
from cya.shell.templatetags.station_time import station_strftime

MAX_SOURCE_ROWS = 20_000
MAX_REPORT_ROWS = 5_000

REPORTS = ("due", "rules", "work", "costs")
DATE_RANGE_REVERSED = "DATE_RANGE_REVERSED"
SUMMARY_GROUP_LABELS = {"subject": "Vehicle", "performer": "Done by", "period": "Period"}
LABELS = {
    "due": "What is due",
    "rules": "Rules",
    "work": "Work history",
    "costs": "Costs by subject, vendor and period",
}
FILTERS = {
    "due": ("vehicle", "state"),
    "rules": ("vehicle", "state"),
    "work": ("vehicle", "vendor", "from", "to"),
    "costs": ("vehicle", "vendor", "from", "to"),
}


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


def _filters(kind, values):
    if not isinstance(values, dict) or set(values) - set(FILTERS[kind]):
        raise ReportError("INVALID_FILTER")
    cleaned = {}
    for key, value in values.items():
        if value in (None, ""):
            continue
        if not isinstance(value, str) or len(value) > 100:
            raise ReportError("INVALID_FILTER")
        if key == "vehicle":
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
            if value not in states:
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
    return REPORTS if has_group(user, scope.module, COSTS_GROUP) else REPORTS[:-1]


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


def _vehicle_names(organization_id, wanted=None):
    return {str(row.pk): row.display_name for row in vehicles(organization_id, wanted)}


def _due_rows(organization, scope, filters):
    if filters.get("vehicle") and not vehicles(str(organization.pk), {filters["vehicle"]}):
        raise ReportError("INVALID_FILTER")
    versions = current_versions(str(organization.pk)).filter(active=True)
    if filters.get("vehicle"):
        versions = versions.filter(rule__vehicle_id=filters["vehicle"])
    if versions.count() > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    rows = due_items(organization, vehicle_id=filters.get("vehicle"))
    if filters.get("state"):
        rows = [row for row in rows if row.state == filters["state"]]
    return [
        {
            "vehicle": row.vehicle.display_name,
            "rule": row.version.name,
            "state": _state_label(row.state),
            "due_on": _date_label(row.due_on),
            "due_basis": _due_basis(row),
        }
        for row in rows
    ]


def _rule_rows(organization, scope, filters):
    if filters.get("vehicle") and not vehicles(str(organization.pk), {filters["vehicle"]}):
        raise ReportError("INVALID_FILTER")
    versions = current_versions(str(organization.pk))
    if filters.get("vehicle"):
        versions = versions.filter(rule__vehicle_id=filters["vehicle"])
    if versions.count() > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    items = rule_items(
        organization,
        vehicle_ids={filters["vehicle"]} if filters.get("vehicle") else None,
    )
    items.sort(
        key=lambda item: (item.vehicle.display_name.casefold(), item.version.name.casefold())
    )
    if filters.get("state"):
        items = [item for item in items if item.state == filters["state"]]
    return [
        {
            "vehicle": item.vehicle.display_name,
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
    wanted = {filters["vehicle"]} if filters.get("vehicle") else None
    names = _vehicle_names(organization_id, wanted)
    if filters.get("vehicle") and filters["vehicle"] not in names:
        raise ReportError("INVALID_FILTER")
    query = (
        _current_work(organization_id)
        if current_only
        else MaintenanceWorkVersion.objects.filter(organization_id=organization_id)
        .select_related("work")
        .order_by("-performed_at", "work_id", "-revision")
    )
    query = query.filter(work__vehicle_id__in=names)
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
    if not isinstance(scope, SubjectScope):
        raise TypeError("reports require an explicit maintenance subject scope")
    if kind not in REPORTS:
        raise ReportError("UNKNOWN_REPORT")
    if kind not in available_reports(user, scope):
        raise ReportAccessDenied("REPORT_NOT_AVAILABLE")
    filters = _filters(kind, {} if filters is None else filters)
    if kind == "due":
        rows = _due_rows(user.organization, scope, filters)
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
            vehicle_name = names.get(str(version.work.vehicle_id))
            if vehicle_name is None:
                continue
            performed_at = version.performed_at.astimezone(zone)
            recorded_at = version.recorded_at.astimezone(zone)
            row = {
                "vehicle": vehicle_name,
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
                    ("subject", vehicle_name),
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
                    "vehicle": vehicle_name,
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
            scope, kind, filters, _COLUMNS[kind], tuple(rows), len(rows), unknown, grouped
        )
    if len(rows) > MAX_REPORT_ROWS:
        raise ReportTooLarge("Narrow the filters and try again.")
    return ReportResult(scope, kind, filters, _COLUMNS[kind], tuple(rows), len(rows))


def render_csv(result):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    keys = [key for key, _label in result.columns]
    writer.writerow([label for _key, label in result.columns])
    for row in result.rows:
        writer.writerow([_csv_cell(result.kind, key, row.get(key)) for key in keys])
    if result.summaries:
        writer.writerow([])
        writer.writerow(["Totals by vehicle, done by and period"])
        writer.writerow(["Group", "Name", "Known total", "Records", "Unknown costs"])
        for row in result.summaries:
            writer.writerow(
                [
                    SUMMARY_GROUP_LABELS.get(row["group"], row["group"]),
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
        sheet.append(["Totals by vehicle, done by and period"])
        sheet.append(["Group", "Name", "Known total", "Records", "Unknown costs"])
        for row in result.summaries:
            sheet.append(
                [
                    SUMMARY_GROUP_LABELS.get(row["group"], row["group"]),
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
