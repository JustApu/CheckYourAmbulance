"""Property reports and the two-way property search (SPEC 10.13 PROP-14, issue #619).

The report rows are read by ``cya.inventory.reports``, which owns their columns, filters, bounds
and exports (IRP-3). Everything here is a read. A row is shown with *property* at its subject's
home: an asset's current home, or a quantity's source location (IAZ-2, IAZ-5), as on the property
pages. A cost needs *financial view* at that same place (CST-3).

Currently accountable property is what must still come back: the outstanding part of an open
assignment, unless its asset was retired or written off (CST-5). What was issued permanently is
kept apart from it (PROP-6). Inactive and outside recipients keep their rows.
"""

from dataclasses import dataclass

from django.db.models import Q

from cya.inventory import assignment as assignments
from cya.inventory import costs, entitlements, incidents, property_audits, reports
from cya.inventory import property as assets
from cya.inventory import recovery as recoveries
from cya.inventory.models import (
    PROPERTY_OUTSTANDING_STATUSES,
    PropertyAsset,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyAuditFinding,
    PropertyRecovery,
    PropertyRecoveryItem,
    Recipient,
)
from cya.vehicle_checks.facade import vehicle_labels

SEARCH_LIMIT = 200
MAX_SEARCH_TEXT = 100
UNSEEN_ASSET = "Another asset"

_ASSIGNMENT_RELATED = (
    "asset__item",
    "asset__variant",
    "asset__custodian",
    "asset__responsible",
    "asset__condition",
    "item",
    "variant",
    "recipient",
    "target_asset",
)


# Facts ----------------------------------------------------------------------------------------


@dataclass
class Fact:
    """One assignment and what its events say about it now."""

    assignment: PropertyAssignment
    first: PropertyAssignmentEvent
    latest: PropertyAssignmentEvent
    issued_at: object  # when it was last issued permanently, or None
    holder: str

    @property
    def subject(self):
        """What carries the item and variant: the asset, or the quantity's assignment."""
        return self.assignment.asset or self.assignment

    @property
    def home_id(self):
        return str(incidents.home_of(assignment=self.assignment))

    @property
    def closed(self):
        return assignments.is_closed(self.latest)

    @property
    def outstanding(self):
        """How much must still come back (CST-5)."""
        asset = self.assignment.asset
        if asset is not None and asset.status not in PROPERTY_OUTSTANDING_STATUSES:
            return 0
        return recoveries.outstanding_after(self.latest)

    @property
    def issued(self):
        """How much is permanently issued now."""
        if self.assignment.asset is None:
            return self.latest.issued_quantity
        return int(self.latest.kind == "PERMANENT" and not self.closed)

    @property
    def accountability(self):
        if self.outstanding and self.issued:
            return "ACCOUNTABLE_AND_PERMANENTLY_ISSUED"
        if self.outstanding:
            return "ACCOUNTABLE"
        if self.issued:
            return "PERMANENTLY_ISSUED"
        return "RETURNED" if self.closed else "CLOSED"

    def days_overdue(self, today):
        due = self.latest.expected_return_on
        return (today - due).days if self.outstanding and due and due < today else 0


def _at_homes(prefix, homes):
    """The rows whose subject's home is one of ``homes``. ``prefix`` leads to the assignment."""
    return Q(**{f"{prefix}asset__home_location_id__in": homes}) | Q(
        **{f"{prefix}asset__isnull": True, f"{prefix}home_location_id__in": homes}
    )


def _homes(ctx, filters):
    """The places the reader may report on, within the location filter."""
    allowed = set(ctx.viewable("property"))
    if filters.get("location"):
        allowed &= reports._matching_location_ids(ctx, filters["location"]) or set()
    return allowed


def _facts(ctx, queryset):
    """The facts of ``queryset``'s assignments, newest first."""
    rows = reports._bounded(
        queryset.select_related(*_ASSIGNMENT_RELATED).order_by("-id"),
        what="property assignments",
    )
    first, latest, issued_at = {}, {}, {}
    for event in reports._bounded(
        PropertyAssignmentEvent.objects.filter(
            organization_id=ctx.organization_id, assignment__in=[row.pk for row in rows]
        ).order_by("assignment_id", "sequence"),
        what="property assignment events",
    ):
        key = event.assignment_id
        first.setdefault(key, event)
        before = latest.get(key)
        if event.outstanding_quantity is None:
            began = event.kind == "PERMANENT" and (before is None or before.kind != "PERMANENT")
        else:
            began = event.issued_quantity > (before.issued_quantity if before else 0)
        if began:
            issued_at[key] = event.recorded_at
        latest[key] = event
    vehicles = vehicle_labels(ctx.organization_id, [row.vehicle_id for row in rows])
    return [
        Fact(row, first[row.pk], latest[row.pk], issued_at.get(row.pk), _holder(ctx, row, vehicles))
        for row in rows
        if row.pk in latest
    ]


