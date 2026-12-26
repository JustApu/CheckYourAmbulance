"""Spot counts and count sessions (SPEC 10.10 CNT-1 to CNT-3; issue #598).

A **spot count** is one direct observation: one stock group's location, item or variant, lot,
expiry and quantity, recorded and finished by one command (``INVENTORY_SPOT_COUNT``).

A **count session** is opened over a **scope** (CNT-1): a location and every location beneath it,
optionally narrowed to one catalog category or to one item (and optionally one variant). The scope
never changes. Opening captures the **worklist**: the stock groups in scope that hold stock then
(active locations that are not in transit; inventory items that are not individual property). The
worklist is only the blind session worklist, a membership snapshot: it keeps no quantity and is
not a reconciliation baseline. The sheet stays stable while movements continue (CNT-2).

**Lines (CNT-1).** Several people record lines while the session is open; each save is its own
command, so progress is kept as they go. A line has its own counter and instant (the recording
command's actor and time), its location, item or variant, lot, expiry and the counted quantity in
base units, and a finding:

- ``COUNTED``: a worklist group (or, for a spot count, an existing stock group);
- ``UNEXPECTED``: stock not on the worklist (for a spot count, not an existing group); it is
  recorded as a line, never added to the worklist;
- ``NOT_FOUND``: a worklist group marked missing, at quantity 0.

A line is never edited or deleted. A **correction** is a new line naming the line it replaces;
a line is replaced at most once, and at any time an identity (location, item, variant, lot,
expiry) has at most one current (unreplaced) line in a count.

**Blind (CNT-4 is issue #599).** Nothing here computes or shows an expected quantity. Issue #599
computes each line's expected quantity from the ledger at that line's ``counted_at``, reconciles
and adjusts.

**No locks, no ledger (CNT-2, CNT-3).** Counting takes the agency lock that every Inventory
command takes, but no balance or stock-group lock, and never writes the ledger or a balance, so
movements continue while counting. Finishing changes no balance: a finished count awaits review.

**Permissions (IAZ-1, IAZ-5).** Opening, finishing and cancelling need *manage stock* and *view
stock* at the scope location; recording a line, a listed group or unexpected stock, needs both at
the line's location (and at the location of the line it replaces); a spot count needs both at the
location counted. View stock is needed as withdrawals need it: the count sheet lists the
location's stock groups (CNT-1, IAZ-1). A count is seen with *view stock* at its scope location, and its
worklist rows and lines only where the viewer may view stock. Others find it absent.
"""

import datetime

from django.db.models import Q
from django.db.models.functions import Collate

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import ledger
from cya.inventory.models import (
    MAX_COUNT_CANCEL_REASON,
    MAX_COUNT_CATEGORY,
    MAX_COUNT_NOTE,
    MAX_COUNT_TITLE,
    MAX_COUNTED_QUANTITY,
    MAX_LOT,
    CatalogItem,
    CatalogVariant,
    InventoryCount,
    InventoryCountEvent,
    InventoryCountGroup,
    InventoryCountLine,
    StockBalance,
    StorageLocation,
)
from cya.inventory.receiving import Access, _revision, _run, instant

SCOPE_FIELDS = frozenset({"location_id", "category", "item_id", "variant_id", "title", "note"})
LINE_FIELDS = frozenset(
    {
        "group_id",
        "not_found",
        "location_id",
        "item_id",
        "variant_id",
        "lot",
        "expiry",
        "quantity",
        "replaces_line_id",
    }
)
IDENTITY_FIELDS = frozenset({"location_id", "item_id", "variant_id", "lot", "expiry"})
SPOT_FIELDS = IDENTITY_FIELDS | {"quantity", "note"}
MAX_LINES_PER_SAVE = 100
MAX_COUNT_LINES = 10000
# The most stock groups one session may list; a larger scope is refused (COUNT_SCOPE_TOO_LARGE).
MAX_GROUPS = 2000


# Access ---------------------------------------------------------------------------------------


def within(access, location_id, scope_location_id, *, overlay=None):
    """Whether ``location_id`` is the scope location or beneath it (STO-1)."""
    location_id = str(location_id)
    if overlay is None:
        if not access.known(location_id):
            return False
        return str(scope_location_id) in access._path(location_id)
    scope_location_id = str(scope_location_id)
    current = location_id
    seen = set()
    while current is not None and current not in seen:
        if current == scope_location_id:
            return True
        seen.add(current)
        planned = overlay.locations.get(current)
        if planned is not None:
            current = str(planned.parent_id) if planned.parent_id else None
        elif access.known(current):
            current = access.parents.get(current)
        else:
            return False
    return False


