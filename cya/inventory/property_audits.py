"""Accountable property audits and their reconciliation (SPEC 10.13 PROP-10, PROP-11, PROP-12,
IAZ-2, IAZ-5, DSC-1; issue #616).

**Scope.** An audit covers the accountable property whose *home location* is its scope home
location or beneath it (``None``: the whole agency), optionally narrowed by exactly one of a
category (exact), a physical location (an asset's location, or a quantity assignment to that
location, within its subtree), a vehicle (an open assignment to it, or its exact text when the
agency has no vehicle checks), a custodian (an asset's custodian or a quantity assignment's
recipient) or a responsible party (an asset's). Opening, finishing and cancelling need *property*
at the scope home location (PROP-10, IAZ-2); so does seeing the audit (IAZ-5).

**Expected.** Opening snapshots each in-scope asset that is in service or out of service, with its
recorded location, custodian, responsible party and open assignment, and each open returnable
quantity assignment with its outstanding quantity (PROP-5). Permanently issued, retired and
written-off property is not expected (PROP-6). At most 2,000 entries (``AUDIT_SCOPE_TOO_LARGE``).

**Findings.** Auditors record findings together (``PROPERTY_AUDIT_RECORD``), each needing
*property* at its subject's home location. A finding is replaced, never edited. Its kind is
derived: ``UNEXPECTED`` when its subject was not expected; otherwise ``DAMAGED``,
``WRONG_ASSIGNMENT`` (found at another location or with another holder than recorded),
``QUANTITY_SHORT`` or ``QUANTITY_OVER``, or ``FOUND_OK``. A quantity assignment not expected is
``UNEXPECTED`` with its counted quantity if it is open and returnable with some outstanding
(otherwise ``ASSIGNMENT_NOT_OPEN``). A condition recorded for an asset is the
asset's own ``CONDITION_CHANGED`` event of the same command (PROP-12); a quantity has none.

**Finishing** writes ``MISSING`` for each expected entry left without a current finding and opens
one ``PROPERTY_FINDING`` discrepancy per current finding that needs attention, at its subject's
home location (DSC-1, AC-52 (6)). The discrepancy is then managed like any other, with *adjust*
there (IAZ-2).

**Reconciling** a finding (``PROPERTY_AUDIT_RECONCILE_FINDING``) records what was done: the
record was right, the records were corrected through their own workflow (an asset event,
assignment event or incident of the same subject, linked), or no action, with a reason. It needs
*property* at the scope home location and *adjust* at the finding's home location, as working its
discrepancy does (IAZ-2). Nothing here reassigns, moves, returns or writes off anything (PROP-11).

**Schedules** (``PROPERTY_AUDIT_SCHEDULE_SET`` and ``_STOP``) recur every N days, weeks or months
from an anchor date, one per scope. Due and overdue are derived on read; condition_notices
sends the reminders.

Kept apart from possession verification (PROP-8, #614): nothing here reads or writes
acknowledgments, and a finding is never a recipient's confirmation.
"""

import calendar
import dataclasses
import datetime
from zoneinfo import ZoneInfo

from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Collate

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import conditions, discrepancies
from cya.inventory import property as assets
from cya.inventory.access import resolve_access
from cya.inventory.assignment import latest_event, still_open
from cya.inventory.models import (
    AUDIT_ATTENTION_KINDS,
    AUDIT_INTERVAL_UNITS,
    AUDIT_OUTCOMES,
    MAX_ASSIGNMENT_VEHICLE_TEXT,
    MAX_AUDIT_CATEGORY,
    MAX_AUDIT_EXPECTED,
    MAX_AUDIT_FINDINGS,
    MAX_AUDIT_INTERVAL,
    MAX_AUDIT_NOTE,
    MAX_AUDIT_TITLE,
    PROPERTY_OUTSTANDING_STATUSES,
    PropertyAsset,
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyAudit,
    PropertyAuditEvent,
    PropertyAuditExpected,
    PropertyAuditFinding,
    PropertyAuditResolution,
    PropertyAuditSchedule,
    PropertyAuditScheduleEvent,
    PropertyIncident,
    Recipient,
    StorageLocation,
)
from cya.inventory.receiving import Access, _revision, _run

OPEN = "PROPERTY_AUDIT_OPEN"
RECORD = "PROPERTY_AUDIT_RECORD"
FINISH = "PROPERTY_AUDIT_FINISH"
CANCEL = "PROPERTY_AUDIT_CANCEL"
RECONCILE = "PROPERTY_AUDIT_RECONCILE_FINDING"
SCHEDULE_SET = "PROPERTY_AUDIT_SCHEDULE_SET"
SCHEDULE_STOP = "PROPERTY_AUDIT_SCHEDULE_STOP"
COMMAND_TYPES = (OPEN, RECORD, FINISH, CANCEL, RECONCILE, SCHEDULE_SET, SCHEDULE_STOP)
TARGET = "PROPERTY_AUDIT"
SCHEDULE_TARGET = "PROPERTY_AUDIT_SCHEDULE"
MAX_QUANTITY = 10_000_000
RETURNABLE_KINDS = ("TEMPORARY", "INDEFINITE")
MAX_REASON = 2000
SCOPE_KEYS = (
    "home_location_id",
    "category",
    "location_id",
    "vehicle_id",
    "vehicle_text",
    "custodian_id",
    "responsible_id",
)
NARROWINGS = ("category", "location", "vehicle", "custodian", "responsible")
LINK_KINDS = ("asset_event", "assignment_event", "incident")
KIND_LABELS = {
    "FOUND_OK": "Found as recorded",
    "UNEXPECTED": "Unexpected",
    "DAMAGED": "Damaged",
    "WRONG_ASSIGNMENT": "Wrong place or holder",
    "QUANTITY_SHORT": "Quantity short",
    "QUANTITY_OVER": "Quantity over",
    "MISSING": "Missing",
}


# Access ---------------------------------------------------------------------------------------


def may_at(access, permission, location_id):
    """``permission`` at a location, or at the agency root for ``None``."""
    if location_id is None:
        return resolve_access(
            role_ids=access.roles,
            permission=permission,
            location_path=(None,),
            entries=access.entries,
        ).allowed
    return access.may(permission, location_id)


def may_view(access, row):
    """An audit or schedule is seen, and run, with property at its scope home (IAZ-2, IAZ-5)."""
    return may_at(access, "property", row.home_location_id)