def _holder(ctx, row, vehicles):
    """Who or what has it, in words."""
    if row.assignee_kind == "RECIPIENT":
        return row.recipient.name
    if row.assignee_kind == "VEHICLE":
        return row.vehicle_text or vehicles.get(str(row.vehicle_id), "A vehicle")
    if row.assignee_kind == "LOCATION":
        return ctx.location_path(row.location_id)
    # The other asset has a home of its own, where the reader may lack property (IAZ-5).
    if str(row.target_asset.home_location_id) in ctx.viewable("property"):
        return row.target_asset.asset_tag
    return UNSEEN_ASSET


def _assignment_facts(ctx, filters):
    queryset = PropertyAssignment.objects.filter(
        _at_homes("", _homes(ctx, filters)), organization_id=ctx.organization_id
    )
    for name, matching in (
        ("item", reports._matching_item_ids),
        ("variant", reports._matching_variant_ids),
    ):
        found = matching(ctx, filters.get(name))
        if found is not None:
            queryset = queryset.filter(
                Q(**{f"asset__{name}_id__in": found}) | Q(**{f"{name}_id__in": found})
            )
    return _facts(ctx, queryset)


# Shared columns -------------------------------------------------------------------------------


def _subject_fields(ctx, *, asset=None, assignment=None):
    subject = asset or assignment.asset or assignment
    home = incidents.home_of(asset=asset, assignment=assignment)
    tag = subject.asset_tag if isinstance(subject, PropertyAsset) else ""
    return {
        "asset_tag": tag,
        **ctx.item_fields(subject.item_id, subject.variant_id),
        "home_location": ctx.location_path(home),
        "_location_id": str(home),
    }


def _custody_fields(ctx, asset):
    """Where an asset is, who has custody and who is responsible. A quantity has no record of its
    own beyond its assignee."""
    if asset is None:
        return {"location": "", "custodian": "", "responsible": "", "condition": ""}
    return {
        "location": ctx.location_path(asset.location_id) if asset.location_id else "",
        "custodian": asset.custodian.name if asset.custodian else "",
        "responsible": asset.responsible.name if asset.responsible else "",
        "condition": asset.condition.name if asset.condition else "",
    }


def _recipient_fields(recipient):
    if recipient is None:
        return {"holder_state": "", "holder_outside": ""}
    return {
        "holder_state": "ACTIVE" if recipient.active else "INACTIVE",
        "holder_outside": "OUTSIDE" if recipient.external else "",
    }


_VALUE_COLUMNS = ("outstanding_value", "issued_value", "outstanding_unknown", "issued_unknown")


def _values(ctx, fact, cache):
    """The outstanding and issued values and how much of each has an unknown cost (CST-4), blank
    without financial view where the property belongs (CST-3)."""
    if not ctx.access.may("financial_view", fact.home_id):
        return dict.fromkeys(_VALUE_COLUMNS, "")
    asset = fact.assignment.asset
    if asset is None:
        outstanding, issued = reports._cost_result(
            costs.assignment_value,
            fact.assignment,
            cache=cache,
            limit=reports.MAX_SOURCE_ROWS,
            budget=ctx.replay_budget,
        )
        return {
            "outstanding_value": outstanding.known,
            "issued_value": issued.known,
            "outstanding_unknown": outstanding.unknown_quantity,
            "issued_unknown": issued.unknown_quantity,
        }
    cost = asset.acquisition_cost
    return {
        "outstanding_value": cost if fact.outstanding and cost is not None else "",
        "issued_value": cost if fact.issued and cost is not None else "",
        "outstanding_unknown": fact.outstanding if cost is None else 0,
        "issued_unknown": fact.issued if cost is None else 0,
    }


def _assignment_row(ctx, fact, cache):
    row, latest = fact.assignment, fact.latest
    days = fact.days_overdue(ctx.today)
    return {
        "assignment_id": str(row.pk),
        "assignee_kind": row.assignee_kind,
        "assignee": fact.holder,
        **_recipient_fields(row.recipient),
        **_subject_fields(ctx, assignment=row),
        **_custody_fields(ctx, row.asset),
        "quantity": row.quantity,
        "kind": latest.kind,
        "accountability": fact.accountability,
        "assigned_at": fact.first.recorded_at,
        "issued_at": fact.issued_at,
        "returned_at": latest.recorded_at if fact.closed else None,
        "expected_return_on": latest.expected_return_on,
        "status": latest.event_type,
        "overdue": "OVERDUE" if days else "",
        "days_overdue": days or "",
        "outstanding_quantity": fact.outstanding,
        "issued_quantity": fact.issued,
        **_values(ctx, fact, cache),
        "_instant": fact.first.recorded_at,
    }