def may_view(access, row):
    """View stock at the count's scope location (IAZ-1); others find it absent (IAZ-5)."""
    return access.may("view_stock", row.location_id)


def may_count_at(access, location_id):
    """Count work at a location: manage stock and view stock there (CNT-1, IAZ-1). View stock,
    as withdrawals need it, because the count sheet lists the location's stock groups."""
    return access.may("manage_stock", location_id) and access.may("view_stock", location_id)


def may_count_anywhere(access):
    """Manage stock and view stock at the same active location, one or more (CNT-1, IAZ-1)."""
    return any(may_count_at(access, pk) for pk in access.active)


def may_manage(access, row):
    """Open, finish and cancel: manage stock and view stock at the scope location (CNT-1,
    IAZ-1)."""
    return may_count_at(access, row.location_id)


def _self_and_ancestors(organization_id, location_id):
    """The location and every location above it."""
    chain, current, depth = set(), str(location_id), 0
    while current is not None and current not in chain and depth < 1000:
        chain.add(current)
        parent = (
            StorageLocation.objects.filter(organization_id=organization_id, pk=current)
            .values_list("parent_id", flat=True)
            .first()
        )
        current = str(parent) if parent else None
        depth += 1
    return chain


def location_has_open_count(organization_id, location_id):
    """STO-2, CNT-1: open count work covers a location: it lies within an open session's scope
    (the location or one of its ancestors is the scope location), or an open session's worklist
    names a stock group there. Such a location is neither retired nor restored, so the countable
    part of the scope stays as opened. The caller holds the agency lock, as counting does."""
    location_id = str(location_id)
    if move_changes_open_scope(
        organization_id, _self_and_ancestors(organization_id, location_id), ()
    ):
        return True
    return InventoryCountGroup.objects.filter(
        organization_id=organization_id, count__status="OPEN", location_id=location_id
    ).exists()


def move_changes_open_scope(organization_id, old_ancestors, new_ancestors):
    """STO-2, CNT-1: whether moving a location changes an open session's scope.

    A move of location L from under its old ancestors to under its new ones (each the parent and
    that parent's ancestors) changes the subtree of exactly the locations in one chain and not the
    other. A session scoped at L or beneath it keeps the same subtree, and one scoped at a common
    ancestor keeps L. So the move is refused only when an open session's scope location is in the
    symmetric difference of the two chains. The caller holds the agency lock, as counting does.
    """
    changed = {str(pk) for pk in old_ancestors} ^ {str(pk) for pk in new_ancestors}
    if not changed:
        return False
    return InventoryCount.objects.filter(
        organization_id=organization_id,
        kind="SESSION",
        status="OPEN",
        location_id__in=changed,
    ).exists()


def category_has_open_count(organization_id, categories):
    """CNT-1: whether an open session is scoped to one of ``categories`` (compared byte for byte,
    as the scope stores them). An item's category may not move into or out of such a scope."""
    categories = [category for category in categories if category]
    if not categories:
        return False
    rows = InventoryCount.objects.filter(
        organization_id=organization_id,
        kind="SESSION",
        status="OPEN",
        category__in=categories,
    ).values_list("category", flat=True)
    return any(category in categories for category in rows)


def item_in_open_count(organization_id, item_id, categories):
    """CNT-1: whether an open session covers an item: it counts all items, or that item, or one
    of ``categories`` (the item's old and new category, compared byte for byte). Such an item's
    kind and tracking mode, which decide whether it is countable, do not change while it is
    covered. The caller holds the agency lock, as counting does."""
    categories = [category for category in categories if category]
    rows = (
        InventoryCount.objects.filter(
            organization_id=organization_id, kind="SESSION", status="OPEN"
        )
        .filter(Q(item_id=item_id) | Q(item_id__isnull=True))
        .values_list("item_id", "category")
    )
    return any(
        scoped_item is not None or not category or category in categories
        for scoped_item, category in rows
    )


