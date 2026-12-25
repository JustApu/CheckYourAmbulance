"""Inventory notifications (SPEC IRP-1, IAZ-5, NOT-6; issue #602).

``notify_inventory`` is called from a producing command's ``Plan.apply``, inside that command's
transaction, so a notice commits or rolls back with its event (NOT-5). It never changes
operational data. An agency without Inventory never gets here: run_command refuses inventory
commands for it (INVM-5), and reads and delivery hide inventory events (TEN-7).

**Recipients.** The event's effective recipient kinds (cya/notifications/default_recipients.json,
with the agency's notification_recipient_rule overrides) and its named targets
(notification_recipient_target):

- ``LOCATION_PERMISSION``: the agency's active users who hold the event's permission at the
  event's location (``PERMISSIONS``; cya.inventory.access.effective_access);
- the roles, custom roles and users an Administrator named for the event.

**Visibility (IAZ-5).** Every candidate then passes the event's own read check, and gets the deep
link of the first *audience* they belong to; anyone in none gets nothing, whichever rule named
them. Each user gets one notice per event (de-duplicated), and the person who caused the event
none. The audiences:

- discrepancies: view stock at the discrepancy's location (``discrepancies.may``);
- counts: ``counts.may_view`` (view stock at the scope location);
- holds: view stock where the hold applies (``holds.may_view``), per hold of a placement;
- transfer dispatched: those who may view the transfer (``transfers.may_view``, view stock at
  both ends) get the transfer page; else those who may receive it at the destination
  (``transfers.may_receive``) get the incoming delivery, which shows them only what OQ-108
  allows;
- transfer received short: ``may_view`` users get the transfer page; else those who may see its
  TRANSFER_SHORT discrepancy get the discrepancy;
- property assignments: property at the asset's home or the quantity's source location gets the
  assignment page; the recipient the assignment is to gets My property;
- property confirmations (issue #614): the same two audiences. ``ASSIGNEE`` is the recipient's
  linked user;
- property incidents: ``incidents.may_view``;
- condition alerts (cya.inventory.condition_notices): the read check of the threshold, stock
  group, count or audit schedule the alert names.

A digest checks the same audiences again before it sends (``still_visible``).

**Payloads** carry identifiers, kinds and counts only, within cya.notifications.rules' limits;
deep links are same-site paths.
"""

from collections.abc import Callable
from dataclasses import dataclass

from cya.accounts.models import User

# The permission LOCATION_PERMISSION reads for each event (plan rev 0, owner 2026-12-17).
PERMISSIONS = {
    "inventory.discrepancy_opened": "adjust",
    "inventory.discrepancy_assigned": "adjust",
    "inventory.count_opened": "manage_stock",
    "inventory.count_awaiting_review": "manage_stock",
    "inventory.hold_placed": "manage_stock",
    "inventory.hold_released": "manage_stock",
    "inventory.transfer_dispatched": "manage_stock",
    "inventory.transfer_received_short": "manage_stock",
    "inventory.asset_assigned": "property",
    "inventory.assignment_returned": "property",
    "inventory.incident_reported": "property",
    "inventory.incident_resolved": "property",
    "inventory.stock_below_minimum": "manage_stock",
    "inventory.stock_above_maximum": "manage_stock",
    "inventory.expiry_warning": "manage_stock",
    "inventory.stock_expired": "manage_stock",
    "inventory.property_audit_due": "property",
    "inventory.property_audit_overdue": "property",
    "inventory.property_confirmation_requested": "property",
    "inventory.property_confirmation_reminder": "property",
    "inventory.property_confirmation_missed": "property",
}

# The source of each notice: the history row of the event, so every occurrence is its own
# source (the outbox is unique on source, channel and recipient) and a digest can read it again.
DISCREPANCY_SOURCE = "inventory_discrepancy_event"
COUNT_SOURCE = "inventory_count_event"
HOLD_SOURCE = "stock_hold_event"
TRANSFER_SOURCE = "inventory_transfer_event"
ASSIGNMENT_SOURCE = "property_assignment_event"
INCIDENT_SOURCE = "property_incident_event"
ACKNOWLEDGMENT_SOURCE = "property_acknowledgment"
POSSESSION_SOURCE = "possession_verification"
# A condition alert has no history row: its source is the receipt of the job's command, and its
# payload names the subject.
ALERT_SOURCE = "inventory_condition_alert"