# Reports --------------------------------------------------------------------------------------


def property_rows(ctx, filters):
    """Every asset, with where it is, who has it and who is responsible for it."""
    queryset = PropertyAsset.objects.filter(
        organization_id=ctx.organization_id,
        item__isnull=False,
        home_location_id__in=_homes(ctx, filters),
    )
    items = reports._matching_item_ids(ctx, filters.get("item"))
    if items is not None:
        queryset = queryset.filter(item_id__in=items)
    variants = reports._matching_variant_ids(ctx, filters.get("variant"))
    if variants is not None:
        queryset = queryset.filter(variant_id__in=variants)
    if filters.get("status"):
        queryset = queryset.filter(status=filters["status"])
    found = reports._bounded(
        queryset.select_related("condition", "custodian", "responsible").order_by(
            "asset_tag", "id"
        ),
        what="assets",
    )
    held = _held_assets(ctx, found)
    rows = []
    for asset in found:
        fact = held.get(asset.pk)
        show_cost = ctx.access.may("financial_view", str(asset.home_location_id))
        rows.append(
            {
                **_subject_fields(ctx, asset=asset),
                **_custody_fields(ctx, asset),
                "serial_number": asset.serial_number,
                "make": asset.make,
                "model": asset.model_name,
                "status": asset.status,
                "accountability": _asset_accountability(asset),
                "assignee": fact.holder if fact else "",
                "kind": fact.latest.kind if fact else "",
                "expected_return_on": fact.latest.expected_return_on if fact else None,
                "acquisition_cost": asset.acquisition_cost if show_cost else "",
                "acquired_on": asset.acquired_on,
                "_instant": asset.acquired_on,
            }
        )
    return rows


def _held_assets(ctx, found):
    """``{asset id: Fact}`` of the open assignments of these assets."""
    queryset = assignments.still_open(
        PropertyAssignment.objects.filter(
            organization_id=ctx.organization_id, asset__in=[asset.pk for asset in found]
        )
    )
    return {fact.assignment.asset_id: fact for fact in _facts(ctx, queryset)}


def _asset_accountability(asset):
    if asset.status in PROPERTY_OUTSTANDING_STATUSES:
        return "ACCOUNTABLE"
    return "PERMANENTLY_ISSUED" if asset.status == "PERMANENTLY_ISSUED" else "CLOSED"


def assignment_rows(ctx, filters):
    """Every assignment, ended ones included."""
    cache = {}
    return [_assignment_row(ctx, fact, cache) for fact in _assignment_facts(ctx, filters)]


def accountable_rows(ctx, filters):
    """What must still come back."""
    cache = {}
    return [
        _assignment_row(ctx, fact, cache)
        for fact in _assignment_facts(ctx, filters)
        if fact.outstanding
    ]


def overdue_rows(ctx, filters):
    """What should have come back before today."""
    cache = {}
    return [
        _assignment_row(ctx, fact, cache)
        for fact in _assignment_facts(ctx, filters)
        if fact.days_overdue(ctx.today)
    ]


def permanent_rows(ctx, filters):
    """What is permanently issued, by when it was issued."""
    cache = {}
    rows = []
    for fact in _assignment_facts(ctx, filters):
        if fact.issued:
            row = _assignment_row(ctx, fact, cache)
            rows.append({**row, "_instant": fact.issued_at})
    return rows


def recovery_rows(ctx, filters):
    """Every line of every recovery's checklist (PROP-9)."""
    grouped = {}
    for step in reports._bounded(
        PropertyRecoveryItem.objects.filter(
            _at_homes("assignment__", _homes(ctx, filters)), organization_id=ctx.organization_id
        )
        .select_related("recovery__recipient", "assignment__asset")
        .order_by("recovery_id", "assignment_id", "sequence"),
        what="recovery steps",
    ):
        grouped.setdefault((step.recovery_id, step.assignment_id), []).append(step)
    endings = {
        row.start_id: row
        for row in PropertyRecovery.objects.filter(
            organization_id=ctx.organization_id, start__in={key[0] for key in grouped}
        )
    }
    rows = []
    for steps in grouped.values():
        line = recoveries.Line(steps)
        recovery = steps[0].recovery
        ending = endings.get(recovery.pk)
        rows.append(
            {
                "recovery_id": str(recovery.pk),
                "assignee": recovery.recipient.name,
                **_recipient_fields(recovery.recipient),
                "cause": recovery.cause,
                "started_at": recovery.recorded_at,
                "leaves_on": recovery.leaves_on,
                "status": ending.event_type if ending else "OPEN",
                "ended_at": ending.recorded_at if ending else None,
                **_subject_fields(ctx, assignment=line.assignment),
                "outstanding_quantity": line.outstanding,
                "recovered_quantity": line.recovered,
                "removed_quantity": line.removed,
                "disposition": line.exception.disposition if line.exception else "",
                "reason": line.exception.reason if line.exception else "",
                "settled": "SETTLED" if line.settled else "TO_DECIDE",
                "_instant": recovery.recorded_at,
            }
        )
    return rows