def new_item_in_open_count(organization_id, category):
    """CNT-1: whether a new item in ``category`` would join an open session's scope: one that
    counts all items, or that category (compared byte for byte). An item-scoped session never
    covers a new item. The caller checks the item is countable and holds the agency lock."""
    rows = InventoryCount.objects.filter(
        organization_id=organization_id, kind="SESSION", status="OPEN", item_id__isnull=True
    ).values_list("category", flat=True)
    return any(not scoped or scoped == category for scoped in rows)


# Values ---------------------------------------------------------------------------------------


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _quantity(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_COUNTED_QUANTITY
    ):
        raise CommandRefused("INVALID_QUANTITY")
    return value


def _scope(values):
    """The scope and description of a new session, checked for form (CNT-1)."""
    if not isinstance(values, dict) or set(values) - SCOPE_FIELDS:
        raise CommandRefused("INVALID_COUNT")
    location_id = _optional_id(values.get("location_id"), "LOCATION_NOT_FOUND")
    if location_id is None:
        raise CommandRefused("LOCATION_REQUIRED")
    category = ledger._text(
        values.get("category"), limit=MAX_COUNT_CATEGORY, reason="INVALID_CATEGORY"
    )
    item_id = _optional_id(values.get("item_id"), "CATALOG_ITEM_NOT_FOUND")
    variant_id = _optional_id(values.get("variant_id"), "CATALOG_VARIANT_NOT_FOUND")
    if category and item_id is not None:
        raise CommandRefused("INVALID_SCOPE")
    if variant_id is not None and item_id is None:
        raise CommandRefused("INVALID_SCOPE")
    return {
        "location_id": location_id,
        "category": category,
        "item_id": item_id,
        "variant_id": variant_id,
        "title": ledger._text(values.get("title"), limit=MAX_COUNT_TITLE, reason="INVALID_TITLE"),
        "note": ledger._text(
            values.get("note"), limit=MAX_COUNT_NOTE, reason="INVALID_NOTE", multiline=True
        ),
    }


def _identity_values(value):
    """A line's stock-group identity as entered, checked for form."""
    item_id = _optional_id(value.get("item_id"), "CATALOG_ITEM_NOT_FOUND")
    location_id = _optional_id(value.get("location_id"), "LOCATION_NOT_FOUND")
    if item_id is None or location_id is None:
        raise CommandRefused("INVALID_LINE")
    return {
        "location_id": location_id,
        "item_id": item_id,
        "variant_id": _optional_id(value.get("variant_id"), "CATALOG_VARIANT_NOT_FOUND"),
        "lot": ledger._text(value.get("lot"), limit=MAX_LOT, reason="INVALID_LOT"),
        "expiry": ledger._expiry(value.get("expiry")),
    }


def _lines(values):
    """Each line checked for form: a worklist group (counted, or marked not found) or a stock
    group named by its identity, with an optional line it replaces."""
    if not isinstance(values, list | tuple) or not values:
        raise CommandRefused("NO_LINES")
    if len(values) > MAX_LINES_PER_SAVE:
        raise CommandRefused("INVALID_LINES")
    cleaned = []
    for value in values:
        if not isinstance(value, dict) or set(value) - LINE_FIELDS:
            raise CommandRefused("INVALID_LINE")
        not_found = value.get("not_found", False)
        if not isinstance(not_found, bool):
            raise CommandRefused("INVALID_LINE")
        line = {
            "replaces_line_id": _optional_id(value.get("replaces_line_id"), "LINE_NOT_FOUND"),
            "not_found": not_found,
        }
        if value.get("group_id") not in (None, ""):
            if set(value) & IDENTITY_FIELDS:
                raise CommandRefused("INVALID_LINE")
            line["group_id"] = ledger._id(value["group_id"], "COUNT_GROUP_NOT_FOUND")
        else:
            if not_found:
                # Only a worklist group is marked not found; other stock is simply not counted.
                raise CommandRefused("INVALID_LINE")
            line["group_id"] = None
            line.update(_identity_values(value))
        if not_found:
            if value.get("quantity") not in (None, 0):
                raise CommandRefused("NOT_FOUND_QUANTITY")
            line["quantity"] = 0
        else:
            line["quantity"] = _quantity(value.get("quantity"))
        cleaned.append(line)
    return cleaned


def _identity(values):
    """The stock-group identity key of a line, group or balance (LED-3)."""
    expiry = values["expiry"]
    return (
        str(values["location_id"]),
        str(values["item_id"]),
        str(values["variant_id"]) if values["variant_id"] else None,
        values["lot"],
        expiry.isoformat() if isinstance(expiry, datetime.date) else expiry,
    )