class Viewer:
    """One candidate recipient with their Inventory access, built once and only when needed."""

    def __init__(self, user):
        self.user = user
        self._stock = self._property = None

    @property
    def stock(self):
        if self._stock is None:
            from cya.inventory.receiving import Access

            self._stock = Access(self.user)
        return self._stock

    @property
    def property(self):
        if self._property is None:
            from cya.inventory.property import Access

            self._property = Access(self.user)
        return self._property


@dataclass(frozen=True)
class Audience:
    """Who sees the event this way, and the page they are sent to."""

    check: Callable[[Viewer], bool]
    link: str


def _link_for(viewer, audiences):
    for audience in audiences:
        if audience.check(viewer):
            return audience.link
    return None


def location_permission_user_ids(organization_id, permission, location_id):
    """The agency's active users who hold ``permission`` at the location (the agency root when
    ``location_id`` is None), from live grants (cya.inventory.access.effective_access)."""
    from cya.inventory.access import effective_access

    found = set()
    users = User.objects.filter(organization_id=organization_id, active=True).select_related(
        "organization"
    )
    for user in users.order_by("id").iterator():
        location = None if location_id is None else str(location_id)
        if effective_access(user=user, permission=permission, location_id=location).allowed:
            found.add(str(user.pk))
    return found


def notify_inventory(
    receipt,
    *,
    event,
    source_event_type,
    source_event_id,
    location_id,
    payload,
    audiences,
    assignee_id=None,
    staff=True,
):
    """Enqueue ``event`` for its recipients who pass one of ``audiences``; returns the rows.

    Call it from the producing command's Plan.apply, after the event's own rows are written.
    ``location_id`` is where LOCATION_PERMISSION reads its permission (None: the agency root).
    ``assignee_id`` is the user ASSIGNEE stands for, if any; ``staff=False`` leaves
    LOCATION_PERMISSION out of an event that only the assignee can act on.
    """
    from cya.notifications import recipients
    from cya.notifications.enqueue import MAX_RECIPIENTS, enqueue

    event = recipients.known_event(event)
    organization_id = str(receipt.organization_id)
    candidates = set()
    kinds = recipients.effective_kinds(organization_id, event)
    if "ASSIGNEE" in kinds and assignee_id is not None:
        candidates.add(str(assignee_id))
    if staff and "LOCATION_PERMISSION" in kinds:
        candidates |= location_permission_user_ids(organization_id, PERMISSIONS[event], location_id)
    candidates |= recipients.target_user_ids(organization_id, event)
    actor = str(receipt.actor_user_id) if receipt.actor_user_id else None
    candidates.discard(actor)
    if not candidates:
        return []
    users = (
        User.objects.filter(organization_id=organization_id, active=True, pk__in=candidates)
        .select_related("organization")
        .order_by("id")
    )
    groups = {}
    for user in users:
        link = _link_for(Viewer(user), audiences)
        if link is not None:
            groups.setdefault(link, []).append(str(user.pk))
    rows = []
    for link, user_ids in sorted(groups.items()):
        # Each user is in one group only, so the groups never write the same recipient twice.
        for start in range(0, len(user_ids), MAX_RECIPIENTS):
            rows += enqueue(
                receipt,
                source_event_type=source_event_type,
                source_event_id=str(source_event_id),
                event_type=event,
                template_key=event,
                payload=payload,
                deep_link=link,
                user_ids=user_ids[start : start + MAX_RECIPIENTS],
                exclude_user_ids=(actor,) if actor else (),
            )
    return rows


# Audiences ----------------------------------------------------------------------------------


def discrepancy_audiences(row):
    from cya.inventory import discrepancies

    location_id = str(row.location_id)
    return [
        Audience(
            lambda viewer: discrepancies.may(viewer.user, "view_stock", location_id),
            f"/inventory/discrepancies/{row.pk}/",
        )
    ]


def count_audiences(row):
    from cya.inventory import counts

    return [
        Audience(lambda viewer: counts.may_view(viewer.stock, row), f"/inventory/counts/{row.pk}/")
    ]


