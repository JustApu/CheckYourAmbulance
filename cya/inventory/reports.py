"""Inventory reports and exports (SPEC 10.12 IRP-3, 14 RPT-2/RPT-3/RPT-8, issue #604).

Reports are read-only, role- and location-checked views over the inventory records their readers
may already see. A definition names the report kind, filters, columns, grouping and sort. The
same definition drives the screen and CSV/Excel exports. Exports are bounded and audited with
their filter, row count and outcome; there is no scheduled delivery (RPT-6).

Saved definitions live in ``saved_filter``. They are private unless shared with roles the owner
holds. Removing one deactivates it (IRP-6); no report data is stored in the definition.
"""

import csv
import datetime
import io
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.core.csv_safety import neutralize
from cya.core.models import AuditEvent
from cya.inventory import costs, holds, ledger, stock, suppliers, thresholds
from cya.inventory.access import current_role_ids
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryCountLine,
    InventoryDiscrepancy,
    InventoryReceiptLine,
    SavedFilter,
    StockBalance,
    StockHold,
    StockHoldEvent,
    StorageLocation,
    SupplierQuote,
)

MAX_SOURCE_ROWS = 20_000
MAX_REPORT_ROWS = 5_000
MAX_LOOKUPS = 50_000
MAX_SAVED_FILTERS = 500
MAX_SAVED_PER_USER = 50
SCREEN_ROWS = 200


class ReportError(ValueError):
    """A safe, correctable report request error."""


class ReportTooLarge(ReportError):
    """The bounded source read would be incomplete, so the report refuses it."""


class ReportAccessDenied(ReportError):
    """The user may not read this report kind."""


@dataclass(frozen=True)
class ReportResult:
    kind: str
    definition: dict
    columns: tuple[str, ...]
    rows: tuple[dict, ...]
    total: int
    truncated: bool

    @property
    def message(self):
        if self.truncated:
            return (
                f"Showing {len(self.rows)} of {self.total} rows. "
                "Narrow the filters or export the bounded result."
            )
        return f"{self.total} row{'s' if self.total != 1 else ''}."


def _columns(*pairs):
    return tuple(pairs)


# What must still come back, and the part of it that is late (PROP-14).
_ACCOUNTABLE_COLUMNS = _columns(
    ("assignee_kind", "Assignee type"),
    ("assignee", "Assignee"),
    ("holder_state", "Recipient status"),
    ("holder_outside", "Outside the agency"),
    ("asset_tag", "Asset"),
    ("item_internal_id", "Item ID"),
    ("item_name", "Item"),
    ("variant_internal_id", "Variant"),
    ("outstanding_quantity", "Outstanding"),
    ("unit", "Unit"),
    ("kind", "Kind"),
    ("assigned_at", "Assigned"),
    ("expected_return_on", "Expected return"),
    ("days_overdue", "Days overdue"),
    ("condition", "Condition"),
    ("home_location", "Home"),
    ("location", "Location"),
    ("custodian", "Custodian"),
    ("responsible", "Responsible"),
    ("outstanding_value", "Outstanding value"),
    ("outstanding_unknown", "Outstanding with unknown cost"),
)