def _row_identity(row):
    return _identity(
        {
            "location_id": row.location_id,
            "item_id": row.item_id,
            "variant_id": row.variant_id,
            "lot": row.lot,
            "expiry": row.expiry,
        }
    )


# Checks against the agency ---------------------------------------------------------------------


def _location(org_id, location_id, *, overlay=None):
    row = overlay.locations.get(str(location_id)) if overlay is not None else None
    if row is None:
        row = StorageLocation.objects.filter(organization_id=org_id, pk=location_id).first()
    if row is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    if row.state != "ACTIVE":
        raise CommandRefused("LOCATION_RETIRED")
    if row.kind == "IN_TRANSIT":
        raise CommandRefused("LOCATION_NOT_COUNTABLE")
    return row


def _item(org_id, item_id, variant_id, *, scope=False, overlay=None):
    """A countable item and variant: inventory stock, not individual property (CAT-2, CAT-3).

    An inactive item can still be counted (CAT-1). A line of an item with variants names its
    variant; a scope may name the item alone to cover all its variants.
    """
    item = overlay.items.get(str(item_id)) if overlay is not None else None
    if item is None:
        item = CatalogItem.objects.filter(organization_id=org_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    if item.kind != "INVENTORY":
        raise CommandRefused("ITEM_NOT_STOCKED")
    if item.tracking_mode == "INDIVIDUAL":
        raise CommandRefused("ITEM_IS_ASSET")
    variant = None
    if variant_id is not None:
        variant = overlay.variants.get(str(variant_id)) if overlay is not None else None
        if variant is None:
            variant = CatalogVariant.objects.filter(
                organization_id=org_id, pk=variant_id, item_id=item.pk
            ).first()
        if variant is None or str(variant.item_id) != str(item.pk):
            raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    elif not scope:
        has_variants = bool(overlay is not None and overlay.variants_by_item.get(str(item.pk)))
        if not has_variants:
            has_variants = CatalogVariant.objects.filter(
                organization_id=org_id, item_id=item.pk
            ).exists()
        if has_variants:
            raise CommandRefused("VARIANT_REQUIRED")
    return item, variant


def _check_line_identity(org_id, access, count, values, *, overlay=None):
    """A line's location, item and variant against the agency and the count's scope (CNT-1)."""
    planned_location = overlay is not None and str(values["location_id"]) in overlay.locations
    if not planned_location and not access.known(values["location_id"]):
        raise CommandRefused("LOCATION_NOT_FOUND")
    _location(org_id, values["location_id"], overlay=overlay)
    item, _variant = _item(org_id, values["item_id"], values["variant_id"], overlay=overlay)
    if not within(access, values["location_id"], count.location_id, overlay=overlay):
        raise CommandRefused("OUT_OF_SCOPE_LOCATION")
    if count.item_id is not None and (
        str(count.item_id) != str(item.pk)
        or (count.variant_id is not None and str(count.variant_id) != str(values["variant_id"]))
    ):
        raise CommandRefused("OUT_OF_SCOPE_ITEM")
    if count.category and item.category != count.category:
        raise CommandRefused("OUT_OF_SCOPE_CATEGORY")


def _balance_for(org_id, values):
    """The existing stock group with this identity, or None (LED-3)."""
    expiry = values["expiry"]
    if isinstance(expiry, str):
        expiry = datetime.date.fromisoformat(expiry)
    key = ledger.group_key(
        item_id=values["item_id"],
        variant_id=values["variant_id"],
        location_id=values["location_id"],
        lot=values["lot"],
        expiry=expiry,
    )
    return StockBalance.objects.filter(organization_id=org_id, group_key=key).first()


def _capture(org_id, access, scope):
    """The session's worklist: the stock groups in scope holding stock now, in sheet order.

    Membership only; the quantity is read to decide membership and is never kept or shown.
    """
    locations = [
        pk
        for pk, state, kind in StorageLocation.objects.filter(organization_id=org_id).values_list(
            "pk", "state", "kind"
        )
        if state == "ACTIVE" and kind != "IN_TRANSIT" and within(access, pk, scope["location_id"])
    ]
    rows = StockBalance.objects.filter(
        organization_id=org_id,
        quantity__gt=0,
        location_id__in=locations,
        item__kind="INVENTORY",
    ).exclude(item__tracking_mode="INDIVIDUAL")
    if scope["item_id"] is not None:
        rows = rows.filter(item_id=scope["item_id"])
        if scope["variant_id"] is not None:
            rows = rows.filter(variant_id=scope["variant_id"])
    if scope["category"]:
        # Compared byte for byte in SQL, before the cap: the column's collation ignores case, and
        # a case variant must neither fill the bounded slice nor hide an exact match.
        rows = rows.alias(scope_category=Collate("item__category", "utf8mb4_bin")).filter(
            scope_category=scope["category"]
        )
    rows = list(
        rows.select_related("item", "variant", "location").order_by(
            "location__name",
            "location_id",
            "item__name",
            "item__internal_id",
            "variant__internal_id",
            "expiry",
            "lot",
            "id",
        )[: MAX_GROUPS + 1]
    )
    if len(rows) > MAX_GROUPS:
        raise CommandRefused("COUNT_SCOPE_TOO_LARGE")
    return rows


def _locked(org_id, count_id, expected=None, *, kind="SESSION"):
    """The count under the agency lock; it must be an open session (at ``expected``)."""
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryCount.objects.select_for_update()
        .filter(organization_id=org_id, pk=count_id)
        .first()
    )
    if row is None:
        raise CommandRefused("COUNT_NOT_FOUND")
    if row.kind != kind or row.status != "OPEN":
        raise CommandRefused("COUNT_NOT_OPEN")
    if expected is not None and row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row