def incident_rows(ctx, filters):
    """Reported loss, damage and malfunction, and how each ended (PROP-12)."""
    homes = _homes(ctx, filters)
    found = reports._bounded(
        incidents.managed_incidents(ctx.user, assets.Access(ctx.user))
        .filter(
            Q(asset__home_location_id__in=homes)
            | Q(asset__isnull=True, assignment__home_location_id__in=homes)
        )
        .select_related(
            "asset__custodian",
            "asset__responsible",
            "asset__condition",
            "assignment__asset",
            "assignment__recipient",
            "reported_condition",
            "reported_by",
            "resolved_by",
        )
        .order_by("-reported_at", "id"),
        what="property incidents",
    )
    rows = []
    for row in found:
        recipient = row.assignment.recipient if row.assignment else None
        rows.append(
            {
                "incident_id": str(row.pk),
                "kind": row.kind,
                "status": row.status,
                "outcome": row.outcome or "",
                **_subject_fields(ctx, asset=row.asset, assignment=row.assignment),
                **_custody_fields(ctx, row.asset),
                "assignee": recipient.name if recipient else "",
                "reported_condition": row.reported_condition.name if row.reported_condition else "",
                "description": row.description,
                "actor": _user_name(row.reported_by),
                "reported_at": row.reported_at,
                "resolved_by": _user_name(row.resolved_by),
                "resolved_at": row.resolved_at,
                "reason": row.resolution_reason,
                "_instant": row.reported_at,
            }
        )
    return rows


def _user_name(user):
    return (user.display_name or user.email) if user else ""


def audit_rows(ctx, filters):
    """The current findings of every property audit, with how each was reconciled (PROP-10,
    PROP-11). The audit's own place needs property too."""
    found = reports._bounded(
        PropertyAuditFinding.objects.filter(
            organization_id=ctx.organization_id,
            home_location_id__in=_homes(ctx, filters),
            replaced_by__isnull=True,
        )
        .select_related(
            "audit",
            "expected",
            "asset",
            "assignment__asset",
            "found_recipient",
            "condition",
            "actor_user",
            "resolution",
        )
        .order_by("audit_id", "finding_number"),
        what="audit findings",
    )
    vehicles = vehicle_labels(ctx.organization_id, [row.found_vehicle_id for row in found])
    rows = []
    for row in found:
        if not property_audits.may_view(ctx.access, row.audit):
            continue
        resolution = getattr(row, "resolution", None)
        if row.found_recipient:
            found_with = row.found_recipient.name
        else:
            found_with = vehicles.get(str(row.found_vehicle_id), "")
        rows.append(
            {
                "audit_id": str(row.audit_id),
                "audit_title": row.audit.title,
                "audit_opened_at": row.audit.opened_at,
                "status": row.audit.status,
                "finding": row.kind,
                **_subject_fields(ctx, asset=row.asset, assignment=row.assignment),
                # A finding belongs where the property did when it was found.
                "home_location": ctx.location_path(row.home_location_id),
                "_location_id": str(row.home_location_id),
                "expected_quantity": row.expected.outstanding_quantity if row.expected else None,
                "counted_quantity": row.counted_quantity,
                "location": ctx.location_path(row.found_location_id)
                if row.found_location_id
                else "",
                "assignee": found_with,
                "condition": row.condition.name if row.condition else "",
                "damaged": "DAMAGED" if row.damaged else "",
                "note": row.note,
                "actor": _user_name(row.actor_user),
                "recorded_at": row.recorded_at,
                "outcome": resolution.outcome if resolution else "",
                "reason": resolution.reason if resolution else "",
                "_instant": row.recorded_at,
            }
        )
    return rows