COLUMNS = {
    "stock": _columns(
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("category", "Category"),
        ("location_path", "Location"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Quantity"),
        ("unit", "Unit"),
        ("usable_quantity", "Usable"),
        ("held_quantity", "Held"),
        ("unusable_reasons", "Unusable because"),
    ),
    "ledger": _columns(
        ("transaction_id", "Transaction"),
        ("transaction_type", "Type"),
        ("effective_at", "Effective"),
        ("recorded_at", "Recorded"),
        ("actor", "Actor"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("counterpart_path", "Other end"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Entered quantity"),
        ("unit", "Unit"),
        ("base_quantity", "Base quantity"),
        ("direction", "Direction"),
        ("destination", "Destination"),
        ("unit_cost", "Cost per base unit"),
        ("value", "Value"),
    ),
    "usage": _columns(
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("destination", "Destination"),
        ("quantity", "Entered quantity"),
        ("unit", "Unit"),
        ("base_quantity", "Base quantity used"),
        ("entries", "Withdrawals"),
        ("first_used", "First use"),
        ("last_used", "Last use"),
        ("unit_cost", "Cost per base unit"),
        ("value", "Value"),
    ),
    "replenishment": _columns(
        ("threshold_id", "Threshold"),
        ("scope", "Scope"),
        ("location_path", "Location"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("minimum", "Minimum"),
        ("target", "Target"),
        ("maximum", "Maximum"),
        ("usable", "Usable"),
        ("status", "Status"),
        ("suggested_quantity", "Suggested"),
        ("suggestion_kind", "Suggestion"),
        ("suggestion_sources", "Sources"),
        ("destination", "Destination"),
    ),
    "expiry": _columns(
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Quantity"),
        ("unit", "Unit"),
        ("days_to_expiry", "Days to expiry"),
        ("warning_days", "Warning interval"),
        ("status", "Status"),
    ),
    "lot_trace": _columns(
        ("effective_at", "Effective"),
        ("recorded_at", "Recorded"),
        ("transaction_type", "Type"),
        ("transaction_id", "Transaction"),
        ("actor", "Actor"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("counterpart_path", "Other end"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("base_quantity", "Base quantity"),
        ("quantity", "Entered quantity"),
        ("unit", "Unit"),
        ("destination", "Destination"),
        ("reason", "Reason"),
    ),
    "counts": _columns(
        ("count_id", "Count"),
        ("title", "Title"),
        ("kind", "Kind"),
        ("status", "Status"),
        ("scope_path", "Scope"),
        ("line_location", "Counted at"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("counted_quantity", "Counted"),
        ("finding", "Finding"),
        ("counter", "Counter"),
        ("counted_at", "Counted at"),
        ("expected_quantity", "Expected"),
        ("difference", "Difference"),
    ),
    "discrepancies": _columns(
        ("discrepancy_id", "Discrepancy"),
        ("kind", "Kind"),
        ("status", "Status"),
        ("summary", "Summary"),
        ("location_path", "Location"),
        ("item_internal_id", "Item ID"),
        ("variant_internal_id", "Variant"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Quantity"),
        ("assignee", "Assignee"),
        ("opened_at", "Opened"),
        ("dismissal_reason", "Dismissal reason"),
        ("source", "Source"),
    ),
    "valuation": _columns(
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Quantity"),
        ("known_quantity", "Known-cost quantity"),
        ("unknown_quantity", "Unknown-cost quantity"),
        ("known_value", "Known value"),
        ("complete", "Complete"),
    ),
    "supplier_prices": _columns(
        ("record_type", "Quoted or paid"),
        ("supplier", "Supplier"),
        ("item_internal_id", "Item ID"),
        ("variant_internal_id", "Variant"),
        ("supplier_item_code", "Supplier item code"),
        ("location_path", "Location"),
        ("price", "Quoted price per base unit"),
        ("unit_cost", "Paid unit cost"),
        ("quantity", "Paid quantity"),
        ("date", "Date"),
        ("source", "Receipt"),
    ),
    "losses": _columns(
        ("effective_at", "Effective"),
        ("transaction_id", "Transaction"),
        ("transaction_type", "Type"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("location_path", "Location"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
        ("quantity", "Quantity"),
        ("unit", "Unit"),
        ("reason", "Reason"),
        ("actor", "Actor"),
        ("unit_cost", "Cost per base unit"),
        ("value", "Value"),
    ),
    "user_activity": _columns(
        ("recorded_at", "When"),
        ("actor", "Actor"),
        ("action", "Action"),
        ("outcome", "Outcome"),
        ("reason_code", "Reason"),
        ("target_type", "Target type"),
        ("target_id", "Target"),
        ("correlation_id", "Correlation"),
    ),
    "property": _columns(
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("serial_number", "Serial"),
        ("make", "Make"),
        ("model", "Model"),
        ("status", "Status"),
        ("accountability", "Accountability"),
        ("condition", "Condition"),
        ("home_location", "Home"),
        ("location", "Location"),
        ("custodian", "Custodian"),
        ("responsible", "Responsible"),
        ("assignee", "Held by"),
        ("kind", "Assignment kind"),
        ("expected_return_on", "Expected return"),
        ("acquisition_cost", "Acquisition cost"),
        ("acquired_on", "Acquired"),
    ),
    "property_assignments": _columns(
        ("assignment_id", "Assignment"),
        ("assignee_kind", "Assignee type"),
        ("assignee", "Assignee"),
        ("holder_state", "Recipient status"),
        ("holder_outside", "Outside the agency"),
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("quantity", "Quantity"),
        ("kind", "Kind"),
        ("accountability", "Accountability"),
        ("home_location", "Home"),
        ("assigned_at", "Assigned"),
        ("expected_return_on", "Expected return"),
        ("returned_at", "Returned"),
        ("status", "Status"),
        ("overdue", "Overdue"),
        ("outstanding_quantity", "Outstanding"),
        ("issued_quantity", "Issued"),
        ("outstanding_value", "Outstanding value"),
        ("issued_value", "Issued value"),
        ("outstanding_unknown", "Outstanding with unknown cost"),
        ("issued_unknown", "Issued with unknown cost"),
    ),
    "property_accountable": _ACCOUNTABLE_COLUMNS,
    "property_overdue": _ACCOUNTABLE_COLUMNS,
    "property_permanent": _columns(
        ("assignee", "Issued to"),
        ("holder_state", "Recipient status"),
        ("holder_outside", "Outside the agency"),
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("issued_quantity", "Issued"),
        ("unit", "Unit"),
        ("assigned_at", "Assigned"),
        ("issued_at", "Permanently issued"),
        ("home_location", "Home"),
        ("issued_value", "Issued value"),
        ("issued_unknown", "Issued with unknown cost"),
    ),
    "property_recovery": _columns(
        ("recovery_id", "Recovery"),
        ("assignee", "Recipient"),
        ("holder_state", "Recipient status"),
        ("holder_outside", "Outside the agency"),
        ("cause", "Cause"),
        ("started_at", "Started"),
        ("leaves_on", "Leaves"),
        ("status", "Status"),
        ("ended_at", "Ended"),
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("home_location", "Home"),
        ("outstanding_quantity", "Outstanding"),
        ("recovered_quantity", "Recovered"),
        ("removed_quantity", "Permanently issued instead"),
        ("settled", "Settled"),
        ("disposition", "Exception"),
        ("reason", "Exception reason"),
    ),
    "property_incidents": _columns(
        ("incident_id", "Incident"),
        ("kind", "Kind"),
        ("status", "Status"),
        ("outcome", "Outcome"),
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("home_location", "Home"),
        ("assignee", "Assigned to"),
        ("custodian", "Custodian"),
        ("responsible", "Responsible"),
        ("reported_condition", "Reported condition"),
        ("condition", "Condition now"),
        ("description", "Description"),
        ("actor", "Reported by"),
        ("reported_at", "Reported"),
        ("resolved_by", "Resolved by"),
        ("resolved_at", "Resolved"),
        ("reason", "Resolution reason"),
    ),
    "property_audits": _columns(
        ("audit_id", "Audit"),
        ("audit_title", "Title"),
        ("audit_opened_at", "Opened"),
        ("status", "Audit status"),
        ("finding", "Finding"),
        ("asset_tag", "Asset"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("home_location", "Home"),
        ("expected_quantity", "Expected"),
        ("counted_quantity", "Counted"),
        ("location", "Found at"),
        ("assignee", "Found with"),
        ("condition", "Condition"),
        ("damaged", "Damaged"),
        ("note", "Note"),
        ("actor", "Auditor"),
        ("recorded_at", "Recorded"),
        ("outcome", "Reconciled as"),
        ("reason", "Reconciliation reason"),
    ),
    "property_entitlements": _columns(
        ("assignee", "Recipient"),
        ("holder_outside", "Outside the agency"),
        ("template", "Template"),
        ("item_internal_id", "Item ID"),
        ("item_name", "Item"),
        ("variant_internal_id", "Variant"),
        ("required", "Required"),
        ("allowed_quantity", "Allowed"),
        ("held_quantity", "Has"),
        ("due_quantity", "May be replaced"),
        ("missing_quantity", "Missing"),
        ("suggested_quantity", "Suggested issue"),
        ("status", "Status"),
    ),
}

REPORT_FILTERS = {
    "stock": ("location", "item", "variant", "category", "lot", "expiry_before", "as_of"),
    "ledger": ("location", "item", "variant", "lot", "transaction_type", "from", "to"),
    "usage": ("location", "item", "variant", "destination", "from", "to"),
    "replenishment": ("location", "item", "variant", "status"),
    "expiry": ("location", "item", "variant", "expiry_before", "status"),
    "lot_trace": ("lot", "item", "variant", "location", "from", "to"),
    "counts": ("location", "item", "variant", "status", "from", "to"),
    "discrepancies": ("location", "item", "variant", "status", "from", "to"),
    "valuation": ("location", "item", "variant", "lot", "expiry_before"),
    "supplier_prices": ("item", "variant", "supplier", "from", "to"),
    "losses": ("location", "item", "variant", "from", "to"),
    "user_activity": ("user", "action", "from", "to"),
    "property": ("location", "item", "variant", "holder", "status", "accountability", "condition"),
    "property_assignments": (
        "location",
        "item",
        "variant",
        "holder",
        "status",
        "accountability",
        "from",
        "to",
    ),
    "property_accountable": ("location", "item", "variant", "holder", "condition", "from", "to"),
    "property_overdue": ("location", "item", "variant", "holder", "condition", "from", "to"),
    "property_permanent": ("location", "item", "variant", "holder", "from", "to"),
    "property_recovery": ("location", "item", "variant", "holder", "status", "from", "to"),
    "property_incidents": (
        "location",
        "item",
        "variant",
        "holder",
        "status",
        "condition",
        "from",
        "to",
    ),
    "property_audits": (
        "location",
        "item",
        "variant",
        "holder",
        "status",
        "condition",
        "from",
        "to",
    ),
    "property_entitlements": ("item", "variant", "holder", "status"),
}

GROUPABLE = {
    "stock": (
        "item_internal_id",
        "variant_internal_id",
        "location_path",
        "category",
        "lot",
        "expiry",
    ),
    "ledger": ("transaction_type", "item_internal_id", "location_path", "actor", "direction"),
    "usage": ("item_internal_id", "variant_internal_id", "location_path", "destination"),
    "replenishment": ("status", "scope", "location_path", "item_internal_id", "suggestion_kind"),
    "expiry": ("status", "location_path", "item_internal_id", "warning_days"),
    "lot_trace": ("transaction_type", "item_internal_id", "location_path"),
    "counts": ("status", "kind", "scope_path", "line_location", "item_internal_id", "finding"),
    "discrepancies": ("kind", "status", "location_path", "item_internal_id", "assignee"),
    "valuation": ("location_path", "item_internal_id", "variant_internal_id"),
    "supplier_prices": ("record_type", "supplier", "item_internal_id"),
    "losses": ("transaction_type", "item_internal_id", "location_path", "reason"),
    "user_activity": ("actor", "action", "outcome", "target_type"),
    "property": (
        "status",
        "accountability",
        "condition",
        "home_location",
        "location",
        "custodian",
        "responsible",
        "assignee",
    ),
    "property_assignments": (
        "assignee_kind",
        "assignee",
        "kind",
        "accountability",
        "status",
        "home_location",
    ),
    "property_accountable": (
        "assignee_kind",
        "assignee",
        "item_internal_id",
        "home_location",
        "location",
        "responsible",
    ),
    "property_overdue": ("assignee_kind", "assignee", "item_internal_id", "home_location"),
    "property_permanent": ("assignee", "item_internal_id", "home_location"),
    "property_recovery": ("assignee", "status", "settled", "disposition", "home_location"),
    "property_incidents": ("kind", "status", "outcome", "item_internal_id", "home_location"),
    "property_audits": ("audit_id", "status", "finding", "outcome", "home_location"),
    "property_entitlements": ("assignee", "template", "item_internal_id", "status"),
}

DEFAULT_SORT = {
    "stock": "item_internal_id",
    "ledger": "effective_at",
    "usage": "base_quantity",
    "replenishment": "item_internal_id",
    "expiry": "expiry",
    "lot_trace": "effective_at",
    "counts": "counted_at",
    "discrepancies": "opened_at",
    "valuation": "known_value",
    "supplier_prices": "date",
    "losses": "effective_at",
    "user_activity": "recorded_at",
    "property": "asset_tag",
    "property_assignments": "assigned_at",
    "property_accountable": "assignee",
    "property_overdue": "expected_return_on",
    "property_permanent": "issued_at",
    "property_recovery": "started_at",
    "property_incidents": "reported_at",
    "property_audits": "recorded_at",
    "property_entitlements": "assignee",
}

LABELS = {
    "stock": "Current / as-of stock",
    "ledger": "Stock ledger",
    "usage": "Stock usage",
    "replenishment": "Replenishment",
    "expiry": "Expiry and warnings",
    "lot_trace": "Lot trace",
    "counts": "Counts",
    "discrepancies": "Discrepancies",
    "valuation": "Stock valuation",
    "supplier_prices": "Supplier prices (quoted and paid)",
    "losses": "Losses and disposals",
    "user_activity": "User activity",
    "property": "Accountable property",
    "property_assignments": "Property assignments (all history)",
    "property_accountable": "Property to be returned",
    "property_overdue": "Overdue property returns",
    "property_permanent": "Permanently issued property",
    "property_recovery": "Property recovery",
    "property_incidents": "Property incidents",
    "property_audits": "Property audit findings",
    "property_entitlements": "Entitlements",
}

DESCRIPTIONS = {
    "stock": "Stock groups at an effective instant, with usable and held quantities.",
    "ledger": "Posted ledger lines, with both ends of a transfer.",
    "usage": "Stock issued through withdrawals, grouped by item and destination.",
    "replenishment": "Threshold levels, status and suggested replenishment.",
    "expiry": "Stock with an expiration date, including warning intervals.",
    "lot_trace": "Every posted movement of one exact lot.",
    "counts": "Count lines, findings and the latest reconciliation result.",
    "discrepancies": "Stock differences and their current status.",
    "valuation": "Known and unknown cost value at locations with financial view.",
    "supplier_prices": "Quoted supplier prices and prices paid on receipts.",
    "losses": "Disposals and transit shortfalls, with reasons.",
    "user_activity": "Inventory audit actions by user (settings permission required).",
    "property": "Assets, where each is, who has it, its condition and its cost where permitted.",
    "property_assignments": "Every assignment, returned ones and inactive or outside people included.",
    "property_accountable": "What people, vehicles and places have now and must still return.",
    "property_overdue": "Property that should have come back before today.",
    "property_permanent": "Property issued for good. It is not expected back and is not overdue.",
    "property_recovery": "What was recovered from people who left, what is still out, and exceptions.",
    "property_incidents": "Reported loss, damage and malfunction, and how each ended.",
    "property_audits": "What each property audit found, and how each finding was reconciled.",
    "property_entitlements": "What active people should have, what they have and what is missing.",
}

REPORTS = {
    kind: {
        "label": LABELS[kind],
        "description": DESCRIPTIONS[kind],
        "columns": COLUMNS[kind],
        "filters": REPORT_FILTERS[kind],
        "groupable": GROUPABLE[kind],
    }
    for kind in LABELS
}
REPORT_KINDS = tuple(LABELS)


FINANCIAL_COLUMNS = {
    "ledger": frozenset({"unit_cost", "value"}),
    "usage": frozenset({"unit_cost", "value"}),
    "valuation": frozenset({"known_value"}),
    "supplier_prices": frozenset({"price", "unit_cost"}),
    "losses": frozenset({"unit_cost", "value"}),
    "property": frozenset({"acquisition_cost"}),
    "property_assignments": frozenset(
        {"outstanding_value", "issued_value", "outstanding_unknown", "issued_unknown"}
    ),
    "property_accountable": frozenset({"outstanding_value", "outstanding_unknown"}),
    "property_overdue": frozenset({"outstanding_value", "outstanding_unknown"}),
    "property_permanent": frozenset({"issued_value", "issued_unknown"}),
}


def _labels(kind):
    return dict(COLUMNS[kind])


def _all_keys(kind):
    return tuple(key for key, _label in COLUMNS[kind])


def _default_columns(kind):
    return _all_keys(kind)


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _date(value, code="INVALID_FILTER"):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        raise ReportError(code)
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ReportError(code) from None


def _end_of_day(day, zone):
    return datetime.datetime.combine(day, datetime.time.max, tzinfo=zone).astimezone(datetime.UTC)


def _start_of_day(day, zone):
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=zone).astimezone(datetime.UTC)


def _bounded(queryset, *, what="rows"):
    rows = list(queryset[: MAX_SOURCE_ROWS + 1])
    if len(rows) > MAX_SOURCE_ROWS:
        raise ReportTooLarge(
            f"Too many {what} to report in one pass. Narrow the filters and try again."
        )
    return rows


def _cost_result(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except costs.ReplayLimit as error:
        raise ReportTooLarge(
            "Too much cost history to report in one pass. Narrow the filters and try again."
        ) from error


def _matches(value, needle):
    if needle in (None, ""):
        return True
    return str(needle).casefold() in str(value or "").casefold()


def _exact(value, needle):
    if needle in (None, ""):
        return True
    return str(value or "") == str(needle)


class ReportContext:
    """The agency's lookup tables and the user's location-scoped access, loaded once."""

    def __init__(self, user):
        self.user = user
        self.organization = user.organization
        self.organization_id = str(user.organization_id)
        self.zone = ZoneInfo(self.organization.station_zone)
        self.today = stock.agency_today(self.organization)
        self.replay_budget = costs.ReplayBudget(MAX_LOOKUPS)
        self.locations = {}
        for row in _bounded(
            StorageLocation.objects.filter(organization_id=self.organization_id).order_by("id"),
            what="locations",
        ):
            self.locations[str(row.pk)] = row
        self.items = {}
        for row in _bounded(
            CatalogItem.objects.filter(organization_id=self.organization_id).order_by("id"),
            what="catalog items",
        ):
            self.items[str(row.pk)] = row
        self.variants = {}
        for row in _bounded(
            CatalogVariant.objects.filter(organization_id=self.organization_id).order_by("id"),
            what="catalog variants",
        ):
            self.variants[str(row.pk)] = row
        from cya.inventory.receiving import Access

        self.access = Access(user)
        self._viewable = {}
        self.paths = {}
        self.path_text = {}
        for pk in self.locations:
            self.paths[pk] = self._path(pk)
            self.path_text[pk] = " / ".join(self.paths[pk])

    def _path(self, pk):
        seen = set()
        names = []
        current = self.locations.get(str(pk))
        while current is not None and current.pk not in seen:
            seen.add(current.pk)
            names.append(current.name)
            current = self.locations.get(str(current.parent_id)) if current.parent_id else None
        return tuple(reversed(names))

    def location_path(self, pk):
        return self.path_text.get(str(pk), "")

    def item(self, pk):
        return self.items.get(str(pk)) if pk else None

    def variant(self, pk):
        return self.variants.get(str(pk)) if pk else None

    def viewable(self, permission="view_stock"):
        if permission not in self._viewable:
            self._viewable[permission] = {
                pk for pk in self.locations if self.access.may(permission, pk)
            }
        return self._viewable[permission]

    def location_fields(self, pk):
        row = self.locations.get(str(pk))
        return {
            "_location_id": str(pk),
            "location_path": self.location_path(pk),
            "location_kind": row.kind if row else "",
            "location_state": row.state if row else "",
        }

    def item_fields(self, item_id, variant_id=None):
        item = self.item(item_id)
        variant = self.variant(variant_id)
        return {
            "item_internal_id": item.internal_id if item else "",
            "item_name": item.name if item else "",
            "variant_internal_id": variant.internal_id if variant else "",
            "category": item.category if item else "",
            "unit": item.base_unit if item else "",
        }


def _financial_any(user):
    return suppliers.may_at_root(user, "financial_view") or _access_anywhere(user, "financial_view")


def _property_any(user):
    return suppliers.may_at_root(user, "property") or _access_anywhere(user, "property")


def _access_anywhere(user, permission):
    from cya.inventory.receiving import Access

    access = Access(user)
    return access.anywhere(permission)


def available_reports(user):
    """The report kinds this user may open at all (IAZ-5); row filtering still applies."""
    if not getattr(user, "active", False) or not user.organization.active:
        return {}
    has_stock = suppliers.may_at_root(user, "view_stock") or _access_anywhere(user, "view_stock")
    kinds = set()
    if has_stock:
        kinds.update(
            {
                "stock",
                "ledger",
                "usage",
                "expiry",
                "lot_trace",
                "counts",
                "discrepancies",
                "losses",
            }
        )
    if has_stock or thresholds.Visibility(user).may_enter():
        kinds.add("replenishment")
    if _financial_any(user):
        kinds.add("valuation")
    if financial_columns(user, "supplier_prices"):
        kinds.add("supplier_prices")
    if suppliers.may_at_root(user, "inventory_settings"):
        kinds.add("user_activity")
    if _property_any(user):
        kinds.update(kind for kind in LABELS if kind.split("_")[0] == "property")
    return {kind: LABELS[kind] for kind in LABELS if kind in kinds}


def financial_columns(user, kind):
    allowed = set(FINANCIAL_COLUMNS.get(kind, ()))
    if not allowed:
        return set()
    if kind == "supplier_prices":
        if suppliers.may_at_root(user, "financial_view"):
            return allowed
        return {"unit_cost"} if _financial_any(user) else set()
    return allowed if _financial_any(user) else set()


def columns_for(user, kind):
    if kind not in COLUMNS:
        raise ReportError("UNKNOWN_REPORT")
    hidden = set(FINANCIAL_COLUMNS.get(kind, ())) - financial_columns(user, kind)
    return tuple(key for key, _label in COLUMNS[kind] if key not in hidden)


def _clean_filter(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()[:200]


def normalize_definition(user, kind, raw):
    """Validate a report definition against what this user may see."""
    if kind not in COLUMNS:
        raise ReportError("UNKNOWN_REPORT")
    raw = raw or {}
    allowed = columns_for(user, kind)
    requested = raw.get("columns", ())
    if isinstance(requested, str):
        requested = [requested]
    selected = [key for key in allowed if key in set(requested)] or [
        key for key in _default_columns(kind) if key in allowed
    ]
    filters = {}
    raw_filters = raw.get("filters", {}) or {}
    for key in REPORT_FILTERS.get(kind, ()):
        if key in raw_filters:
            value = _clean_filter(raw_filters[key])
            if value:
                filters[key] = value
    group_by = _clean_filter(raw.get("group_by", ""))
    if group_by and group_by not in GROUPABLE.get(kind, ()):
        raise ReportError("INVALID_GROUPING")
    sort = _clean_filter(raw.get("sort", "")) or DEFAULT_SORT[kind]
    sortable = set(allowed) | {"count"}
    if sort not in sortable:
        raise ReportError("INVALID_SORT")
    direction = _clean_filter(raw.get("direction", "asc")).lower() or "asc"
    if direction not in {"asc", "desc"}:
        raise ReportError("INVALID_SORT")
    return {
        "kind": kind,
        "filters": filters,
        "columns": selected,
        "group_by": group_by,
        "sort": sort,
        "direction": direction,
    }


def _matching_item_ids(ctx, value):
    if not value:
        return None
    needle = str(value).casefold()
    return {
        pk
        for pk, item in ctx.items.items()
        if needle == pk.casefold()
        or needle in item.internal_id.casefold()
        or needle in item.name.casefold()
    }


def _matching_variant_ids(ctx, value):
    if not value:
        return None
    needle = str(value).casefold()
    return {
        pk
        for pk, variant in ctx.variants.items()
        if needle == pk.casefold() or needle in variant.internal_id.casefold()
    }


def _matching_category_item_ids(ctx, value):
    if not value:
        return None
    return {pk for pk, item in ctx.items.items() if _matches(item.category, value)}


def _matching_location_ids(ctx, value):
    if not value:
        return None
    return {
        pk for pk in ctx.locations if _matches(ctx.location_path(pk), value) or _exact(pk, value)
    }


def _filtered_stock_groups(ctx, filters):
    """Current stock groups with the indexed filters applied before the bounded read."""
    allowed = set(ctx.viewable())
    if filters.get("location"):
        matching = _matching_location_ids(ctx, filters["location"])
        allowed &= matching if matching is not None else set()
    queryset = StockBalance.objects.filter(
        organization_id=ctx.organization_id, quantity__gt=0, location_id__in=allowed
    )
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return []
        queryset = queryset.filter(variant_id__in=matching)
    if filters.get("category"):
        matching = _matching_category_item_ids(ctx, filters["category"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("lot"):
        queryset = queryset.filter(lot=filters["lot"])
    if filters.get("expiry_before"):
        queryset = queryset.filter(expiry__lte=_date(filters["expiry_before"]))
    balances = _bounded(
        queryset.select_related("item", "variant", "location").order_by("id"),
        what="stock groups",
    )
    held = holds.held_quantities(balances)
    inventory_days = stock.warning_intervals(ctx.organization_id)
    groups = []
    for balance in balances:
        held_quantity = held.get(str(balance.pk), 0)
        reasons = stock.unusable_reasons(
            expiry=balance.expiry,
            location_kind=balance.location.kind,
            today=ctx.today,
            held=held_quantity > 0,
        )
        groups.append(
            stock.StockGroup(
                balance_id=str(balance.pk),
                item=balance.item,
                variant=balance.variant,
                location=balance.location,
                lot=balance.lot,
                expiry=balance.expiry,
                quantity=balance.quantity,
                reasons=reasons,
                warning_days=stock.expiry_warning(
                    balance.expiry,
                    ctx.today,
                    item=balance.item,
                    inventory_days=inventory_days,
                ),
                held_quantity=held_quantity,
            )
        )
    return groups


def _resolve_item_id(ctx, value):
    if not value:
        return None
    for pk, item in ctx.items.items():
        if value == pk or value.casefold() in {item.internal_id.casefold(), item.name.casefold()}:
            return pk
    return None


def _resolve_location_id(ctx, value):
    if not value:
        return None
    for pk in ctx.locations:
        if value == pk or value == ctx.location_path(pk):
            return pk
    return None


def _apply_filters(rows, filters, zone):
    """Apply the common, validated filters to already bounded rows."""
    result = []
    zone_from = zone_to = None
    if filters.get("from"):
        zone_from = _start_of_day(_date(filters["from"]), zone)
    if filters.get("to"):
        zone_to = _end_of_day(_date(filters["to"]), zone)
    expiry_before = _date(filters["expiry_before"]) if filters.get("expiry_before") else None
    for row in rows:
        if filters.get("location") and not (
            _matches(row.get("location_path"), filters["location"])
            or _matches(row.get("line_location"), filters["location"])
            or _matches(row.get("home_location"), filters["location"])
            or _exact(row.get("_location_id"), filters["location"])
        ):
            continue
        if filters.get("item") and not (
            _matches(row.get("item_internal_id"), filters["item"])
            or _matches(row.get("item_name"), filters["item"])
        ):
            continue
        if filters.get("variant") and not _matches(
            row.get("variant_internal_id"), filters["variant"]
        ):
            continue
        if filters.get("category") and not _matches(row.get("category"), filters["category"]):
            continue
        if filters.get("lot") and not _exact(row.get("lot"), filters["lot"]):
            continue
        if filters.get("supplier") and not _matches(row.get("supplier"), filters["supplier"]):
            continue
        if filters.get("destination") and not _matches(
            row.get("destination"), filters["destination"]
        ):
            continue
        if filters.get("holder") and not any(
            _matches(row.get(key), filters["holder"])
            for key in ("assignee", "custodian", "responsible")
        ):
            continue
        if filters.get("condition") and not _matches(row.get("condition"), filters["condition"]):
            continue
        if filters.get("accountability") and not _matches(
            row.get("accountability"), filters["accountability"]
        ):
            continue
        if filters.get("status") and not _exact(row.get("status"), filters["status"]):
            continue
        if filters.get("transaction_type") and not _exact(
            row.get("transaction_type"), filters["transaction_type"]
        ):
            continue
        if filters.get("action") and not _matches(row.get("action"), filters["action"]):
            continue
        if filters.get("user") and not _matches(row.get("actor"), filters["user"]):
            continue
        if expiry_before is not None:
            expiry = row.get("expiry")
            if isinstance(expiry, str) and expiry:
                expiry = _date(expiry)
            if not isinstance(expiry, datetime.date) or expiry > expiry_before:
                continue
        instant = row.get("_instant")
        if isinstance(instant, datetime.date) and not isinstance(instant, datetime.datetime):
            instant = datetime.datetime.combine(instant, datetime.time.min, tzinfo=datetime.UTC)
        if zone_from is not None and (instant is None or instant < zone_from):
            continue
        if zone_to is not None and (instant is None or instant > zone_to):
            continue
        result.append(row)
    return result


def _as_of_parents(ctx, as_of):
    """Location parents at ``as_of`` from their immutable post-action events."""
    from cya.inventory.models import StorageLocationEvent

    end = _end_of_day(as_of, ctx.zone)
    parents = {
        pk: (str(row.parent_id) if row.parent_id else None) for pk, row in ctx.locations.items()
    }
    events = _bounded(
        StorageLocationEvent.objects.filter(
            organization_id=ctx.organization_id, recorded_at__lte=end
        ).order_by("location_id", "sequence"),
        what="location history",
    )
    for event in events:
        parents[str(event.location_id)] = (
            str(event.parent_id_at_time) if event.parent_id_at_time else None
        )
    return parents


def _held_as_of(ctx, rows, as_of):
    """Held quantities at ``as_of`` from hold placements and events, by group key."""
    if not rows:
        return {}
    end = _end_of_day(as_of, ctx.zone)
    keys = {}
    for row in rows:
        key = ledger.group_key(
            item_id=row["_item_id"],
            variant_id=row["_variant_id"],
            location_id=row["_location_id"],
            lot=row["lot"],
            expiry=row["expiry"],
        )
        row["_group_key"] = key
        keys[key] = row
    balances = {
        row.group_key: row
        for row in StockBalance.objects.filter(
            organization_id=ctx.organization_id, group_key__in=keys
        )
    }
    item_ids = {row["_item_id"] for row in rows}
    balance_ids = {str(row.pk) for row in balances.values()}
    hold_rows = _bounded(
        StockHold.objects.filter(
            organization_id=ctx.organization_id,
            recorded_at__lte=end,
            item_id__in=item_ids,
        )
        .filter(
            Q(target_kind__in=("ITEM", "LOT"))
            | Q(target_kind="QUANTITY", balance_id__in=balance_ids)
        )
        .select_related("location", "balance"),
        what="stock holds",
    )
    events = _bounded(
        StockHoldEvent.objects.filter(hold__in=hold_rows, recorded_at__lte=end).order_by(
            "hold_id", "sequence"
        ),
        what="stock hold events",
    )
    by_hold = {}
    for event in events:
        by_hold.setdefault(str(event.hold_id), []).append(event)
    agency_signatures = set()
    location_signatures = {}
    quantity_held = {}
    for hold in hold_rows:
        history = by_hold.get(str(hold.pk), ())
        if hold.target_kind == "QUANTITY":
            used = sum(
                event.quantity or 0
                for event in history
                if event.event_type in {"RELEASED", "DISPOSED", "UNRESTORED"}
            ) - sum(event.quantity or 0 for event in history if event.event_type == "RESTORED")
            outstanding = max(0, (hold.quantity or 0) - used)
            if outstanding > 0 and hold.balance_id:
                balance_id = str(hold.balance_id)
                quantity_held[balance_id] = quantity_held.get(balance_id, 0) + outstanding
            continue
        if any(event.event_type == "RELEASED" for event in history):
            continue
        variant_id = str(hold.variant_id) if hold.variant_id else None
        if hold.target_kind == "LOT":
            signature = ("LOT", str(hold.item_id), variant_id, hold.lot)
        else:
            signature = ("ITEM", str(hold.item_id), variant_id)
        if hold.scope == "AGENCY":
            agency_signatures.add(signature)
        elif hold.location_id:
            location_signatures.setdefault(str(hold.location_id), set()).add(signature)
    parents = _as_of_parents(ctx, as_of) if agency_signatures or location_signatures else {}
    ancestors = {}
    for pk in ctx.locations:
        seen = set()
        current = pk
        while current is not None and current not in seen:
            seen.add(current)
            current = parents.get(current)
        ancestors[pk] = seen
    held = {}
    for key, row in keys.items():
        balance = balances.get(key)
        quantity = quantity_held.get(str(balance.pk), 0) if balance else 0
        item_id = row["_item_id"]
        variant_id = row["_variant_id"]
        lot = row["lot"]
        candidates = {
            ("ITEM", item_id, None),
            ("ITEM", item_id, variant_id),
            ("LOT", item_id, None, lot),
            ("LOT", item_id, variant_id, lot),
        }
        covered = bool(candidates & agency_signatures)
        if not covered:
            for location_id in ancestors.get(row["_location_id"], ()):
                if candidates & location_signatures.get(location_id, set()):
                    covered = True
                    break
        held[key] = row["quantity"] if covered else min(row["quantity"], quantity)
    return held


def _stock_rows(ctx, filters):
    as_of = _date(filters["as_of"]) if filters.get("as_of") else None
    if as_of is not None:
        end = _end_of_day(as_of, ctx.zone)
        allowed = set(ctx.viewable())
        if filters.get("location"):
            matching = _matching_location_ids(ctx, filters["location"])
            allowed &= matching if matching is not None else set()
        queryset = ledger.posted_lines().filter(
            organization_id=ctx.organization_id,
            location_id__in=allowed,
            effective_at__lte=end,
        )
        if filters.get("item"):
            matching = _matching_item_ids(ctx, filters["item"])
            if not matching:
                return []
            queryset = queryset.filter(item_id__in=matching)
        if filters.get("variant"):
            matching = _matching_variant_ids(ctx, filters["variant"])
            if not matching:
                return []
            queryset = queryset.filter(variant_id__in=matching)
        if filters.get("category"):
            matching = _matching_category_item_ids(ctx, filters["category"])
            if not matching:
                return []
            queryset = queryset.filter(item_id__in=matching)
        if filters.get("lot"):
            queryset = queryset.filter(lot=filters["lot"])
        if filters.get("expiry_before"):
            queryset = queryset.filter(expiry__lte=_date(filters["expiry_before"]))
        lines = _bounded(
            queryset.select_related("item", "variant", "location").order_by("id"),
            what="ledger lines",
        )
        totals = {}
        identities = {}
        for line in lines:
            key = (
                str(line.item_id),
                str(line.variant_id) if line.variant_id else None,
                str(line.location_id),
                line.lot,
                line.expiry,
            )
            totals[key] = totals.get(key, 0) + line.base_quantity
            identities[key] = line
        rows = []
        for key, quantity in totals.items():
            if quantity <= 0:
                continue
            line = identities[key]
            location = ctx.locations.get(key[2])
            row = {
                **ctx.item_fields(key[0], key[1]),
                **ctx.location_fields(key[2]),
                "lot": key[3],
                "expiry": key[4],
                "quantity": quantity,
                "unit": line.item.base_unit if line.item_id else "",
                "_item_id": key[0],
                "_variant_id": key[1],
                "_instant": end,
            }
            rows.append(row)
        held = _held_as_of(ctx, rows, as_of)
        for row in rows:
            location = ctx.locations.get(row["_location_id"])
            held_quantity = held.get(row["_group_key"], 0)
            reasons = stock.unusable_reasons(
                expiry=row["expiry"],
                location_kind=location.kind if location else "",
                today=as_of,
                held=held_quantity > 0,
            )
            group = stock.StockGroup(
                balance_id=row["_group_key"],
                item=ctx.item(row["_item_id"]),
                variant=ctx.variant(row["_variant_id"]),
                location=location,
                lot=row["lot"],
                expiry=row["expiry"],
                quantity=row["quantity"],
                reasons=reasons,
                held_quantity=held_quantity,
            )
            row["usable_quantity"] = group.available_quantity
            row["held_quantity"] = held_quantity
            row["unusable_reasons"] = ", ".join(group.reason_labels)
        return rows
    groups = _filtered_stock_groups(ctx, filters)
    rows = []
    for group in groups:
        rows.append(
            {
                **ctx.item_fields(group.item.pk, group.variant.pk if group.variant else None),
                **ctx.location_fields(group.location.pk),
                "lot": group.lot,
                "expiry": group.expiry,
                "quantity": group.quantity,
                "unit": group.item.base_unit,
                "usable_quantity": group.available_quantity,
                "held_quantity": group.held_quantity,
                "unusable_reasons": ", ".join(group.reason_labels),
                "_instant": timezone.now(),
            }
        )
    return rows


def _ledger_rows(ctx, filters, *, types=None):
    queryset = ledger.posted_lines().filter(
        organization_id=ctx.organization_id,
        location_id__in=ctx.viewable(),
    )
    transaction_type = types or filters.get("transaction_type")
    if transaction_type:
        if isinstance(transaction_type, str):
            transaction_type = [transaction_type]
        queryset = queryset.filter(ledger_transaction__transaction_type__in=transaction_type)
    if filters.get("location"):
        matching = _matching_location_ids(ctx, filters["location"])
        if not matching:
            return []
        queryset = queryset.filter(location_id__in=matching)
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return []
        queryset = queryset.filter(variant_id__in=matching)
    if filters.get("lot"):
        queryset = queryset.filter(lot=filters["lot"])
    if filters.get("destination"):
        queryset = queryset.filter(
            Q(ledger_transaction__destination_text__icontains=filters["destination"])
            | Q(ledger_transaction__destination__icontains=filters["destination"])
        )
    if filters.get("from"):
        start = _start_of_day(_date(filters["from"]), ctx.zone)
        queryset = queryset.filter(ledger_transaction__effective_at__gte=start)
    if filters.get("to"):
        end = _end_of_day(_date(filters["to"]), ctx.zone)
        queryset = queryset.filter(ledger_transaction__effective_at__lte=end)
    lines = _bounded(
        queryset.select_related(
            "ledger_transaction",
            "ledger_transaction__actor_user",
            "item",
            "variant",
            "location",
            "counterpart_location",
            "unit_conversion",
        ).order_by("effective_at", "ledger_transaction_id", "line_number"),
        what="ledger lines",
    )
    line_values = (
        _cost_result(
            costs.line_values,
            ctx.organization_id,
            lines,
            limit=MAX_SOURCE_ROWS,
            budget=ctx.replay_budget,
        )
        if _financial_any(ctx.user)
        else {}
    )
    rows = []
    for line in lines:
        transaction = line.ledger_transaction
        cost_value = line_values.get(str(line.pk))
        unit_cost = ""
        value = ""
        if cost_value is not None and ctx.access.may("financial_view", str(line.location_id)):
            unit_cost = cost_value / abs(line.base_quantity) if line.base_quantity else ""
            value = cost_value
        actor = transaction.actor_user
        row = {
            "transaction_id": str(transaction.pk),
            "transaction_type": transaction.transaction_type,
            "effective_at": transaction.effective_at,
            "recorded_at": transaction.recorded_at,
            "actor": actor.display_name or actor.email if actor else "",
            **ctx.item_fields(line.item_id, line.variant_id),
            **ctx.location_fields(line.location_id),
            "counterpart_path": (
                ctx.location_path(line.counterpart_location_id)
                if line.counterpart_location_id
                else ""
            ),
            "lot": line.lot,
            "expiry": line.expiry,
            "quantity": line.quantity,
            "unit": line.unit,
            "base_quantity": line.base_quantity,
            "direction": "IN" if line.base_quantity >= 0 else "OUT",
            "destination": transaction.destination_text or transaction.destination or "",
            "reason": transaction.reason,
            "unit_cost": unit_cost,
            "value": value,
            "_instant": transaction.effective_at,
        }
        rows.append(row)
    return rows


def _usage_rows(ctx, filters):
    ledger_filters = {**filters, "transaction_type": "WITHDRAWAL"}
    rows = _ledger_rows(ctx, ledger_filters)
    grouped = OrderedDict()
    for row in rows:
        key = (
            row["item_internal_id"],
            row["variant_internal_id"],
            row["location_path"],
            row["destination"],
            row["unit"],
            row["_location_id"],
        )
        if key not in grouped:
            grouped[key] = {
                "item_internal_id": row["item_internal_id"],
                "item_name": row["item_name"],
                "variant_internal_id": row["variant_internal_id"],
                "location_path": row["location_path"],
                "destination": row["destination"],
                "quantity": 0,
                "unit": row["unit"],
                "base_quantity": 0,
                "entries": 0,
                "first_used": row["effective_at"],
                "last_used": row["effective_at"],
                "unit_cost": "",
                "value": "",
                "_location_id": row["_location_id"],
                "_instant": row["_instant"],
                "_costs": [],
            }
        target = grouped[key]
        target["quantity"] += row["quantity"]
        target["base_quantity"] += abs(row["base_quantity"])
        target["entries"] += 1
        target["first_used"] = min(target["first_used"], row["effective_at"])
        target["last_used"] = max(target["last_used"], row["effective_at"])
        if row["value"] != "":
            target["_costs"].append(row["value"])
    for row in grouped.values():
        costs_seen = row.pop("_costs")
        if costs_seen and len(costs_seen) == row["entries"]:
            row["value"] = sum(costs_seen, Decimal("0"))
            if row["base_quantity"]:
                row["unit_cost"] = row["value"] / row["base_quantity"]
        row["first_used"] = row["first_used"]
        row["last_used"] = row["last_used"]
    return list(grouped.values())


def _expiry_rows(ctx, filters):
    groups = _filtered_stock_groups(ctx, filters)
    rows = []
    for group in groups:
        if group.expiry is None:
            continue
        days = (group.expiry - ctx.today).days
        status = "EXPIRED" if days < 0 else "WARNING" if group.warning_days else "OK"
        rows.append(
            {
                **ctx.item_fields(group.item.pk, group.variant.pk if group.variant else None),
                **ctx.location_fields(group.location.pk),
                "lot": group.lot,
                "expiry": group.expiry,
                "quantity": group.quantity,
                "unit": group.item.base_unit,
                "days_to_expiry": days,
                "warning_days": group.warning_days or "",
                "status": status,
                "_instant": timezone.now(),
            }
        )
    return rows


def _lot_trace_rows(ctx, filters):
    lot = filters.get("lot")
    if not lot:
        raise ReportError("LOT_REQUIRED")
    rows = _ledger_rows(ctx, {**filters, "lot": lot})
    for row in rows:
        row["reason"] = row.get("reason", "")
    return rows


def _replenishment_rows(ctx, filters):
    states, _visibility = thresholds.states_for(ctx.user)
    if len(states) > MAX_SOURCE_ROWS:
        raise ReportTooLarge("Too many thresholds to report. Narrow the filters and try again.")
    _short, suggestions = thresholds.suggest(ctx.user)
    by_threshold = {}
    for suggestion in suggestions:
        key = str(suggestion.state.threshold.pk)
        entry = by_threshold.setdefault(
            key, {"quantity": 0, "kinds": set(), "sources": set(), "destination": ""}
        )
        entry["quantity"] += suggestion.quantity
        entry["kinds"].add(suggestion.kind)
        entry["sources"].add(suggestion.source.name if suggestion.source else "Purchase")
        if suggestion.destination is not None:
            entry["destination"] = suggestion.destination.name
    rows = []
    for state in states:
        threshold = state.threshold
        suggestion = by_threshold.get(str(threshold.pk), {})
        location_path = (
            ctx.location_path(threshold.location_id) if threshold.location_id else "Agency"
        )
        rows.append(
            {
                "threshold_id": str(threshold.pk),
                "scope": threshold.scope,
                "location_path": location_path,
                "_location_id": str(threshold.location_id) if threshold.location_id else "",
                "item_internal_id": threshold.item.internal_id,
                "item_name": threshold.item.name,
                "variant_internal_id": (threshold.variant.internal_id if threshold.variant else ""),
                "minimum": state.minimum,
                "target": state.target,
                "maximum": state.maximum,
                "usable": state.usable,
                "status": state.status or "CLEARED",
                "suggested_quantity": suggestion.get("quantity", 0),
                "suggestion_kind": ", ".join(sorted(suggestion.get("kinds", ()))),
                "suggestion_sources": ", ".join(sorted(suggestion.get("sources", ()))),
                "destination": suggestion.get("destination", ""),
                "_instant": timezone.now(),
            }
        )
    return rows


def _counts_rows(ctx, filters):
    from cya.inventory.models import InventoryCountLineResult

    allowed = set(ctx.viewable())
    if filters.get("location"):
        matching = _matching_location_ids(ctx, filters["location"])
        allowed &= matching if matching is not None else set()
    queryset = InventoryCountLine.objects.filter(
        organization_id=ctx.organization_id,
        location_id__in=allowed,
    )
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return []
        queryset = queryset.filter(variant_id__in=matching)
    if filters.get("status"):
        queryset = queryset.filter(count__status=filters["status"])
    if filters.get("from"):
        queryset = queryset.filter(counted_at__gte=_start_of_day(_date(filters["from"]), ctx.zone))
    if filters.get("to"):
        queryset = queryset.filter(counted_at__lte=_end_of_day(_date(filters["to"]), ctx.zone))
    lines = _bounded(
        queryset.select_related(
            "count", "count__location", "location", "item", "variant", "counter"
        ).order_by("-counted_at", "-id"),
        what="count lines",
    )
    latest = {}
    results = _bounded(
        InventoryCountLineResult.objects.filter(line__in=lines)
        .select_related("reconciliation")
        .order_by("line_id", "-reconciliation__run_number"),
        what="count reconciliation results",
    )
    for result in results:
        latest.setdefault(str(result.line_id), result)
    rows = []
    for line in lines:
        result = latest.get(str(line.pk))
        rows.append(
            {
                "count_id": str(line.count_id),
                "title": line.count.title,
                "kind": line.count.kind,
                "status": line.count.status,
                "scope_path": ctx.location_path(line.count.location_id),
                "line_location": ctx.location_path(line.location_id),
                "_location_id": str(line.location_id),
                **ctx.item_fields(line.item_id, line.variant_id),
                "lot": line.lot,
                "expiry": line.expiry,
                "counted_quantity": line.counted_quantity,
                "finding": line.finding,
                "counter": line.counter.display_name or line.counter.email,
                "counted_at": line.counted_at,
                "expected_quantity": result.expected_quantity if result else "",
                "difference": result.difference if result else "",
                "_instant": line.counted_at,
            }
        )
    return rows


def _discrepancy_rows(ctx, filters):
    allowed = set(ctx.viewable())
    if filters.get("location"):
        matching = _matching_location_ids(ctx, filters["location"])
        allowed &= matching if matching is not None else set()
    queryset = InventoryDiscrepancy.objects.filter(
        organization_id=ctx.organization_id,
        location_id__in=allowed,
    )
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return []
        queryset = queryset.filter(variant_id__in=matching)
    if filters.get("status"):
        queryset = queryset.filter(status=filters["status"])
    if filters.get("from"):
        queryset = queryset.filter(opened_at__gte=_start_of_day(_date(filters["from"]), ctx.zone))
    if filters.get("to"):
        queryset = queryset.filter(opened_at__lte=_end_of_day(_date(filters["to"]), ctx.zone))
    rows_for = _bounded(
        queryset.select_related(
            "item", "variant", "assignee", "source_transaction", "source_count_line"
        ).order_by("-opened_at", "-id"),
        what="discrepancies",
    )
    rows = []
    for row in rows_for:
        source = ""
        if row.source_transaction_id:
            source = str(row.source_transaction_id)
        elif row.source_count_line_id:
            source = f"count line {row.source_count_line_id}"
        elif row.source_audit_finding_id:
            source = f"audit finding {row.source_audit_finding_id}"
        rows.append(
            {
                "discrepancy_id": str(row.pk),
                "kind": row.kind,
                "status": row.status,
                "summary": row.summary,
                **ctx.location_fields(row.location_id),
                **ctx.item_fields(row.item_id, row.variant_id),
                "lot": row.lot,
                "expiry": row.expiry,
                "quantity": row.quantity,
                "assignee": (
                    row.assignee.display_name or row.assignee.email if row.assignee else ""
                ),
                "opened_at": row.opened_at,
                "dismissal_reason": row.dismissal_reason,
                "source": source,
                "_instant": row.opened_at,
            }
        )
    return rows


def _valuation_rows(ctx, filters):
    allowed = set(ctx.viewable("financial_view"))
    if filters.get("location"):
        matching = _matching_location_ids(ctx, filters["location"])
        allowed &= matching if matching is not None else set()
    queryset = StockBalance.objects.filter(
        organization_id=ctx.organization_id,
        quantity__gt=0,
        location_id__in=allowed,
    )
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return []
        queryset = queryset.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return []
        queryset = queryset.filter(variant_id__in=matching)
    if filters.get("lot"):
        queryset = queryset.filter(lot=filters["lot"])
    if filters.get("expiry_before"):
        queryset = queryset.filter(expiry__lte=_date(filters["expiry_before"]))
    balances = _bounded(
        queryset.select_related("item", "variant", "location").order_by("id"),
        what="stock groups",
    )
    rows = []
    replays = {}
    for balance in balances:
        group_value = _cost_result(
            costs.group_value,
            balance,
            replays,
            limit=MAX_SOURCE_ROWS,
            budget=ctx.replay_budget,
        )
        rows.append(
            {
                **ctx.item_fields(balance.item_id, balance.variant_id),
                **ctx.location_fields(balance.location_id),
                "lot": balance.lot,
                "expiry": balance.expiry,
                "quantity": balance.quantity,
                "known_quantity": group_value.known_quantity,
                "unknown_quantity": group_value.unknown_quantity,
                "known_value": group_value.known,
                "complete": group_value.complete,
                "_instant": timezone.now(),
            }
        )
    return rows


def _supplier_price_rows(ctx, filters):
    rows = []
    quoted = suppliers.may_at_root(ctx.user, "financial_view")
    quote_rows = SupplierQuote.objects.filter(organization_id=ctx.organization_id)
    if quoted:
        if filters.get("item"):
            matching = _matching_item_ids(ctx, filters["item"])
            if not matching:
                return rows
            quote_rows = quote_rows.filter(supplier_item__item_id__in=matching)
        if filters.get("variant"):
            matching = _matching_variant_ids(ctx, filters["variant"])
            if not matching:
                return rows
            quote_rows = quote_rows.filter(supplier_item__variant_id__in=matching)
        if filters.get("supplier"):
            quote_rows = quote_rows.filter(
                supplier_item__supplier__name__icontains=filters["supplier"]
            )
        if filters.get("from"):
            quote_rows = quote_rows.filter(quoted_on__gte=_date(filters["from"]))
        if filters.get("to"):
            quote_rows = quote_rows.filter(quoted_on__lte=_date(filters["to"]))
        quotes = _bounded(
            quote_rows.select_related(
                "supplier_item__supplier", "supplier_item__item", "supplier_item__variant"
            ).order_by("quoted_on", "id"),
            what="supplier quotes",
        )
        for quote in quotes:
            link = quote.supplier_item
            instant = datetime.datetime.combine(
                quote.quoted_on, datetime.time.min, tzinfo=ctx.zone
            ).astimezone(datetime.UTC)
            rows.append(
                {
                    "record_type": "QUOTED",
                    "supplier": link.supplier.name,
                    "item_internal_id": link.item.internal_id,
                    "item_name": link.item.name,
                    "variant_internal_id": link.variant.internal_id if link.variant else "",
                    "supplier_item_code": link.supplier_item_code,
                    "location_path": "",
                    "price": quote.price,
                    "unit_cost": "",
                    "quantity": "",
                    "date": quote.quoted_on,
                    "source": "",
                    "_instant": instant,
                }
            )
    financial_locations = ctx.viewable("financial_view")
    paid_rows = InventoryReceiptLine.objects.filter(
        organization_id=ctx.organization_id,
        unit_cost__isnull=False,
        location_id__in=ctx.viewable(),
        receipt__status="POSTED",
    )
    if filters.get("item"):
        matching = _matching_item_ids(ctx, filters["item"])
        if not matching:
            return rows
        paid_rows = paid_rows.filter(item_id__in=matching)
    if filters.get("variant"):
        matching = _matching_variant_ids(ctx, filters["variant"])
        if not matching:
            return rows
        paid_rows = paid_rows.filter(variant_id__in=matching)
    if filters.get("supplier"):
        paid_rows = paid_rows.filter(receipt__supplier__name__icontains=filters["supplier"])
    if filters.get("from"):
        paid_rows = paid_rows.filter(receipt__received_on__gte=_date(filters["from"]))
    if filters.get("to"):
        paid_rows = paid_rows.filter(receipt__received_on__lte=_date(filters["to"]))
    paid = _bounded(
        paid_rows.select_related(
            "receipt", "receipt__supplier", "item", "variant", "location"
        ).order_by("receipt__received_on", "id"),
        what="paid prices",
    )
    for line in paid:
        if str(line.location_id) not in financial_locations:
            continue
        receipt = line.receipt
        instant = datetime.datetime.combine(
            receipt.received_on, datetime.time.min, tzinfo=ctx.zone
        ).astimezone(datetime.UTC)
        rows.append(
            {
                "record_type": "PAID",
                "supplier": receipt.supplier.name if receipt.supplier else "",
                "item_internal_id": line.item.internal_id,
                "item_name": line.item.name,
                "variant_internal_id": line.variant.internal_id if line.variant else "",
                "supplier_item_code": "",
                "location_path": ctx.location_path(line.location_id),
                "_location_id": str(line.location_id),
                "price": "",
                "unit_cost": line.unit_cost,
                "quantity": line.quantity,
                "date": receipt.received_on,
                "source": str(receipt.pk),
                "_instant": instant,
            }
        )
    return rows


def _loss_rows(ctx, filters):
    return _ledger_rows(ctx, filters, types=("DISPOSITION", "TRANSIT_SHORTFALL"))


def _user_activity_queryset(organization_id):
    from cya.inventory.registry import AUDIT_TARGET_MODELS

    target_types = set(AUDIT_TARGET_MODELS)
    return (
        AuditEvent.objects.filter(organization_id=organization_id)
        .filter(
            Q(target_type__in=target_types)
            | Q(action__startswith="INVENTORY_")
            | Q(action__startswith="CATALOG_")
            | Q(action__startswith="STOCK_")
            | Q(action__startswith="PROPERTY_")
        )
        .exclude(action__contains="COST")
        .exclude(action__contains="QUOTE")
    )


def _user_activity_rows(ctx, filters):
    if not suppliers.may_at_root(ctx.user, "inventory_settings"):
        return []
    queryset = _user_activity_queryset(ctx.organization_id)
    if filters.get("action"):
        queryset = queryset.filter(action__icontains=filters["action"])
    if filters.get("user"):
        queryset = queryset.filter(
            Q(actor_user__display_name__icontains=filters["user"])
            | Q(actor_user__email__icontains=filters["user"])
        )
    if filters.get("from"):
        queryset = queryset.filter(recorded_at__gte=_start_of_day(_date(filters["from"]), ctx.zone))
    if filters.get("to"):
        queryset = queryset.filter(recorded_at__lte=_end_of_day(_date(filters["to"]), ctx.zone))
    events = _bounded(
        queryset.select_related("actor_user").order_by("-recorded_at", "-id"),
        what="audit events",
    )
    rows = []
    for event in events:
        actor = event.actor_user
        rows.append(
            {
                "recorded_at": event.recorded_at,
                "actor": actor.display_name or actor.email if actor else "",
                "action": event.action,
                "outcome": event.outcome,
                "reason_code": event.reason_code or "",
                "target_type": event.target_type or "",
                "target_id": str(event.target_id) if event.target_id else "",
                "correlation_id": str(event.correlation_id),
                "_instant": event.recorded_at,
            }
        )
    return rows


def latest_user_activity(user, *, limit=3):
    """Return a small current-permission-filtered activity preview for IRP-2."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("activity preview limit must be between 1 and 20")
    if "user_activity" not in available_reports(user):
        return ()
    events = (
        _user_activity_queryset(user.organization_id)
        .select_related("actor_user")
        .order_by("-recorded_at", "-id")[:limit]
    )
    return tuple(
        {
            "recorded_at": event.recorded_at,
            "actor": event.actor_user.display_name or event.actor_user.email
            if event.actor_user
            else "",
            "action": event.action,
            "outcome": event.outcome,
        }
        for event in events
    )


def _property_source(name):
    """A source of ``property_reports``, which builds on this module's helpers."""

    def rows(ctx, filters):
        from cya.inventory import property_reports

        return getattr(property_reports, name)(ctx, filters)

    return rows


SOURCES = {
    "stock": _stock_rows,
    "ledger": _ledger_rows,
    "usage": _usage_rows,
    "replenishment": _replenishment_rows,
    "expiry": _expiry_rows,
    "lot_trace": _lot_trace_rows,
    "counts": _counts_rows,
    "discrepancies": _discrepancy_rows,
    "valuation": _valuation_rows,
    "supplier_prices": _supplier_price_rows,
    "losses": _loss_rows,
    "user_activity": _user_activity_rows,
    "property": _property_source("property_rows"),
    "property_assignments": _property_source("assignment_rows"),
    "property_accountable": _property_source("accountable_rows"),
    "property_overdue": _property_source("overdue_rows"),
    "property_permanent": _property_source("permanent_rows"),
    "property_recovery": _property_source("recovery_rows"),
    "property_incidents": _property_source("incident_rows"),
    "property_audits": _property_source("audit_rows"),
    "property_entitlements": _property_source("entitlement_rows"),
}


def _sort_value(value):
    if value is None:
        return (2, "")
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, int | float | Decimal):
        return (0, value)
    if isinstance(value, datetime.datetime | datetime.date):
        return (0, value.isoformat())
    return (1, str(value).casefold())


def _group(rows, definition):
    group_by = definition["group_by"]
    columns = list(definition["columns"])
    if group_by and group_by not in columns:
        columns.insert(0, group_by)
    if not group_by:
        return columns, list(rows)
    work_columns = list(columns)
    sort = definition["sort"]
    if sort != "count" and sort not in work_columns:
        work_columns.append(sort)
    grouped = OrderedDict()
    for row in rows:
        key = row.get(group_by)
        if key in (None, ""):
            bucket_key = ("__blank__",)
            display = "(none)"
        else:
            bucket_key = ("__value__", key)
            display = key
        bucket = grouped.setdefault(bucket_key, {"rows": [], "key": key})
        bucket["rows"].append(row)
    result = []
    for display, bucket in grouped.items():
        members = bucket["rows"]
        aggregated = {group_by: display, "count": len(members)}
        for column in work_columns:
            if column == group_by:
                continue
            values = [row.get(column) for row in members]
            nonblank = [value for value in values if value not in (None, "")]
            if nonblank and all(
                isinstance(value, int | float | Decimal) and not isinstance(value, bool)
                for value in nonblank
            ):
                aggregated[column] = sum(
                    nonblank,
                    Decimal("0") if any(isinstance(value, Decimal) for value in nonblank) else 0,
                )
            else:
                unique = {str(value) for value in nonblank}
                aggregated[column] = nonblank[0] if len(unique) == 1 and nonblank else ""
        result.append(aggregated)
    if "count" not in columns:
        columns.append("count")
    return columns, result


def _sort(rows, definition, columns, sortable):
    sort = definition["sort"]
    if sort != "count" and sort not in sortable:
        sort = columns[0] if columns else "count"
    reverse = definition["direction"] == "desc"
    return sorted(
        rows,
        key=lambda row: _sort_value(row.get(sort)),
        reverse=reverse,
    )


def run_report(user, kind, raw_definition=None, *, now=None):
    """Run one bounded, permission-filtered report; never writes."""
    if kind not in available_reports(user):
        raise ReportAccessDenied(kind)
    definition = normalize_definition(user, kind, raw_definition)
    ctx = ReportContext(user)
    rows = SOURCES[kind](ctx, definition["filters"])
    rows = _apply_filters(rows, definition["filters"], ctx.zone)
    columns, rows = _group(rows, definition)
    rows = _sort(rows, definition, columns, set(columns_for(user, kind)))
    total = len(rows)
    truncated = total > MAX_REPORT_ROWS
    return ReportResult(
        kind=kind,
        definition=definition,
        columns=tuple(columns),
        rows=tuple(rows[:MAX_REPORT_ROWS]),
        total=total,
        truncated=truncated,
    )


def render_csv(columns, rows, labels=None):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([neutralize(_text(row.get(column, ""))) for column in columns])
    return output.getvalue().encode("utf-8")


def _sheet_title(value):
    title = str(value or "report")
    for character in "\\/*?[]:":
        title = title.replace(character, "-")
    return title[:31] or "report"


def render_xlsx(columns, rows, *, sheet_name="report", in_memory=False):
    """One worksheet with the selected columns; formula cells are neutralized (RPT-2)."""
    if in_memory:
        return _render_xlsx_memory(columns, rows, sheet_name)
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(_sheet_title(sheet_name))
    sheet.append(list(columns))
    for row in rows:
        sheet.append([neutralize(_text(row.get(column, ""))) for column in columns])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _render_xlsx_memory(columns, rows, sheet_name):
    """A minimal XLSX writer for read-only frames, which forbid openpyxl temp files."""
    import zipfile
    from xml.sax.saxutils import escape, quoteattr

    def cell(reference, value):
        text = escape(neutralize(_text(value)))
        return f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'

    def column_name(number):
        name = ""
        while number:
            number, remainder = divmod(number - 1, 26)
            name = chr(65 + remainder) + name
        return name

    all_rows = [list(columns)] + [[row.get(column, "") for column in columns] for row in rows]
    xml_rows = []
    for row_number, values in enumerate(all_rows, start=1):
        cells = "".join(
            cell(f"{column_name(number)}{row_number}", value)
            for number, value in enumerate(values, start=1)
        )
        xml_rows.append(f'<row r="{row_number}">{cells}</row>')
    worksheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(xml_rows)}</sheetData></worksheet>"
    )
    name = quoteattr(_sheet_title(sheet_name))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name={name} sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        archive.writestr("xl/worksheets/sheet1.xml", worksheet)
    return output.getvalue()


# Saved report definitions ---------------------------------------------------------------------


def _run(context, command_type, request, build):
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def _clean_name(value):
    if not isinstance(value, str):
        raise CommandRefused("INVALID_SAVED_FILTER_NAME")
    name = " ".join(value.split())
    if not name or len(name) > 120 or any(ord(char) < 32 for char in name):
        raise CommandRefused("INVALID_SAVED_FILTER_NAME")
    return name


def _shared_roles(actor, value):
    if value in (None, ""):
        return []
    if not isinstance(value, list | tuple) or len(value) > 20:
        raise CommandRefused("INVALID_SHARED_ROLES")
    roles = {str(role) for role in value}
    if not roles <= set(current_role_ids(actor.user)):
        raise CommandRefused("INVALID_SHARED_ROLES")
    return sorted(roles)


def save_filter(
    *,
    name,
    report_kind,
    definition,
    shared_roles=(),
    filter_id=None,
    revision=None,
    **context,
):
    """Create, update or share a saved report definition (IRP-3, RPT-3)."""
    if report_kind not in COLUMNS:
        raise CommandRefused("UNKNOWN_REPORT")
    request = {
        "name": name,
        "report_kind": report_kind,
        "definition": definition,
        "shared_roles": list(shared_roles),
        "filter_id": filter_id,
        "revision": revision,
    }
    response_id = filter_id or new_id()
    response_revision = (revision + 1) if filter_id is not None and revision is not None else 1
    if filter_id is not None and revision is None:
        response_revision = None

    def build(actor):
        if report_kind not in available_reports(actor.user):
            raise CommandDenied(actor)
        clean_name = _clean_name(name)
        clean_definition = normalize_definition(actor.user, report_kind, definition)
        clean_roles = _shared_roles(actor, shared_roles)
        prior = None
        if filter_id is not None:
            existing = SavedFilter.objects.filter(
                organization_id=context["organization_id"],
                pk=filter_id,
                owner=actor.user,
            ).first()
            if existing is not None:
                prior = {
                    "filter_id": str(existing.pk),
                    "name": existing.name,
                    "report_kind": existing.report_kind,
                    "definition": existing.definition,
                    "shared_roles": existing.shared_roles,
                    "active": existing.active,
                    "revision": existing.revision,
                }

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=context["organization_id"])
            if filter_id is None:
                if (
                    SavedFilter.objects.filter(
                        organization_id=context["organization_id"],
                        owner=current.user,
                        active=True,
                    ).count()
                    >= MAX_SAVED_PER_USER
                ):
                    raise CommandRefused("SAVED_FILTER_LIMIT")
                if SavedFilter.objects.filter(
                    organization_id=context["organization_id"],
                    owner=current.user,
                    name=clean_name,
                    active=True,
                ).exists():
                    raise CommandRefused("SAVED_FILTER_NAME_EXISTS")
                SavedFilter.objects.create(
                    id=response_id,
                    organization_id=context["organization_id"],
                    owner=current.user,
                    name=clean_name,
                    report_kind=report_kind,
                    definition=clean_definition,
                    shared_roles=clean_roles,
                    created_at=receipt.recorded_at,
                    updated_at=receipt.recorded_at,
                )
                return
            row = (
                SavedFilter.objects.select_for_update()
                .filter(
                    organization_id=context["organization_id"],
                    pk=filter_id,
                    owner=current.user,
                    active=True,
                )
                .first()
            )
            if row is None:
                raise CommandRefused("SAVED_FILTER_NOT_FOUND")
            if revision is None or row.revision != revision:
                raise CommandRefused("STALE_REVISION")
            if (
                SavedFilter.objects.filter(
                    organization_id=context["organization_id"],
                    owner=current.user,
                    name=clean_name,
                    active=True,
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SAVED_FILTER_NAME_EXISTS")
            row.name = clean_name
            row.report_kind = report_kind
            row.definition = clean_definition
            row.shared_roles = clean_roles
            row.revision += 1
            row.updated_at = receipt.recorded_at
            row.save(
                update_fields=[
                    "name",
                    "report_kind",
                    "definition",
                    "shared_roles",
                    "revision",
                    "updated_at",
                ]
            )

        return Plan(
            response_body={
                "filter_id": response_id,
                "name": clean_name,
                "report_kind": report_kind,
                "revision": response_revision,
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=str(context["organization_id"]),
            prior_snapshot=({"schema_version": 1, "values": prior} if prior is not None else None),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "filter_id": response_id,
                    "name": clean_name,
                    "report_kind": report_kind,
                    "definition": clean_definition,
                    "shared_roles": clean_roles,
                },
            },
        )

    return _run(context, "INVENTORY_SAVED_FILTER_SAVE", request, build)


def remove_filter(*, filter_id, revision=None, **context):
    """Deactivate a saved definition; Inventory records are never hard-deleted (IRP-6)."""
    request = {"filter_id": filter_id, "revision": revision}

    def build(actor):
        existing = SavedFilter.objects.filter(
            organization_id=context["organization_id"], pk=filter_id, owner=actor.user
        ).first()
        prior = None
        if existing is not None:
            prior = {
                "filter_id": str(existing.pk),
                "name": existing.name,
                "report_kind": existing.report_kind,
                "definition": existing.definition,
                "shared_roles": existing.shared_roles,
                "active": existing.active,
                "revision": existing.revision,
            }

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=context["organization_id"])
            row = (
                SavedFilter.objects.select_for_update()
                .filter(
                    organization_id=context["organization_id"],
                    pk=filter_id,
                    owner=current.user,
                    active=True,
                )
                .first()
            )
            if row is None:
                raise CommandRefused("SAVED_FILTER_NOT_FOUND")
            if revision is None or row.revision != revision:
                raise CommandRefused("STALE_REVISION")
            row.active = False
            row.revision += 1
            row.updated_at = receipt.recorded_at
            row.save(update_fields=["active", "revision", "updated_at"])

        return Plan(
            response_body={"filter_id": str(filter_id), "removed": True},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=str(context["organization_id"]),
            prior_snapshot=({"schema_version": 1, "values": prior} if prior is not None else None),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "filter_id": str(filter_id),
                    "removed": True,
                    "revision": (revision + 1) if revision is not None else None,
                },
            },
        )

    return _run(context, "INVENTORY_SAVED_FILTER_REMOVE", request, build)


def _visible_saved_filter_queryset(user):
    visibility = Q(owner=user)
    for role in set(current_role_ids(user)):
        visibility |= Q(shared_roles__contains=role)
    return (
        SavedFilter.objects.filter(organization_id=user.organization_id, active=True)
        .filter(visibility)
        .select_related("owner")
    )


def visible_saved_filters(user):
    """Active saved definitions owned by or shared with this user, bounded."""
    rows = list(
        _visible_saved_filter_queryset(user).order_by("name", "id")[: MAX_SAVED_FILTERS + 1]
    )
    if len(rows) > MAX_SAVED_FILTERS:
        raise ReportTooLarge("Too many saved report definitions.")
    return rows


def saved_filter_for(user, filter_id):
    if not isinstance(filter_id, str):
        return None
    try:
        canonical_id(filter_id)
    except ValueError:
        return None
    return _visible_saved_filter_queryset(user).filter(pk=filter_id).first()


def definition_for_saved(user, saved):
    """A saved definition normalized for the current viewer's permissions."""
    return normalize_definition(user, saved.report_kind, saved.definition)


def report_kinds(user):
    """Alias for the report kinds visible to this user."""
    return available_reports(user)


def build_report(user, kind, definition=None, **kwargs):
    """Alias for ``run_report`` used by callers that build a report."""
    return run_report(user, kind, definition, **kwargs)