def hold_audiences(hold_rows):
    from cya.inventory import holds

    return [
        Audience(
            lambda viewer, hold=hold: holds.may_view(viewer.stock, hold),
            f"/inventory/holds/{hold.pk}/",
        )
        for hold in hold_rows
    ]


def _transfer_view(row):
    from cya.inventory import transfers

    return Audience(
        lambda viewer: transfers.may_view(viewer.stock, row), f"/inventory/transfers/{row.pk}/"
    )


def dispatched_audiences(row):
    """The transfer page for those who may view it; else the incoming delivery (OQ-108)."""
    from cya.inventory import transfers

    return [
        _transfer_view(row),
        Audience(
            lambda viewer: transfers.may_receive(viewer.stock, row),
            f"/inventory/transfers/{row.pk}/receive/",
        ),
    ]


def short_audiences(row, discrepancy_rows):
    """The transfer page for those who may view it; else its TRANSFER_SHORT discrepancy."""
    return [_transfer_view(row)] + [
        audience for found in discrepancy_rows for audience in discrepancy_audiences(found)
    ]


def assignment_audiences(row):
    from cya.inventory import incidents

    place = incidents.home_of(assignment=row)
    return [
        Audience(
            lambda viewer: viewer.property.allows("property", place),
            f"/inventory/assignments/{row.pk}/",
        ),
        Audience(lambda viewer: incidents.is_own(viewer.user, row), "/inventory/my-property/"),
    ]


def incident_audiences(row):
    from cya.inventory import incidents

    return [
        Audience(
            lambda viewer: incidents.may_view(viewer.user, viewer.property, row),
            f"/inventory/incidents/{row.pk}/",
        )
    ]


def alert_audiences(organization_id, payload):
    """Who may see the subject a condition alert names, read now; [] if it is gone."""
    from cya.inventory import models, property_audits, stock

    def found(model, key):
        return model.objects.filter(organization_id=organization_id, pk=payload[key]).first()

    if "threshold_id" in payload:
        row = found(models.StockThreshold, "threshold_id")
        if row is None:
            return []
        link = f"/inventory/thresholds/{row.pk}/"
        if row.location_id is None:
            return [Audience(lambda viewer: stock.allowed_at_root(viewer.user, "view_stock"), link)]
        place = str(row.location_id)
        return [Audience(lambda viewer: viewer.stock.may("view_stock", place), link)]
    if "balance_id" in payload:
        row = found(models.StockBalance, "balance_id")
        if row is None:
            return []
        place = str(row.location_id)
        return [
            Audience(
                lambda viewer: viewer.stock.may("view_stock", place),
                f"/inventory/stock/?location={place}&item={row.item_id}",
            )
        ]
    if "schedule_id" in payload:
        row = found(models.PropertyAuditSchedule, "schedule_id")
        if row is None:
            return []
        return [
            Audience(
                lambda viewer: property_audits.may_view(viewer.stock, row),
                "/inventory/property-audits/schedules/",
            )
        ]
    if "count_id" in payload:
        row = found(models.InventoryCount, "count_id")
        return [] if row is None else count_audiences(row)
    return []


# Producers ----------------------------------------------------------------------------------


def discrepancy(receipt, row, history, *, event):
    """``inventory.discrepancy_opened`` or ``inventory.discrepancy_assigned``."""
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=DISCREPANCY_SOURCE,
        source_event_id=history.pk,
        location_id=row.location_id,
        payload={
            "discrepancy_id": str(row.pk),
            "kind": row.kind,
            "location_id": str(row.location_id),
        },
        audiences=discrepancy_audiences(row),
    )


def count(receipt, row, history, *, event, differences=None):
    """``inventory.count_opened`` or ``inventory.count_awaiting_review``."""
    payload = {"count_id": str(row.pk), "kind": row.kind, "location_id": str(row.location_id)}
    if differences is not None:
        payload["difference_count"] = differences
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=COUNT_SOURCE,
        source_event_id=history.pk,
        location_id=row.location_id,
        payload=payload,
        audiences=count_audiences(row),
    )