def entitlement_rows(ctx, filters):
    """Each active recipient's template lines against what they have (PROP-13). Only property the
    reader may see is counted."""
    people = Recipient.objects.filter(organization_id=ctx.organization_id, active=True)
    if filters.get("holder"):
        people = people.filter(name__icontains=filters["holder"])
    people = reports._bounded(people.order_by("name", "id"), what="recipients")
    book = entitlements.Book(
        ctx.organization,
        assets.Access(ctx.user),
        recipient_ids=[person.pk for person in people],
        today=ctx.today,
    )
    rows = []
    for person in people:
        for entry in book.of(person):
            rows.append(
                {
                    "assignee": person.name,
                    **_recipient_fields(person),
                    "template": entry.template.name,
                    **ctx.item_fields(entry.line.item_id, entry.line.variant_id),
                    "required": "REQUIRED" if entry.line.required else "OPTIONAL",
                    "allowed_quantity": entry.allowed,
                    "held_quantity": entry.has,
                    "due_quantity": entry.due,
                    "missing_quantity": entry.missing,
                    "suggested_quantity": entry.suggested,
                    "status": entry.status,
                }
            )
        if len(rows) > reports.MAX_SOURCE_ROWS:
            raise reports.ReportTooLarge(
                "Too many entitlements to report in one pass. Narrow the filters and try again."
            )
    return rows


# Search ---------------------------------------------------------------------------------------


@dataclass
class Found:
    """What a search found, each list cut to ``SEARCH_LIMIT``."""

    assets: list
    accountable: list
    issued: list
    returned: list
    more: bool


def search(ctx, text):
    """Who has the property matching ``text``, and what the person, organization, vehicle or
    place matching it has or had (PROP-14)."""
    homes = ctx.viewable("property")
    about = _about(ctx, text)
    found = list(
        PropertyAsset.objects.filter(
            organization_id=ctx.organization_id,
            item__isnull=False,
            home_location_id__in=homes,
        )
        .filter(
            about("") | Q(custodian__name__icontains=text) | Q(responsible__name__icontains=text)
        )
        .select_related("item", "variant", "custodian", "responsible")
        .order_by("asset_tag", "id")[: SEARCH_LIMIT + 1]
    )
    vehicle_ids = (
        PropertyAssignment.objects.filter(
            organization_id=ctx.organization_id, vehicle_id__isnull=False
        )
        .values_list("vehicle_id", flat=True)
        .distinct()
    )
    vehicles = [
        pk
        for pk, name in vehicle_labels(ctx.organization_id, vehicle_ids).items()
        if text.casefold() in name.casefold()
    ]
    places = reports._matching_location_ids(ctx, text) or set()
    items, variants = _catalog(ctx, text)
    facts = _facts(
        ctx,
        PropertyAssignment.objects.filter(
            _at_homes("", homes), organization_id=ctx.organization_id
        ).filter(
            about("asset__")
            | Q(item_id__in=items)
            | Q(variant_id__in=variants)
            | Q(recipient__name__icontains=text)
            | Q(vehicle_text__icontains=text)
            | Q(vehicle_id__in=vehicles)
            | Q(location_id__in=places)
            # Another asset is matched only where the reader may see it (IAZ-5).
            | Q(
                target_asset__asset_tag__icontains=text,
                target_asset__home_location_id__in=homes,
            )
        ),
    )
    held = _held_assets(ctx, found)
    for asset in found:
        fact = held.get(asset.pk)
        asset.holder = fact.holder if fact else ""
        asset.place = ctx.location_path(asset.location_id) if asset.location_id else ""
    accountable = [fact for fact in facts if fact.outstanding]
    issued = [fact for fact in facts if fact.issued]
    returned = [fact for fact in facts if not fact.outstanding and not fact.issued]
    lists = [found, accountable, issued, returned]
    return Found(
        *(rows[:SEARCH_LIMIT] for rows in lists),
        more=any(len(rows) > SEARCH_LIMIT for rows in lists),
    )


def _catalog(ctx, text):
    return reports._matching_item_ids(ctx, text), reports._matching_variant_ids(ctx, text)


def _about(ctx, text):
    """A condition on an asset's own details, given the way to the asset."""
    items, variants = _catalog(ctx, text)

    def condition(prefix):
        fields = ("asset_tag", "serial_number", "make", "model_name")
        found = Q(**{f"{prefix}item_id__in": items}) | Q(**{f"{prefix}variant_id__in": variants})
        for name in fields:
            found |= Q(**{f"{prefix}{name}__icontains": text})
        # The barcode column is ASCII; other text would not compare.
        return found | Q(**{f"{prefix}barcode": text}) if assets.CODE.match(text) else found

    return condition