# History --------------------------------------------------------------------------------------


def _text_or_none(value):
    return None if value is None else str(value)


def header_values(row):
    """The count's header as the history records it: sixteen keys; ids are strings, instants
    UTC with microseconds, absent values null."""
    return {
        "kind": row.kind,
        "status": row.status,
        "revision": row.revision,
        "location_id": str(row.location_id),
        "category": row.category,
        "item_id": _text_or_none(row.item_id),
        "variant_id": _text_or_none(row.variant_id),
        "title": row.title,
        "note": row.note,
        "opened_by_id": str(row.opened_by_id),
        "opened_at": instant(row.opened_at),
        "finished_by_id": _text_or_none(row.finished_by_id),
        "finished_at": instant(row.finished_at),
        "cancelled_by_id": _text_or_none(row.cancelled_by_id),
        "cancelled_at": instant(row.cancelled_at),
        "cancel_reason": row.cancel_reason,
    }


def group_values(group):
    """One worklist row: its identity, never a quantity (eight keys)."""
    return {
        "group_number": group.group_number,
        "group_id": str(group.pk),
        "balance_id": str(group.balance_id),
        "location_id": str(group.location_id),
        "item_id": str(group.item_id),
        "variant_id": _text_or_none(group.variant_id),
        "lot": group.lot,
        "expiry": group.expiry.isoformat() if group.expiry else None,
    }


def line_values(line):
    """One count line (fourteen keys)."""
    return {
        "line_id": str(line.pk),
        "line_number": line.line_number,
        "location_id": str(line.location_id),
        "item_id": str(line.item_id),
        "variant_id": _text_or_none(line.variant_id),
        "lot": line.lot,
        "expiry": line.expiry.isoformat() if line.expiry else None,
        "counted_quantity": line.counted_quantity,
        "finding": line.finding,
        "group_id": _text_or_none(line.group_id),
        "balance_id": _text_or_none(line.balance_id),
        "counter_id": str(line.counter_id),
        "counted_at": instant(line.counted_at),
        "replaces_line_id": _text_or_none(line.replaces_id),
    }


def snapshot(row, groups, lines):
    """An event's snapshot: the header after the command, the worklist (``OPENED`` only, else
    empty) and the lines this command recorded, in number order. The database binds it to the
    live rows (``cya_inv_count_evt_bi``)."""
    return {
        **header_values(row),
        "groups": [group_values(group) for group in groups],
        "lines": [line_values(line) for line in lines],
    }