def may_see(access, home_location_id):
    """An expected entry or finding is shown with property at its subject's home (IAZ-5)."""
    return access.may("property", home_location_id)


def _subtree(access, location_id):
    """The known location ids at or beneath ``location_id`` (every one for ``None``)."""
    if location_id is None:
        return set(access.parents)
    wanted = str(location_id)
    return {pk for pk in access.parents if wanted in access._path(pk)}


# Values ---------------------------------------------------------------------------------------


def _id(value, code):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise CommandRefused(code)
    try:
        return canonical_id(value)
    except (TypeError, ValueError) as error:
        raise CommandRefused(code) from error


def _text(value, limit, code, *, multiline=False):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise CommandRefused(code)
    if not multiline and ("\n" in value or "\r" in value):
        raise CommandRefused(code)
    if assets.CONTROL.search(value.replace("\n", "").replace("\r", "").replace("\t", "")):
        raise CommandRefused(code)
    return value.strip()


def _scope(org_id, values):
    """The scope columns from ``values``, checked (``INVALID_SCOPE``)."""
    if not isinstance(values, dict) or set(values) - set(SCOPE_KEYS):
        raise CommandRefused("INVALID_SCOPE")
    home_id = _id(values.get("home_location_id"), "INVALID_SCOPE")
    scope = {
        "home_location": assets._home(org_id, home_id) if home_id else None,
        "category": _text(values.get("category"), MAX_AUDIT_CATEGORY, "INVALID_SCOPE"),
        "location": None,
        "vehicle_id": None,
        "vehicle_text": _text(
            values.get("vehicle_text"), MAX_ASSIGNMENT_VEHICLE_TEXT, "INVALID_SCOPE"
        ),
        "custodian": None,
        "responsible": None,
    }
    location_id = _id(values.get("location_id"), "INVALID_SCOPE")
    if location_id:
        scope["location"] = StorageLocation.objects.filter(
            organization_id=org_id, pk=location_id
        ).first()
        if scope["location"] is None:
            raise CommandRefused("INVALID_SCOPE")
    vehicle_id = _id(values.get("vehicle_id"), "INVALID_SCOPE")
    if vehicle_id:
        from cya.vehicle_checks.facade import vehicle_contexts

        if str(vehicle_id) not in vehicle_contexts(org_id, [vehicle_id]):
            raise CommandRefused("INVALID_SCOPE")
        scope["vehicle_id"] = vehicle_id
    for field in ("custodian", "responsible"):
        recipient_id = _id(values.get(f"{field}_id"), "INVALID_SCOPE")
        if recipient_id:
            scope[field] = Recipient.objects.filter(organization_id=org_id, pk=recipient_id).first()
            if scope[field] is None:
                raise CommandRefused("INVALID_SCOPE")
    if sum(1 for name in NARROWINGS if narrowing(scope, name)) > 1:
        raise CommandRefused("INVALID_SCOPE")
    return scope


def narrowing(scope, name):
    """Whether ``scope`` (a dict of scope fields, or a row) narrows by ``name``."""

    def get(field):
        return scope[field] if isinstance(scope, dict) else getattr(scope, field)

    if name == "category":
        return bool(get("category"))
    if name == "vehicle":
        vehicle_id = scope.get("vehicle_id") if isinstance(scope, dict) else scope.vehicle_id
        return vehicle_id is not None or bool(get("vehicle_text"))
    return get(name) is not None


def _scope_of(row):
    return {
        **{field: getattr(row, field) for field in NARROWINGS if field != "vehicle"},
        "vehicle_id": row.vehicle_id,
        "home_location": row.home_location,
        "vehicle_text": row.vehicle_text,
    }


def scope_values(row):
    """The scope as the history records it."""
    return {
        "home_location_id": _text_id(row.home_location_id),
        "category": row.category,
        "location_id": _text_id(row.location_id),
        "vehicle_id": _text_id(row.vehicle_id),
        "vehicle_text": row.vehicle_text,
        "custodian_id": _text_id(row.custodian_id),
        "responsible_id": _text_id(row.responsible_id),
    }


def _text_id(value):
    return None if value is None else str(value)


def _instant(value):
    if value is None:
        return None
    return value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def header_values(row):
    """The audit's header as its history records it."""
    return {
        "status": row.status,
        "revision": row.revision,
        "title": row.title,
        **scope_values(row),
        "schedule_id": _text_id(row.schedule_id),
        "due_on": row.due_on.isoformat() if row.due_on else None,
        "opened_by_id": str(row.opened_by_id),
        "opened_at": _instant(row.opened_at),
        "finished_by_id": _text_id(row.finished_by_id),
        "finished_at": _instant(row.finished_at),
        "cancelled_by_id": _text_id(row.cancelled_by_id),
        "cancelled_at": _instant(row.cancelled_at),
        "cancel_reason": row.cancel_reason,
    }


def _today(user, instant):
    return instant.astimezone(ZoneInfo(user.organization.station_zone)).date()


# Expected -------------------------------------------------------------------------------------


@dataclasses.dataclass
class Entry:
    """One expected subject before it is written."""

    asset: object = None
    assignment: object = None
    open_assignment: object = None
    outstanding: int | None = None

    @property
    def subject(self):
        return self.asset if self.asset is not None else self.assignment


def expected_entries(org_id, access, scope):
    """What an audit of ``scope`` expects now: assets, then quantity assignments (PROP-10).

    The scope is filtered in the database and each read is bounded to one past the cap, so an
    over-large scope is refused (``AUDIT_SCOPE_TOO_LARGE``) without reading it all; the quantity
    assignments are not read once the assets alone are over the cap."""
    homes = _subtree(access, scope["home_location"].pk if scope["home_location"] else None)
    places = _subtree(access, scope["location"].pk) if scope["location"] else None
    limit = MAX_AUDIT_EXPECTED
    found = []
    asset_rows = _asset_candidates(org_id, scope, homes, places, limit + 1)
    if len(asset_rows) > limit:
        raise CommandRefused("AUDIT_SCOPE_TOO_LARGE")
    open_by_asset = {
        str(row.asset_id): row
        for row in still_open(
            PropertyAssignment.objects.filter(organization_id=org_id, asset__in=asset_rows)
        )
    }
    for asset in asset_rows:
        held = open_by_asset.get(str(asset.pk))
        if _matches(scope, places, asset=asset, assignment=held):
            found.append(Entry(asset=asset, open_assignment=held))
    for assignment in _quantity_candidates(org_id, scope, homes, places, limit + 1 - len(found)):
        outstanding = assignment.latest_outstanding if assignment.has_event else assignment.quantity
        if _matches(scope, places, assignment=assignment):
            found.append(Entry(assignment=assignment, outstanding=outstanding))
    if len(found) > limit:
        raise CommandRefused("AUDIT_SCOPE_TOO_LARGE")
    return found