def count_differences(row):
    """How many current lines of a finished count differ from the ledger at their own instant.

    main has no reconciliation yet: #599 (PR #707) adds the review state that will refine when a
    count awaits review. Until then a finished count awaits review when this is above zero. A
    line's expected quantity is its stock group's ledger balance when it was counted (LED-3),
    or zero for stock that had no group; the number is never shown, only counted. The expected
    quantities come from one query that sums each line's group up to the line's own instant, so a
    count of any size costs the same number of reads (MAX_COUNT_LINES is 10,000).
    """
    from django.db.models import BigIntegerField, OuterRef, Subquery, Sum
    from django.db.models.functions import Coalesce

    from cya.inventory import counts, ledger
    from cya.inventory.models import InventoryCountLine

    expected = Subquery(
        ledger.posted_lines()
        .filter(balance=OuterRef("balance"), effective_at__lte=OuterRef("counted_at"))
        .order_by()
        .values("balance")
        .annotate(total=Sum("base_quantity"))
        .values("total")[:1]
    )
    lines = counts.current_lines(
        list(
            InventoryCountLine.objects.filter(count=row).annotate(
                expected_at_count=Coalesce(expected, 0, output_field=BigIntegerField())
            )
        )
    )
    return sum(1 for line in lines if line.counted_quantity != line.expected_at_count)


def hold(receipt, hold_rows, history, *, event):
    """``inventory.hold_placed`` (one notice for a placement's holds) or ``hold_released``."""
    first = hold_rows[0]
    if first.target_kind == "QUANTITY":
        location_id = first.balance.location_id  # the held stock group's location
    elif first.scope == "AGENCY":
        location_id = None  # the agency root
    else:
        location_id = first.location_id
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=HOLD_SOURCE,
        source_event_id=history.pk,
        location_id=location_id,
        payload={
            "hold_id": str(first.pk),
            "target_kind": first.target_kind,
            "scope": first.scope,
            "hold_count": len(hold_rows),
        },
        audiences=hold_audiences(hold_rows),
    )


def transfer_dispatched(receipt, row, history):
    from cya.inventory import transfers

    return notify_inventory(
        receipt,
        event="inventory.transfer_dispatched",
        source_event_type=TRANSFER_SOURCE,
        source_event_id=history.pk,
        location_id=row.destination_location_id,
        payload={"transfer_id": str(row.pk), "reference": transfers.reference(row.pk)},
        audiences=dispatched_audiences(row),
    )


def transfer_received_short(receipt, row, history, discrepancy_rows):
    from cya.inventory import transfers

    return notify_inventory(
        receipt,
        event="inventory.transfer_received_short",
        source_event_type=TRANSFER_SOURCE,
        source_event_id=history.pk,
        location_id=row.destination_location_id,
        payload={
            "transfer_id": str(row.pk),
            "reference": transfers.reference(row.pk),
            "short_count": len(discrepancy_rows),
        },
        audiences=short_audiences(row, discrepancy_rows),
    )


def assignment(receipt, row, history, *, event):
    """``inventory.asset_assigned`` or ``inventory.assignment_returned``."""
    from cya.inventory.incidents import home_of

    payload = {
        "assignment_id": str(row.pk),
        "assignee_kind": row.assignee_kind,
        "kind": history.kind,
    }
    if row.asset_id is not None:
        payload["asset_id"] = str(row.asset_id)
    elif isinstance(history.quantity, int):
        payload["quantity"] = history.quantity
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=ASSIGNMENT_SOURCE,
        source_event_id=history.pk,
        location_id=home_of(assignment=row),
        payload=payload,
        audiences=assignment_audiences(row),
    )


def confirmation(receipt, step, *, need, due_on, event):
    """A property confirmation was requested, reminded of or missed (PROP-7, PROP-8, issue #614).
    Staff are told of a request or reminder only when the recipient has no account to answer
    with; a missed one is theirs too."""
    from cya.inventory.incidents import home_of

    row = step.assignment
    user = row.recipient.user
    answers = user is not None and user.active
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=(
            ACKNOWLEDGMENT_SOURCE if need == "ACKNOWLEDGMENT" else POSSESSION_SOURCE
        ),
        source_event_id=step.pk,
        location_id=home_of(assignment=row),
        payload={"assignment_id": str(row.pk), "need": need, "due_on": due_on.isoformat()},
        audiences=assignment_audiences(row),
        assignee_id=user.pk if answers else None,
        staff=not answers or event == "inventory.property_confirmation_missed",
    )