def record_event(receipt, current, row, event_type, audit=None):
    """Append the count's event for this command, written last; fill the audit snapshot."""
    groups = list(row.groups.order_by("group_number")) if event_type == "OPENED" else []
    lines = list(
        InventoryCountLine.objects.filter(count=row, command=receipt).order_by("line_number")
    )
    previous = InventoryCountEvent.objects.filter(count=row).order_by("-sequence").first()
    history = InventoryCountEvent.objects.create(
        organization_id=row.organization_id,
        count=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row, groups, lines),
        recorded_at=receipt.recorded_at,
    )
    if audit is not None:
        audit.update(header_values(row))
        audit["group_count"] = InventoryCountGroup.objects.filter(count=row).count()
        audit["lines"] = [line_values(line) for line in lines]
    return history


def _notify_finished(receipt, row, history):
    """IRP-1 (issue #602): a finished count with a difference awaits review."""
    from cya.inventory import notices

    differences = notices.count_differences(row)
    if differences:
        notices.count(
            receipt,
            row,
            history,
            event="inventory.count_awaiting_review",
            differences=differences,
        )


def _plan(count_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"count_id": count_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_COUNT",
        target_id=count_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _write_line(org_id, row, receipt, current, number, line_id, values):
    return InventoryCountLine.objects.create(
        id=line_id,
        organization_id=org_id,
        count=row,
        line_number=number,
        command=receipt,
        location_id=values["location_id"],
        item_id=values["item_id"],
        variant_id=values["variant_id"],
        lot=values["lot"],
        expiry=values["expiry"],
        counted_quantity=values["quantity"],
        finding=values["finding"],
        group_id=values.get("group_id"),
        balance_id=values["balance_id"],
        counter=current.user,
        counted_at=receipt.recorded_at,
        replaces_id=values.get("replaces_line_id"),
    )


# Commands -------------------------------------------------------------------------------------


def open_count(*, scope, **context):
    """Open a count session over ``scope`` and capture its worklist (CNT-1, CNT-2). Needs manage
    stock and view stock at the scope location (IAZ-1)."""
    org_id = context["organization_id"]
    count_id = new_id()

    def build(actor):
        values = _scope(scope)
        # The agency lock serializes opening with location moves and category changes, which
        # refuse to alter an open session's scope (STO-2, CNT-1).
        Organization.objects.select_for_update().get(pk=org_id)
        access = Access(actor.user)
        if not access.known(values["location_id"]):
            raise CommandRefused("LOCATION_NOT_FOUND")
        if not may_count_at(access, values["location_id"]):
            raise CommandDenied(actor)
        _location(org_id, values["location_id"])
        if values["item_id"] is not None:
            _item(org_id, values["item_id"], values["variant_id"], scope=True)
        groups = _capture(org_id, access, values)
        audit = {}

        def apply(receipt, current):
            row = InventoryCount.objects.create(
                id=count_id,
                organization_id=org_id,
                kind="SESSION",
                status="OPEN",
                opened_by=current.user,
                opened_at=receipt.recorded_at,
                **values,
            )
            for number, balance in enumerate(groups, start=1):
                InventoryCountGroup.objects.create(
                    organization_id=org_id,
                    count=row,
                    group_number=number,
                    balance=balance,
                    location_id=balance.location_id,
                    item_id=balance.item_id,
                    variant_id=balance.variant_id,
                    lot=balance.lot,
                    expiry=balance.expiry,
                )
            history = record_event(receipt, current, row, "OPENED", audit)
            from cya.inventory import notices

            notices.count(receipt, row, history, event="inventory.count_opened")

        return _plan(count_id, apply, audit, body={"group_count": len(groups)})

    return _run(context, "INVENTORY_COUNT_OPEN", {"scope": scope}, build)


def _resolve_lines(org_id, access, actor, row, cleaned):
    """Each line's identity, finding and stock group, checked against the scope, the worklist,
    the lines already recorded and the actor's grants (CNT-1)."""
    groups = {str(group.pk): group for group in InventoryCountGroup.objects.filter(count=row)}
    by_identity = {_row_identity(group): group for group in groups.values()}
    existing = {str(line.pk): line for line in InventoryCountLine.objects.filter(count=row)}
    if len(existing) + len(cleaned) > MAX_COUNT_LINES:
        raise CommandRefused("COUNT_TOO_MANY_LINES")
    replaced = {str(line.replaces_id) for line in existing.values() if line.replaces_id}
    locations = set()
    for line in cleaned:
        if line["group_id"] is not None:
            group = groups.get(line["group_id"])
            if group is None:
                raise CommandRefused("COUNT_GROUP_NOT_FOUND")
            line.update(
                {
                    "location_id": str(group.location_id),
                    "item_id": str(group.item_id),
                    "variant_id": str(group.variant_id) if group.variant_id else None,
                    "lot": group.lot,
                    "expiry": group.expiry,
                }
            )
        _check_line_identity(org_id, access, row, line)
        if line["group_id"] is None:
            # Stock named by its identity that is on the worklist is that worklist group.
            group = by_identity.get(_identity(line))
            line["group_id"] = str(group.pk) if group else None
        if line["not_found"]:
            line["finding"] = "NOT_FOUND"
        else:
            line["finding"] = "COUNTED" if line["group_id"] else "UNEXPECTED"
        balance = _balance_for(org_id, line)
        line["balance_id"] = str(balance.pk) if balance else None
        locations.add(line["location_id"])
        if line["replaces_line_id"] is not None:
            old = existing.get(line["replaces_line_id"])
            if old is None:
                raise CommandRefused("LINE_NOT_FOUND")
            if line["replaces_line_id"] in replaced:
                raise CommandRefused("LINE_ALREADY_REPLACED")
            # A correction keeps the stock group of the line it replaces: a miscounted lot or
            # item is corrected to 0 and the right stock group recorded as a line of its own.
            if _identity(line) != _row_identity(old):
                raise CommandRefused("CORRECTION_IDENTITY_MISMATCH")
            replaced.add(line["replaces_line_id"])
            locations.add(str(old.location_id))
    # Every line, a listed group or unexpected stock, and every line it replaces: manage stock
    # and view stock at its location (CNT-1, IAZ-1).
    for location_id in sorted(locations):
        if not may_count_at(access, location_id):
            raise CommandDenied(actor)
    # At most one current line per stock-group identity: a recount replaces the earlier line.
    current = [_row_identity(line) for key, line in existing.items() if key not in replaced] + [
        _identity(line) for line in cleaned
    ]
    if len(current) != len(set(current)):
        raise CommandRefused("DUPLICATE_COUNT_LINE")


def record_lines(*, count_id, lines, **context):
    """Record one or more lines in an open session (CNT-1). Needs manage stock and view stock at
    each line's location (IAZ-1). No revision: counters work together, and each save is kept as
    it is made."""
    count_id = canonical_id(count_id)
    org_id = context["organization_id"]
    line_ids = [new_id() for _ in range(len(lines))] if isinstance(lines, list | tuple) else []

    def build(actor):
        cleaned = _lines(lines)
        row = _locked(org_id, count_id)
        access = Access(actor.user)
        _resolve_lines(org_id, access, actor, row, cleaned)
        prior = header_values(row)
        audit = {}

        def apply(receipt, current):
            last = (
                InventoryCountLine.objects.filter(count=row)
                .order_by("-line_number")
                .values_list("line_number", flat=True)
                .first()
                or 0
            )
            for offset, (line_id, values) in enumerate(zip(line_ids, cleaned, strict=True)):
                _write_line(org_id, row, receipt, current, last + offset + 1, line_id, values)
            record_event(receipt, current, row, "LINES_RECORDED", audit)

        return _plan(count_id, apply, audit, prior, {"line_ids": line_ids})

    return _run(context, "INVENTORY_COUNT_RECORD", {"count_id": count_id, "lines": lines}, build)


def finish_count(*, count_id, revision, **context):
    """Finish an open session (CNT-3): no balance changes; the count awaits review (#599)."""
    count_id = canonical_id(count_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        row = _locked(org_id, count_id, expected)
        if not may_manage(Access(actor.user), row):
            raise CommandDenied(actor)
        if not InventoryCountLine.objects.filter(count=row).exists():
            raise CommandRefused("COUNT_HAS_NO_LINES")
        prior = header_values(row)
        audit = {}

        def apply(receipt, current):
            row.status = "FINISHED"
            row.finished_by = current.user
            row.finished_at = receipt.recorded_at
            row.revision += 1
            row.save(update_fields=["status", "finished_by", "finished_at", "revision"])
            history = record_event(receipt, current, row, "FINISHED", audit)
            _notify_finished(receipt, row, history)

        return _plan(count_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_COUNT_FINISH",
        {"count_id": count_id, "revision": revision},
        build,
    )


def cancel_count(*, count_id, revision, reason, **context):
    """Cancel an open session with a reason; its lines are kept and never reviewed."""
    count_id = canonical_id(count_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        text = ledger._text(
            reason, limit=MAX_COUNT_CANCEL_REASON, reason="INVALID_REASON", multiline=True
        )
        if not text:
            raise CommandRefused("CANCEL_REASON_REQUIRED")
        row = _locked(org_id, count_id, expected)
        if not may_manage(Access(actor.user), row):
            raise CommandDenied(actor)
        prior = header_values(row)
        audit = {}

        def apply(receipt, current):
            row.status = "CANCELLED"
            row.cancelled_by = current.user
            row.cancelled_at = receipt.recorded_at
            row.cancel_reason = text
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
            record_event(receipt, current, row, "CANCELLED", audit)

        return _plan(count_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_COUNT_CANCEL",
        {"count_id": count_id, "revision": revision, "reason": reason},
        build,
    )


def spot_count(*, line, **context):
    """Record one direct observation as a finished spot count (CNT-1): its scope is the
    observed location and item or variant; the line is COUNTED when that stock group exists,
    otherwise UNEXPECTED. Needs manage stock and view stock at the location (IAZ-1). No balance
    changes (CNT-3)."""
    org_id = context["organization_id"]
    count_id = new_id()
    line_id = new_id()

    def build(actor):
        if not isinstance(line, dict) or set(line) - SPOT_FIELDS:
            raise CommandRefused("INVALID_LINE")
        values = _identity_values(line)
        values["quantity"] = _quantity(line.get("quantity"))
        note = ledger._text(
            line.get("note"), limit=MAX_COUNT_NOTE, reason="INVALID_NOTE", multiline=True
        )
        access = Access(actor.user)
        if not access.known(values["location_id"]):
            raise CommandRefused("LOCATION_NOT_FOUND")
        if not may_count_at(access, values["location_id"]):
            raise CommandDenied(actor)
        _location(org_id, values["location_id"])
        _item(org_id, values["item_id"], values["variant_id"])
        balance = _balance_for(org_id, values)
        values["balance_id"] = str(balance.pk) if balance else None
        values["finding"] = "COUNTED" if balance else "UNEXPECTED"
        audit = {}

        def apply(receipt, current):
            row = InventoryCount.objects.create(
                id=count_id,
                organization_id=org_id,
                kind="SPOT",
                status="FINISHED",
                location_id=values["location_id"],
                item_id=values["item_id"],
                variant_id=values["variant_id"],
                note=note,
                opened_by=current.user,
                opened_at=receipt.recorded_at,
                finished_by=current.user,
                finished_at=receipt.recorded_at,
            )
            _write_line(org_id, row, receipt, current, 1, line_id, values)
            history = record_event(receipt, current, row, "FINISHED", audit)
            _notify_finished(receipt, row, history)

        return _plan(count_id, apply, audit, body={"line_id": line_id})

    return _run(context, "INVENTORY_SPOT_COUNT", {"line": line}, build)


# Reading --------------------------------------------------------------------------------------

LIST_SCAN = 2000


def visible_counts(user, statuses, *, limit=200, show_archived=True):
    """Counts of the given statuses that ``user`` may see, newest first (IAZ-5).

    Returns (counts, more). Only the newest LIST_SCAN counts are considered.
    """
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    rows = InventoryCount.objects.filter(
        organization_id=user.organization_id, status__in=statuses
    ).select_related("location", "item", "variant", "opened_by")
    rows = archive.hide(rows, user.organization_id, "COUNT", show_archived=show_archived)
    rows = list(rows.order_by("-opened_at", "-id")[:LIST_SCAN])
    shown = [row for row in rows if may_view(access, row)]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


def open_total(user):
    """How many open counts ``user`` may see, in full."""
    access = Access(user)
    rows = InventoryCount.objects.filter(organization_id=user.organization_id, status="OPEN")
    return sum(may_view(access, row) for row in rows.iterator())


def current_lines(lines):
    """The lines not replaced by a later line."""
    replaced = {str(line.replaces_id) for line in lines if line.replaces_id}
    return [line for line in lines if str(line.pk) not in replaced]


__all__ = [
    "Access",
    "cancel_count",
    "current_lines",
    "finish_count",
    "location_has_open_count",
    "may_manage",
    "may_view",
    "open_count",
    "open_total",
    "record_event",
    "record_lines",
    "snapshot",
    "spot_count",
    "visible_counts",
    "within",
]