def _asset_candidates(org_id, scope, homes, places, limit):
    """At most ``limit`` outstanding assets of ``scope``, the scope applied in the database
    (``_matches`` still checks each one)."""
    rows = PropertyAsset.objects.filter(
        organization_id=org_id,
        status__in=PROPERTY_OUTSTANDING_STATUSES,
        home_location_id__in=homes,
    )
    if scope["category"]:
        rows = rows.alias(scope_category=Collate("item__category", "utf8mb4_bin")).filter(
            scope_category=scope["category"]
        )
    if scope["location"] is not None:
        rows = rows.filter(location_id__in=places)
    if scope["vehicle_id"] is not None or scope["vehicle_text"]:
        held = still_open(PropertyAssignment.objects.filter(asset=OuterRef("pk")))
        if scope["vehicle_id"] is not None:
            held = held.filter(vehicle_id=scope["vehicle_id"])
        if scope["vehicle_text"]:
            held = held.alias(scope_vehicle=Collate("vehicle_text", "utf8mb4_bin")).filter(
                scope_vehicle=scope["vehicle_text"]
            )
        rows = rows.filter(Exists(held))
    if scope["custodian"] is not None:
        rows = rows.filter(custodian_id=scope["custodian"].pk)
    if scope["responsible"] is not None:
        rows = rows.filter(responsible_id=scope["responsible"].pk)
    return list(rows.select_related("item").order_by("asset_tag", "id")[:limit])


def _quantity_candidates(org_id, scope, homes, places, limit):
    """At most ``limit`` open returnable quantity assignments of ``scope`` with some outstanding,
    the latest event's outstanding quantity read in the same query (no per-row read)."""
    if limit <= 0 or scope["responsible"] is not None:
        return []
    events = PropertyAssignmentEvent.objects.filter(assignment=OuterRef("pk"))
    rows = (
        still_open(
            PropertyAssignment.objects.filter(
                organization_id=org_id,
                asset__isnull=True,
                kind__in=RETURNABLE_KINDS,
                home_location_id__in=homes,
            )
        )
        .annotate(
            has_event=Exists(events),
            latest_outstanding=Subquery(
                events.order_by("-sequence").values("outstanding_quantity")[:1]
            ),
        )
        .filter(Q(has_event=True, latest_outstanding__gt=0) | Q(has_event=False, quantity__gt=0))
    )
    if scope["category"]:
        rows = rows.alias(scope_category=Collate("item__category", "utf8mb4_bin")).filter(
            scope_category=scope["category"]
        )
    if scope["location"] is not None:
        rows = rows.filter(location_id__in=places)
    if scope["vehicle_id"] is not None:
        rows = rows.filter(vehicle_id=scope["vehicle_id"])
    if scope["vehicle_text"]:
        rows = rows.alias(scope_vehicle=Collate("vehicle_text", "utf8mb4_bin")).filter(
            scope_vehicle=scope["vehicle_text"]
        )
    if scope["custodian"] is not None:
        rows = rows.filter(recipient_id=scope["custodian"].pk)
    return list(rows.select_related("item").order_by("home_location_id", "item_id", "id")[:limit])


def _matches(scope, places, *, asset=None, assignment=None):
    item = (asset or assignment).item
    if scope["category"] and item.category != scope["category"]:
        return False
    if scope["location"] is not None:
        where = asset.location_id if asset is not None else assignment.location_id
        if where is None or str(where) not in places:
            return False
    if scope["vehicle_id"] is not None or scope["vehicle_text"]:
        if assignment is None:
            return False
        if scope["vehicle_id"] is not None and assignment.vehicle_id != scope["vehicle_id"]:
            return False
        if scope["vehicle_text"] and assignment.vehicle_text != scope["vehicle_text"]:
            return False
    if scope["custodian"] is not None:
        holder = asset.custodian_id if asset is not None else assignment.recipient_id
        if holder != scope["custodian"].pk:
            return False
    if scope["responsible"] is not None:
        if asset is None or asset.responsible_id != scope["responsible"].pk:
            return False
    return True


def _expected_row(org_id, audit, number, entry):
    if entry.asset is not None:
        asset, held = entry.asset, entry.open_assignment
        return PropertyAuditExpected(
            organization_id=org_id,
            audit=audit,
            entry_number=number,
            asset=asset,
            home_location_id=asset.home_location_id,
            item_id=asset.item_id,
            variant_id=asset.variant_id,
            location_id=asset.location_id,
            custodian_id=asset.custodian_id,
            responsible_id=asset.responsible_id,
            vehicle_id=held.vehicle_id if held else None,
            vehicle_text=held.vehicle_text if held else "",
            open_assignment=held,
        )
    assignment = entry.assignment
    return PropertyAuditExpected(
        organization_id=org_id,
        audit=audit,
        entry_number=number,
        assignment=assignment,
        home_location_id=assignment.home_location_id,
        item_id=assignment.item_id,
        variant_id=assignment.variant_id,
        location_id=assignment.location_id,
        custodian_id=assignment.recipient_id,
        vehicle_id=assignment.vehicle_id,
        vehicle_text=assignment.vehicle_text,
        outstanding_quantity=entry.outstanding,
    )


# Recording ------------------------------------------------------------------------------------


def _event(receipt, current, row, event_type, extra=None):
    previous = PropertyAuditEvent.objects.filter(audit=row).order_by("-sequence").first()
    PropertyAuditEvent.objects.create(
        organization_id=row.organization_id,
        audit=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot={**header_values(row), **(extra or {})},
        recorded_at=receipt.recorded_at,
    )