def incident(receipt, row, history, *, event):
    """``inventory.incident_reported`` or ``inventory.incident_resolved``."""
    from cya.inventory.incidents import _subject_home

    payload = {"incident_id": str(row.pk), "kind": row.kind}
    if row.outcome:
        payload["outcome"] = row.outcome
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=INCIDENT_SOURCE,
        source_event_id=history.pk,
        location_id=_subject_home(row),
        payload=payload,
        audiences=incident_audiences(row),
    )


def condition(receipt, *, event, location_id, payload):
    """One alert about a condition that has begun (cya.inventory.condition_notices)."""
    return notify_inventory(
        receipt,
        event=event,
        source_event_type=ALERT_SOURCE,
        source_event_id=receipt.pk,
        location_id=location_id,
        payload=payload,
        audiences=alert_audiences(str(receipt.organization_id), payload),
    )


# A digest's second look -----------------------------------------------------------------------


def _audiences_of(row):
    """The audiences of the event an outbox row came from, read again now; [] if it is gone."""
    from cya.inventory import models

    org, source = row.organization_id, row.source_event_id
    if row.source_event_type == DISCREPANCY_SOURCE:
        found = models.InventoryDiscrepancyEvent.objects.filter(organization_id=org, pk=source)
        history = found.select_related("discrepancy").first()
        return [] if history is None else discrepancy_audiences(history.discrepancy)
    if row.source_event_type == COUNT_SOURCE:
        history = (
            models.InventoryCountEvent.objects.filter(organization_id=org, pk=source)
            .select_related("count")
            .first()
        )
        return [] if history is None else count_audiences(history.count)
    if row.source_event_type == HOLD_SOURCE:
        history = (
            models.StockHoldEvent.objects.filter(organization_id=org, pk=source)
            .select_related("hold")
            .first()
        )
        if history is None:
            return []
        if history.event_type == "PLACED":
            batch = models.StockHold.objects.filter(
                organization_id=org, batch_id=history.hold.batch_id
            ).select_related("balance")
            return hold_audiences(list(batch.order_by("id")))
        return hold_audiences([history.hold])
    if row.source_event_type == TRANSFER_SOURCE:
        history = (
            models.InventoryTransferEvent.objects.filter(organization_id=org, pk=source)
            .select_related("transfer", "transfer__source_location")
            .first()
        )
        if history is None:
            return []
        transfer = history.transfer
        if row.event_type == "inventory.transfer_dispatched":
            return dispatched_audiences(transfer)
        found = [
            shortfall.discrepancy
            for shortfall in models.InventoryTransferShortfall.objects.filter(
                organization_id=org, transfer=transfer
            )
            .select_related("discrepancy")
            .order_by("id")
        ]
        return short_audiences(transfer, found)
    if row.source_event_type == ASSIGNMENT_SOURCE:
        history = (
            models.PropertyAssignmentEvent.objects.filter(organization_id=org, pk=source)
            .select_related("assignment", "assignment__asset")
            .first()
        )
        return [] if history is None else assignment_audiences(history.assignment)
    if row.source_event_type in (ACKNOWLEDGMENT_SOURCE, POSSESSION_SOURCE):
        model = (
            models.PropertyAcknowledgment
            if row.source_event_type == ACKNOWLEDGMENT_SOURCE
            else models.PossessionVerification
        )
        step = (
            model.objects.filter(organization_id=org, pk=source)
            .select_related("assignment", "assignment__asset")
            .first()
        )
        return [] if step is None else assignment_audiences(step.assignment)
    if row.source_event_type == INCIDENT_SOURCE:
        history = (
            models.PropertyIncidentEvent.objects.filter(organization_id=org, pk=source)
            .select_related("incident", "incident__asset", "incident__assignment__asset")
            .first()
        )
        return [] if history is None else incident_audiences(history.incident)
    if row.source_event_type == ALERT_SOURCE:
        return alert_audiences(str(org), row.payload)
    return []


def still_visible(row, user):
    """Whether ``user`` may still see the event an outbox row came from (IAZ-5), now."""
    if not user.active or not user.organization.active:
        return False
    return _link_for(Viewer(user), _audiences_of(row)) is not None