def _plan(audit_id, apply, audit, body=None, prior=None):
    return Plan(
        response_body={"audit_id": audit_id, **(body or {})},
        apply=apply,
        target_type=TARGET,
        target_id=audit_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _lock(org_id):
    Organization.objects.select_for_update().get(pk=org_id)


def _audit(org_id, audit_id, *, lock=False):
    rows = PropertyAudit.objects.filter(organization_id=org_id, pk=audit_id)
    row = (rows.select_for_update() if lock else rows).first()
    if row is None:
        raise CommandRefused("AUDIT_NOT_FOUND")
    return row


def _require_view(actor, row):
    if not may_view(Access(actor.user), row):
        raise CommandDenied(actor)


def _stale(row, expected):
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")


def current_findings(row):
    """{subject key: current finding} of an audit; the key is ("asset"|"assignment", id)."""
    found = {}
    for finding in (
        PropertyAuditFinding.objects.filter(audit=row, replaced_by__isnull=True)
        .select_related("expected", "asset", "assignment", "home_location")
        .order_by("finding_number")
    ):
        found[_key(finding)] = finding
    return found


def _key(row):
    if row.asset_id is not None:
        return ("asset", str(row.asset_id))
    return ("assignment", str(row.assignment_id))


def open_audit(*, scope=None, schedule_id=None, title="", **context):
    """Open an audit of ``scope``, or of a schedule's scope, and snapshot what it expects."""
    org_id = context["organization_id"]
    audit_id = new_id()

    def build(actor):
        _lock(org_id)
        name = _text(title, MAX_AUDIT_TITLE, "INVALID_TITLE")
        schedule = None
        due_on = None
        if schedule_id is not None:
            if scope is not None:
                raise CommandRefused("INVALID_SCOPE")
            schedule = (
                PropertyAuditSchedule.objects.select_for_update()
                .filter(organization_id=org_id, pk=_id(schedule_id, "SCHEDULE_NOT_FOUND"))
                .first()
            )
            if schedule is None:
                raise CommandRefused("SCHEDULE_NOT_FOUND")
            if not schedule.active:
                raise CommandRefused("SCHEDULE_STOPPED")
            chosen = _scope_of(schedule)
            due_on = next_due(schedule)
            name = name or schedule.title
        else:
            chosen = _scope(org_id, scope if scope is not None else {})
        access = Access(actor.user)
        home_id = chosen["home_location"].pk if chosen["home_location"] else None
        if not may_at(access, "property", home_id):
            raise CommandDenied(actor)
        entries = expected_entries(org_id, access, chosen)
        audit = {}

        def apply(receipt, current):
            row = PropertyAudit.objects.create(
                id=audit_id,
                organization_id=org_id,
                schedule=schedule,
                due_on=due_on,
                title=name,
                opened_by=current.user,
                opened_at=receipt.recorded_at,
                **chosen,
            )
            PropertyAuditExpected.objects.bulk_create(
                [
                    _expected_row(org_id, row, number, entry)
                    for number, entry in enumerate(entries, start=1)
                ]
            )
            _event(receipt, current, row, "OPENED", {"expected_count": len(entries)})
            audit.update(header_values(row))
            audit["expected_count"] = len(entries)

        return _plan(audit_id, apply, audit, {"expected_count": len(entries)})

    request = {"scope": scope, "schedule_id": schedule_id, "title": title}
    return _run(context, OPEN, request, build)


def _asset_by_code(org_id, code):
    code = _text(code, 128, "ASSET_NOT_FOUND")
    if not code:
        raise CommandRefused("ASSET_NOT_FOUND")
    for field in ("asset_tag", "barcode", "serial_number"):
        rows = list(
            PropertyAsset.objects.filter(
                organization_id=org_id,
                item__isnull=False,
                home_location__isnull=False,
                **{field: code},
            )[:2]
        )
        if len(rows) == 1:
            return rows[0]
    raise CommandRefused("ASSET_NOT_FOUND")


def _quantity(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_QUANTITY:
        raise CommandRefused("INVALID_QUANTITY")
    return value


@dataclasses.dataclass
class Planned:
    """One finding checked in ``build``, written in ``apply``."""

    finding_id: str
    asset: object
    assignment: object
    expected: object
    kind: str
    quantity: int | None
    found_location: object
    found_recipient: object
    found_vehicle_id: str | None
    damaged: bool
    note: str
    condition: object
    changes_condition: bool
    replaces: object


FINDING_KEYS = frozenset(
    {
        "asset_id",
        "asset_code",
        "assignment_id",
        "quantity",
        "found_location_id",
        "found_recipient_id",
        "found_vehicle_id",
        "damaged",
        "note",
        "condition_id",
        "replaces_finding_id",
    }
)


def _open_returnable(assignment):
    """Whether a quantity assignment could be expected: open, returnable, with some outstanding."""
    if assignment.kind not in RETURNABLE_KINDS:
        return False
    if not still_open(PropertyAssignment.objects.filter(pk=assignment.pk)).exists():
        return False
    event = latest_event(assignment)
    outstanding = event.outstanding_quantity if event else assignment.quantity
    return bool(outstanding) and outstanding > 0


def _kind(expected, *, damaged, quantity, found_location, found_recipient, found_vehicle):
    if expected is None:
        return "UNEXPECTED"
    if damaged:
        return "DAMAGED"
    if (
        (found_location is not None and found_location.pk != expected.location_id)
        or (found_recipient is not None and found_recipient.pk != expected.custodian_id)
        or (found_vehicle is not None and str(found_vehicle) != str(expected.vehicle_id))
    ):
        return "WRONG_ASSIGNMENT"
    if expected.assignment_id is not None:
        if quantity < expected.outstanding_quantity:
            return "QUANTITY_SHORT"
        if quantity > expected.outstanding_quantity:
            return "QUANTITY_OVER"
    return "FOUND_OK"


def _plan_finding(org_id, access, actor, row, entry, expected_by, current, seen):
    if not isinstance(entry, dict) or set(entry) - FINDING_KEYS:
        raise CommandRefused("INVALID_FINDING")
    named = [key for key in ("asset_id", "asset_code", "assignment_id") if entry.get(key)]
    if len(named) != 1:
        raise CommandRefused("INVALID_FINDING")
    asset = assignment = None
    if named[0] == "asset_id":
        asset = PropertyAsset.objects.filter(
            organization_id=org_id,
            pk=_id(entry["asset_id"], "ASSET_NOT_FOUND"),
            item__isnull=False,
            home_location__isnull=False,
        ).first()
        if asset is None:
            raise CommandRefused("ASSET_NOT_FOUND")
    elif named[0] == "asset_code":
        asset = _asset_by_code(org_id, entry["asset_code"])
    else:
        assignment = PropertyAssignment.objects.filter(
            organization_id=org_id,
            pk=_id(entry["assignment_id"], "ASSIGNMENT_NOT_FOUND"),
            asset__isnull=True,
        ).first()
        if assignment is None:
            raise CommandRefused("ASSIGNMENT_NOT_FOUND")
    subject = asset or assignment
    if not may_see(access, subject.home_location_id):
        if asset is not None:
            raise CommandRefused("ASSET_NOT_VISIBLE")
        raise CommandDenied(actor)
    key = ("asset", str(asset.pk)) if asset else ("assignment", str(assignment.pk))
    expected = expected_by.get(key)
    if assignment is not None and expected is None and not _open_returnable(assignment):
        # A quantity not on the list is UNEXPECTED, held to what an audit could expect.
        raise CommandRefused("ASSIGNMENT_NOT_OPEN")
    if key in seen:
        raise CommandRefused("DUPLICATE_FINDING")
    seen.add(key)
    replaces = None
    replaces_id = _id(entry.get("replaces_finding_id"), "FINDING_NOT_FOUND")
    if replaces_id:
        replaces = PropertyAuditFinding.objects.filter(audit=row, pk=replaces_id).first()
        if replaces is None or _key(replaces) != key:
            raise CommandRefused("FINDING_NOT_FOUND")
        if current.get(key) is None or current[key].pk != replaces.pk:
            raise CommandRefused("FINDING_ALREADY_REPLACED")
    elif key in current:
        raise CommandRefused("DUPLICATE_FINDING")
    if assignment is not None:
        if "quantity" not in entry:
            raise CommandRefused("INVALID_QUANTITY")
        quantity = _quantity(entry["quantity"])
        if entry.get("condition_id") is not None:
            raise CommandRefused("INVALID_CONDITION")
    else:
        if entry.get("quantity") is not None:
            raise CommandRefused("INVALID_QUANTITY")
        quantity = None
    found_location = None
    location_id = _id(entry.get("found_location_id"), "LOCATION_INVALID")
    if location_id:
        found_location = StorageLocation.objects.filter(
            organization_id=org_id, pk=location_id
        ).first()
        if found_location is None:
            raise CommandRefused("LOCATION_INVALID")
    found_recipient = None
    recipient_id = _id(entry.get("found_recipient_id"), "RECIPIENT_NOT_FOUND")
    if recipient_id:
        found_recipient = assets._recipient(org_id, recipient_id)
    found_vehicle_id = None
    vehicle_id = _id(entry.get("found_vehicle_id"), "VEHICLE_NOT_FOUND")
    if vehicle_id:
        from cya.vehicle_checks.facade import vehicle_contexts

        if str(vehicle_id) not in vehicle_contexts(org_id, [vehicle_id]):
            raise CommandRefused("VEHICLE_NOT_FOUND")
        found_vehicle_id = str(vehicle_id)
    if found_recipient is not None and found_vehicle_id is not None:
        raise CommandRefused("INVALID_FINDING")
    damaged = entry.get("damaged", False)
    if not isinstance(damaged, bool):
        raise CommandRefused("INVALID_FINDING")
    note = _text(entry.get("note"), MAX_AUDIT_NOTE, "INVALID_NOTE", multiline=True)
    condition = conditions.chosen_condition(org_id, entry.get("condition_id"))
    if condition is not None and asset.status in assets.CLOSED_STATUSES:
        raise CommandRefused("ASSET_CLOSED")
    kind = _kind(
        expected,
        damaged=damaged,
        quantity=quantity,
        found_location=found_location,
        found_recipient=found_recipient,
        found_vehicle=found_vehicle_id,
    )
    return Planned(
        finding_id=new_id(),
        asset=asset,
        assignment=assignment,
        expected=expected,
        kind=kind,
        quantity=quantity,
        found_location=found_location,
        found_recipient=found_recipient,
        found_vehicle_id=found_vehicle_id,
        damaged=damaged,
        note=note,
        condition=condition,
        changes_condition=condition is not None and asset.condition_id != condition.pk,
        replaces=replaces,
    )


def _write_finding(receipt, current, row, number, planned, *, condition_event=None):
    subject = planned.asset or planned.assignment
    return PropertyAuditFinding.objects.create(
        id=planned.finding_id,
        organization_id=row.organization_id,
        audit=row,
        finding_number=number,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        recorded_at=receipt.recorded_at,
        expected=planned.expected,
        asset=planned.asset,
        assignment=planned.assignment,
        home_location_id=subject.home_location_id,
        kind=planned.kind,
        counted_quantity=planned.quantity,
        found_location=planned.found_location,
        found_recipient=planned.found_recipient,
        found_vehicle_id=planned.found_vehicle_id,
        damaged=planned.damaged,
        note=planned.note,
        condition=planned.condition,
        condition_event=condition_event,
        replaces=planned.replaces,
    )


def _next_number(row):
    last = PropertyAuditFinding.objects.filter(audit=row).order_by("-finding_number").first()
    return (last.finding_number if last else 0) + 1


def record_findings(*, audit_id, findings, **context):
    """Record up to 100 findings of an open audit, each needing property at its subject's home
    location; a finding may replace a current one of the same subject (PROP-10, PROP-12)."""
    org_id = context["organization_id"]

    def build(actor):
        _lock(org_id)
        row = _audit(org_id, _id(audit_id, "AUDIT_NOT_FOUND"), lock=True)
        _require_view(actor, row)
        if row.status != "OPEN":
            raise CommandRefused("AUDIT_NOT_OPEN")
        if not isinstance(findings, list) or not 1 <= len(findings) <= MAX_AUDIT_FINDINGS:
            raise CommandRefused("INVALID_FINDINGS")
        access = Access(actor.user)
        expected_by = {
            _key(entry): entry for entry in PropertyAuditExpected.objects.filter(audit=row)
        }
        current = current_findings(row)
        seen = set()
        planned = [
            _plan_finding(org_id, access, actor, row, entry, expected_by, current, seen)
            for entry in findings
        ]
        changed = sorted({str(item.asset.pk) for item in planned if item.changes_condition})
        audit = {}

        def apply(receipt, current_actor):
            number = _next_number(row)
            for item in planned:
                event = None
                if item.changes_condition:
                    asset = PropertyAsset.objects.select_for_update().get(pk=item.asset.pk)
                    assets.record_condition(receipt, current_actor, asset, item.condition)
                    event = PropertyAssetEvent.objects.get(
                        asset=asset, command=receipt, event_type="CONDITION_CHANGED"
                    )
                _write_finding(receipt, current_actor, row, number, item, condition_event=event)
                number += 1
            ids = [item.finding_id for item in planned]
            _event(receipt, current_actor, row, "FINDINGS_RECORDED", {"finding_ids": ids})
            audit.update(header_values(row))
            audit["finding_ids"] = ids

        body = {
            "finding_ids": [item.finding_id for item in planned],
            "condition_asset_ids": changed,
        }
        return _plan(str(row.pk), apply, audit, body)

    return _run(context, RECORD, {"audit_id": audit_id, "findings": findings}, build)


def _summary(finding, subject):
    item = subject.item.name
    if finding.asset_id is not None:
        item = f"{item} {subject.asset_tag}"
    text = f"Property audit: {KIND_LABELS[finding.kind].lower()}: {item}"
    return " ".join(text.split())[:200]


def _discrepancy_quantity(finding, expected):
    if finding.assignment_id is None:
        return None
    if finding.kind == "UNEXPECTED":
        # Nothing was expected: the whole counted quantity is the difference.
        return finding.counted_quantity or None
    if finding.kind == "MISSING":
        return expected.outstanding_quantity
    if finding.kind in ("QUANTITY_SHORT", "QUANTITY_OVER"):
        return abs(finding.counted_quantity - expected.outstanding_quantity) or None
    return None


def finish_audit(*, audit_id, revision, **context):
    """Finish an open audit: MISSING for each expected entry without a current finding, then one
    PROPERTY_FINDING discrepancy per current finding that needs attention (PROP-11, DSC-1).
    Nothing is reassigned, moved, returned or written off (AC-52 (6))."""
    org_id = context["organization_id"]

    def build(actor):
        expected_revision = _revision(revision)
        _lock(org_id)
        row = _audit(org_id, _id(audit_id, "AUDIT_NOT_FOUND"), lock=True)
        _require_view(actor, row)
        if row.status != "OPEN":
            raise CommandRefused("AUDIT_NOT_OPEN")
        _stale(row, expected_revision)
        current = current_findings(row)
        missing = [
            entry
            for entry in PropertyAuditExpected.objects.filter(audit=row)
            .select_related("asset", "assignment")
            .order_by("entry_number")
            if _key(entry) not in current
        ]
        prior = header_values(row)
        audit = {}

        def apply(receipt, current_actor):
            number = _next_number(row)
            written = list(current.values())
            for entry in missing:
                written.append(
                    PropertyAuditFinding.objects.create(
                        organization_id=org_id,
                        audit=row,
                        finding_number=number,
                        command=receipt,
                        actor_user=current_actor.user,
                        actor_roles_at_time=list(current_actor.roles),
                        actor_custom_roles_at_time=sorted(
                            current_custom_role_ids(current_actor.user)
                        ),
                        recorded_at=receipt.recorded_at,
                        expected=entry,
                        asset=entry.asset,
                        assignment=entry.assignment,
                        home_location_id=entry.home_location_id,
                        kind="MISSING",
                    )
                )
                number += 1
            opened = []
            for finding in written:
                if finding.kind not in AUDIT_ATTENTION_KINDS:
                    continue
                subject = finding.asset or finding.assignment
                opened.append(
                    discrepancies.open_discrepancy(
                        receipt,
                        current_actor,
                        kind="PROPERTY_FINDING",
                        location=StorageLocation.objects.get(pk=finding.home_location_id),
                        summary=_summary(finding, subject),
                        item=subject.item,
                        variant=subject.variant,
                        quantity=_discrepancy_quantity(finding, finding.expected),
                        source_audit_finding=finding,
                    )
                )
            row.status = "FINISHED" if opened else "RECONCILED"
            row.finished_by = current_actor.user
            row.finished_at = receipt.recorded_at
            row.revision += 1
            row.save(update_fields=["status", "finished_by", "finished_at", "revision"])
            extra = {"missing_count": len(missing), "discrepancy_count": len(opened)}
            _event(receipt, current_actor, row, "FINISHED", extra)
            audit.update(header_values(row))
            audit.update(extra)

        return _plan(str(row.pk), apply, audit, {"missing_count": len(missing)}, prior)

    return _run(context, FINISH, {"audit_id": audit_id, "revision": revision}, build)


def cancel_audit(*, audit_id, revision, reason, **context):
    """Cancel an open audit with a reason; its findings are kept and open no discrepancy."""
    org_id = context["organization_id"]

    def build(actor):
        expected_revision = _revision(revision)
        why = _text(reason, MAX_REASON, "INVALID_REASON", multiline=True)
        if not why:
            raise CommandRefused("CANCEL_REASON_REQUIRED")
        _lock(org_id)
        row = _audit(org_id, _id(audit_id, "AUDIT_NOT_FOUND"), lock=True)
        _require_view(actor, row)
        if row.status != "OPEN":
            raise CommandRefused("AUDIT_NOT_OPEN")
        _stale(row, expected_revision)
        prior = header_values(row)
        audit = {}

        def apply(receipt, current_actor):
            row.status = "CANCELLED"
            row.cancelled_by = current_actor.user
            row.cancelled_at = receipt.recorded_at
            row.cancel_reason = why
            row.revision += 1
            row.save(
                update_fields=[
                    "status",
                    "cancelled_by",
                    "cancelled_at",
                    "cancel_reason",
                    "revision",
                ]
            )
            _event(receipt, current_actor, row, "CANCELLED")
            audit.update(header_values(row))

        return _plan(str(row.pk), apply, audit, prior=prior)

    request = {"audit_id": audit_id, "revision": revision, "reason": reason}
    return _run(context, CANCEL, request, build)


def _link(org_id, finding, link_kind, link_id):
    """The linked record of a RECORDS_CORRECTED outcome, of the finding's own subject."""
    if link_kind not in LINK_KINDS:
        raise CommandRefused("LINK_REQUIRED")
    pk = _id(link_id, "LINK_NOT_OF_ASSET")
    if pk is None:
        raise CommandRefused("LINK_REQUIRED")
    if link_kind == "asset_event":
        found = PropertyAssetEvent.objects.filter(
            organization_id=org_id, pk=pk, asset_id=finding.asset_id
        ).first()
    elif link_kind == "assignment_event":
        found = (
            PropertyAssignmentEvent.objects.filter(organization_id=org_id, pk=pk)
            .select_related("assignment")
            .first()
        )
        if found is not None and not (
            (finding.assignment_id and found.assignment_id == finding.assignment_id)
            or (finding.asset_id and found.assignment.asset_id == finding.asset_id)
        ):
            found = None
    else:
        found = PropertyIncident.objects.filter(organization_id=org_id, pk=pk).first()
        if found is not None and not (
            (finding.asset_id and found.asset_id == finding.asset_id)
            or (finding.assignment_id and found.assignment_id == finding.assignment_id)
        ):
            found = None
    if found is None:
        raise CommandRefused("LINK_NOT_OF_ASSET")
    return {link_kind: found}


def may_reconcile(access, row, finding):
    """Property at the audit's scope, and adjust at the finding's home location, as working its
    discrepancy needs (IAZ-2, plan revision 1)."""
    return may_view(access, row) and access.may("adjust", finding.home_location_id)


def reconcile_finding(
    *, audit_id, finding_id, revision, outcome, reason="", link_kind=None, link_id=None, **context
):
    """Record how a finding that needed attention was reconciled (PROP-11)."""
    org_id = context["organization_id"]
    resolution_id = new_id()

    def build(actor):
        expected_revision = _revision(revision)
        if outcome not in AUDIT_OUTCOMES:
            raise CommandRefused("INVALID_OUTCOME")
        why = _text(reason, MAX_REASON, "INVALID_REASON", multiline=True)
        if outcome == "NO_ACTION" and not why:
            raise CommandRefused("REASON_REQUIRED")
        if outcome != "RECORDS_CORRECTED" and (link_kind or link_id):
            raise CommandRefused("INVALID_LINK")
        _lock(org_id)
        row = _audit(org_id, _id(audit_id, "AUDIT_NOT_FOUND"), lock=True)
        _require_view(actor, row)
        finding = (
            PropertyAuditFinding.objects.filter(
                audit=row, pk=_id(finding_id, "FINDING_NOT_FOUND"), replaced_by__isnull=True
            )
            .select_related("asset", "assignment")
            .first()
        )
        if finding is None or finding.kind == "FOUND_OK":
            raise CommandRefused("FINDING_NOT_FOUND")
        if not may_reconcile(Access(actor.user), row, finding):
            raise CommandDenied(actor)
        if row.status != "FINISHED":
            raise CommandRefused("AUDIT_NOT_FINISHED")
        _stale(row, expected_revision)
        if PropertyAuditResolution.objects.filter(finding=finding).exists():
            raise CommandRefused("FINDING_ALREADY_RECONCILED")
        links = {}
        if outcome == "RECORDS_CORRECTED":
            links = _link(org_id, finding, link_kind, link_id)
        prior = header_values(row)
        audit = {}

        def apply(receipt, current_actor):
            PropertyAuditResolution.objects.create(
                id=resolution_id,
                organization_id=org_id,
                audit=row,
                finding=finding,
                outcome=outcome,
                reason=why,
                command=receipt,
                actor_user=current_actor.user,
                actor_roles_at_time=list(current_actor.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current_actor.user)),
                recorded_at=receipt.recorded_at,
                **links,
            )
            left = (
                PropertyAuditFinding.objects.filter(
                    audit=row,
                    replaced_by__isnull=True,
                    kind__in=AUDIT_ATTENTION_KINDS,
                    resolution__isnull=True,
                )
                .exclude(pk=finding.pk)
                .exists()
            )
            row.status = "FINISHED" if left else "RECONCILED"
            row.revision += 1
            row.save(update_fields=["status", "revision"])
            extra = {
                "finding_id": str(finding.pk),
                "resolution_id": resolution_id,
                "outcome": outcome,
            }
            _event(receipt, current_actor, row, "FINDING_RECONCILED", extra)
            audit.update(header_values(row))
            audit.update({**extra, "reason": why})

        return _plan(
            str(row.pk),
            apply,
            audit,
            {"finding_id": str(finding.pk), "resolution_id": resolution_id},
            prior,
        )

    request = {
        "audit_id": audit_id,
        "finding_id": finding_id,
        "revision": revision,
        "outcome": outcome,
        "reason": reason,
        "link_kind": link_kind,
        "link_id": link_id,
    }
    return _run(context, RECONCILE, request, build)


# Schedules ------------------------------------------------------------------------------------


def _add(day, unit, count):
    if unit == "DAYS":
        return day + datetime.timedelta(days=count)
    if unit == "WEEKS":
        return day + datetime.timedelta(weeks=count)
    month = day.month - 1 + count
    year = day.year + month // 12
    month = month % 12 + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def next_due(schedule):
    """The date the schedule's next audit is due: its anchor, then one interval after the due
    date the last audit opened from it satisfied (PROP-10)."""
    last = (
        PropertyAudit.objects.filter(schedule=schedule, due_on__isnull=False)
        .order_by("-due_on")
        .first()
    )
    if last is None:
        return schedule.anchor_on
    return _add(last.due_on, schedule.interval_unit, schedule.interval_count)


def due_state(schedule, today):
    """``overdue``, ``due`` or ``scheduled`` (``stopped`` when inactive), derived on read."""
    if not schedule.active:
        return "stopped"
    due = next_due(schedule)
    if due < today:
        return "overdue"
    if due == today:
        return "due"
    return "scheduled"


def _schedule_values(row):
    return {
        **scope_values(row),
        "title": row.title,
        "interval_unit": row.interval_unit,
        "interval_count": row.interval_count,
        "anchor_on": row.anchor_on.isoformat(),
        "active": row.active,
        "revision": row.revision,
    }


def _schedule_event(receipt, current, row, event_type):
    previous = PropertyAuditScheduleEvent.objects.filter(schedule=row).order_by("-sequence").first()
    PropertyAuditScheduleEvent.objects.create(
        organization_id=row.organization_id,
        schedule=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=_schedule_values(row),
        recorded_at=receipt.recorded_at,
    )


def _schedule_plan(schedule_id, apply, audit, prior=None):
    return Plan(
        response_body={"schedule_id": schedule_id},
        apply=apply,
        target_type=SCHEDULE_TARGET,
        target_id=schedule_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _same_scope(rows, scope):
    return rows.filter(
        home_location=scope["home_location"],
        category=scope["category"],
        location=scope["location"],
        vehicle_id=scope["vehicle_id"],
        vehicle_text=scope["vehicle_text"],
        custodian=scope["custodian"],
        responsible=scope["responsible"],
    )


def set_schedule(
    *, scope, interval_unit, interval_count, anchor_on, title="", revision=None, **context
):
    """Set the recurring audit of a scope (one per scope): create it, change it at ``revision``,
    or restart a stopped one (PROP-10)."""
    org_id = context["organization_id"]
    new_schedule_id = new_id()

    def build(actor):
        if interval_unit not in AUDIT_INTERVAL_UNITS:
            raise CommandRefused("INVALID_RECURRENCE")
        if (
            isinstance(interval_count, bool)
            or not isinstance(interval_count, int)
            or not 1 <= interval_count <= MAX_AUDIT_INTERVAL
        ):
            raise CommandRefused("INVALID_RECURRENCE")
        try:
            anchor = datetime.date.fromisoformat(anchor_on)
        except (TypeError, ValueError) as error:
            raise CommandRefused("INVALID_RECURRENCE") from error
        name = _text(title, MAX_AUDIT_TITLE, "INVALID_TITLE")
        _lock(org_id)
        chosen = _scope(org_id, scope)
        home_id = chosen["home_location"].pk if chosen["home_location"] else None
        if not may_at(Access(actor.user), "property", home_id):
            raise CommandDenied(actor)
        existing = (
            _same_scope(PropertyAuditSchedule.objects.select_for_update(), chosen)
            .filter(organization_id=org_id)
            .first()
        )
        if existing is not None:
            if revision is None and existing.active:
                raise CommandRefused("SCHEDULE_EXISTS")
            if revision is not None and existing.revision != _revision(revision):
                raise CommandRefused("STALE_REVISION")
        elif revision is not None:
            raise CommandRefused("SCHEDULE_NOT_FOUND")
        schedule_id = str(existing.pk) if existing else new_schedule_id
        prior = _schedule_values(existing) if existing else None
        audit = {}

        def apply(receipt, current):
            if existing is None:
                row = PropertyAuditSchedule.objects.create(
                    id=schedule_id,
                    organization_id=org_id,
                    title=name,
                    interval_unit=interval_unit,
                    interval_count=interval_count,
                    anchor_on=anchor,
                    created_by=current.user,
                    created_at=receipt.recorded_at,
                    **chosen,
                )
            else:
                row = existing
                row.title = name
                row.interval_unit = interval_unit
                row.interval_count = interval_count
                row.anchor_on = anchor
                row.active = True
                row.revision += 1
                row.save(
                    update_fields=[
                        "title",
                        "interval_unit",
                        "interval_count",
                        "anchor_on",
                        "active",
                        "revision",
                    ]
                )
            _schedule_event(receipt, current, row, "SET")
            audit.update(_schedule_values(row))

        return _schedule_plan(schedule_id, apply, audit, prior)

    request = {
        "scope": scope,
        "interval_unit": interval_unit,
        "interval_count": interval_count,
        "anchor_on": anchor_on,
        "title": title,
        "revision": revision,
    }
    return _run(context, SCHEDULE_SET, request, build)


def stop_schedule(*, schedule_id, revision, **context):
    """Stop a schedule; its audits are kept, and setting its scope again restarts it."""
    org_id = context["organization_id"]

    def build(actor):
        expected_revision = _revision(revision)
        _lock(org_id)
        row = (
            PropertyAuditSchedule.objects.select_for_update()
            .filter(organization_id=org_id, pk=_id(schedule_id, "SCHEDULE_NOT_FOUND"))
            .first()
        )
        if row is None:
            raise CommandRefused("SCHEDULE_NOT_FOUND")
        if not may_view(Access(actor.user), row):
            raise CommandDenied(actor)
        if not row.active:
            raise CommandRefused("SCHEDULE_STOPPED")
        if row.revision != expected_revision:
            raise CommandRefused("STALE_REVISION")
        prior = _schedule_values(row)
        audit = {}

        def apply(receipt, current):
            row.active = False
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            _schedule_event(receipt, current, row, "STOPPED")
            audit.update(_schedule_values(row))

        return _schedule_plan(str(row.pk), apply, audit, prior)

    return _run(context, SCHEDULE_STOP, {"schedule_id": schedule_id, "revision": revision}, build)


# Reading --------------------------------------------------------------------------------------


def visible_audits(user, statuses=None, *, limit=200, show_archived=True):
    """Audits ``user`` may see, newest first, as (rows, more)."""
    access = Access(user)
    rows = PropertyAudit.objects.filter(organization_id=user.organization_id)
    if statuses:
        rows = rows.filter(status__in=statuses)
    from cya.inventory import archive  # archive imports this module's neighbours

    rows = archive.hide(rows, user.organization_id, "AUDIT", show_archived=show_archived)
    shown = []
    for row in rows.select_related("home_location", "opened_by").order_by("-opened_at", "-id"):
        if may_view(access, row):
            shown.append(row)
            if len(shown) > limit:
                break
    return shown[:limit], len(shown) > limit


def visible_schedules(user, *, today=None):
    """Schedules ``user`` may see, each with its next due date and state, due first."""
    from django.utils import timezone

    access = Access(user)
    today = today or _today(user, timezone.now())
    found = []
    for row in PropertyAuditSchedule.objects.filter(
        organization_id=user.organization_id
    ).select_related("home_location"):
        if not may_view(access, row):
            continue
        row.next_due = next_due(row)
        row.state = due_state(row, today)
        found.append(row)
    order = {"overdue": 0, "due": 1, "scheduled": 2, "stopped": 3}
    return sorted(found, key=lambda row: (order[row.state], row.next_due, str(row.pk)))


def visible_expected(access, row):
    """The audit's expected entries the viewer may see (IAZ-5), in order."""
    return [
        entry
        for entry in PropertyAuditExpected.objects.filter(audit=row)
        .select_related("asset", "assignment", "item", "home_location", "location", "custodian")
        .order_by("entry_number")
        if may_see(access, entry.home_location_id)
    ]


def visible_findings(access, row):
    """The audit's findings the viewer may see (IAZ-5), in order, with replacement and
    resolution."""
    return [
        finding
        for finding in PropertyAuditFinding.objects.filter(audit=row)
        .select_related(
            "asset",
            "assignment",
            "actor_user",
            "home_location",
            "found_location",
            "found_recipient",
            "condition",
        )
        .order_by("finding_number")
        if may_see(access, finding.home_location_id)
    ]


__all__ = [
    "COMMAND_TYPES",
    "cancel_audit",
    "finish_audit",
    "may_reconcile",
    "may_view",
    "next_due",
    "open_audit",
    "reconcile_finding",
    "record_findings",
    "set_schedule",
    "stop_schedule",
    "visible_audits",
    "visible_schedules",
]
