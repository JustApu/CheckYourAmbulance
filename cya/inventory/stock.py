"""Stock groups, their usability and the stock view (SPEC 10.7 LOT-2 to LOT-4, issue #585).

Stock is grouped by item or variant, location, lot and expiry (LED-3, LOT-2); two lots or two
dates are never merged. A group is **usable** unless it is expired, held, in a quarantine location
or in transit (LOT-4). Expired stock is still physical stock and is still counted (LOT-3).

- Expired: the agency's date, in its time zone (TIME-5), is after the expiration date (LOT-3).
  Stock without an expiration date never expires.
- Quarantine and in transit: the kind of the group's location (STO-3, MOV-8).
- Held: an active item/lot hold covers its whole scope, and a quantity hold covers its exact
  stock groups (MOV-12, #595).

Reading stock is not audited, because it changes nothing. ``stock_groups`` shows a user only the
groups at locations where they have *view stock* (IAZ-1); other groups are absent, not redacted
(IAZ-5). ``usable_quantity`` is the agency-wide figure that thresholds (#600) and allocation
(#588) use; it is not filtered by user.
"""

import datetime
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from django.db.models import F, Q
from django.utils import timezone

from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.models import CatalogItem, StockBalance, StorageLocation

EXPIRED = "EXPIRED"
HELD = "HELD"
QUARANTINED = "QUARANTINED"
IN_TRANSIT = "IN_TRANSIT"
REASON_LABELS = {
    EXPIRED: "Expired",
    HELD: "Held",
    QUARANTINED: "In quarantine",
    IN_TRANSIT: "In transit",
}
MAX_GROUPS = 2000


def agency_today(organization, at=None):
    """The agency's date at an instant (now by default), in its time zone (TIME-5)."""
    return (at or timezone.now()).astimezone(ZoneInfo(organization.station_zone)).date()


def is_expired(expiry, today):
    """LOT-3: usable through the expiration date, expired from the next day."""
    return expiry is not None and today > expiry


def warning_intervals(organization_id):
    """Inventory's expiration warning intervals: its override, else the agency default (EXW-4)."""
    from cya.core.expiry_warnings import INVENTORY, effective_days

    return effective_days(str(organization_id), INVENTORY)


def expiry_warning(expiry, today, *, item, inventory_days):
    """EXW-1, EXW-2: the smallest interval N the stock expires within, or None.

    The item's own intervals replace Inventory's; unknown expiry and expired stock are never
    classified. Classification only labels stock: it changes no usability (EXW-5) and notifies
    no one (EXW-3).
    """
    from cya.core.expiry_warnings import classify

    if expiry is None:
        return None
    intervals = item.expiry_warning_days if item.expiry_warning_days is not None else inventory_days
    return classify((expiry - today).days, intervals)


def unusable_reasons(*, expiry, location_kind, today, held=False):
    """Why a stock group is not usable (LOT-4), in a fixed order; empty when it is usable."""
    reasons = []
    if is_expired(expiry, today):
        reasons.append(EXPIRED)
    if held:
        reasons.append(HELD)
    if location_kind == "QUARANTINE":
        reasons.append(QUARANTINED)
    elif location_kind == "IN_TRANSIT":
        reasons.append(IN_TRANSIT)
    return tuple(reasons)


@dataclass(frozen=True)
class StockGroup:
    balance_id: str
    item: object
    variant: object
    location: StorageLocation
    lot: str
    expiry: datetime.date | None
    quantity: int
    reasons: tuple
    # EXW-2 (issue #601): the smallest warning interval the group is within, or None.
    warning_days: int | None = None
    held_quantity: int = 0

    @property
    def usable(self):
        return not self.reasons

    @property
    def available_quantity(self):
        """The part a routine operation may use: unheld and otherwise usable (LOT-4)."""
        if any(reason != HELD for reason in self.reasons):
            return 0
        return max(0, self.quantity - self.held_quantity)

    @property
    def reason_labels(self):
        return tuple(REASON_LABELS[reason] for reason in self.reasons)


class _Locations:
    """Each location's path and whether a user may view stock there (IAZ-1), loaded once."""

    def __init__(self, user):
        self.organization_id = user.organization_id
        self.parents = dict(
            StorageLocation.objects.filter(organization_id=user.organization_id).values_list(
                "pk", "parent_id"
            )
        )
        if user.active and user.organization.active:
            self.roles = current_role_ids(user)
            self.entries = current_entries(
                organization_id=user.organization_id, role_ids=self.roles
            )
        else:
            self.roles, self.entries = frozenset(), ()
        self.decisions = {}

    def path(self, location_id):
        path, seen, current = [], set(), location_id
        while current is not None:
            if current in seen or current not in self.parents:
                raise ValueError("invalid location hierarchy")
            seen.add(current)
            path.append(str(current))
            current = self.parents[current]
        return (*path, None)

    def may_view(self, location_id):
        if location_id not in self.decisions:
            self.decisions[location_id] = resolve_access(
                role_ids=self.roles,
                permission="view_stock",
                location_path=self.path(location_id),
                entries=self.entries,
            ).allowed
        return self.decisions[location_id]

    def viewable(self):
        return [pk for pk in self.parents if self.may_view(pk)]


def viewable_location_ids(user):
    """The locations where a user may view stock (IAZ-1)."""
    return _Locations(user).viewable()


def visible_location_names(user):
    """{id: name} of the locations in use where a user may view stock, for a choice in a form.

    A location has the names of those above it, as far up as the user may view them. A location
    that only holds a transfer on its way is never a choice (MOV-8).
    """
    viewable = set(viewable_location_ids(user))
    rows = {
        row.pk: row
        for row in StorageLocation.objects.filter(pk__in=viewable).only(
            "pk", "name", "parent_id", "kind", "state"
        )
    }

    def path(row):
        names = []
        while row is not None:
            names.append(row.name)
            row = rows.get(row.parent_id)
        return " / ".join(reversed(names))

    named = [
        (path(row), str(pk))
        for pk, row in rows.items()
        if row.state == "ACTIVE" and row.kind != "IN_TRANSIT"
    ]
    return {pk: name for name, pk in sorted(named, key=lambda pair: (pair[0].casefold(), pair[1]))}


EXPIRY_FILTERS = ("attention", "expired", "expiring")


def visible_balances(
    user,
    *,
    item_id=None,
    location_id=None,
    beneath=False,
    today,
    expiry=None,
    quarantine_only=False,
):
    """The stock groups with stock that ``user`` may see (IAZ-5), before any bound.

    ``location_id`` keeps one location, or with ``beneath`` also every location under it.
    """
    locations = _Locations(user)
    allowed = locations.viewable()
    if location_id is not None:
        wanted = str(location_id)
        allowed = [
            pk for pk in allowed if str(pk) == wanted or (beneath and wanted in locations.path(pk))
        ]
    rows = StockBalance.objects.filter(
        organization_id=user.organization_id, quantity__gt=0, location_id__in=allowed
    )
    if item_id is not None:
        rows = rows.filter(item_id=item_id)
    if quarantine_only:
        rows = rows.filter(location__kind="QUARANTINE")
    if expiry in ("attention", "expiring"):
        # Filter before paging by each item's exact longest warning interval. Grouping the
        # intervals keeps the query bounded by the configured 1..365-day range, not item count.
        default_days = warning_intervals(user.organization_id)
        candidates = CatalogItem.objects.filter(
            organization_id=user.organization_id, kind="INVENTORY"
        )
        if item_id is not None:
            candidates = candidates.filter(pk=item_id)
        by_maximum = {}
        for catalog_id, override in candidates.values_list("pk", "expiry_warning_days"):
            effective = default_days if override is None else override
            if effective:
                by_maximum.setdefault(max(effective), []).append(catalog_id)
        wanted = Q(expiry__lt=today) if expiry == "attention" else Q(pk__in=[])
        for maximum, catalog_ids in by_maximum.items():
            wanted |= Q(
                item_id__in=catalog_ids,
                expiry__range=(today, today + datetime.timedelta(days=maximum)),
            )
        rows = rows.filter(wanted)
    elif expiry == "expired":
        rows = rows.filter(expiry__lt=today)
    return rows


def count_groups(user, *, expiry=None, quarantine_only=False, today=None):
    """How many stock groups ``user`` may see, in full rather than up to a page's bound."""
    return visible_balances(
        user,
        today=today or agency_today(user.organization),
        expiry=expiry,
        quarantine_only=quarantine_only,
    ).count()


def count_items(user, *, today=None):
    """How many different items ``user`` may see stock of."""
    rows = visible_balances(user, today=today or agency_today(user.organization))
    return rows.values("item_id").distinct().count()


def stock_groups(
    user,
    *,
    item_id=None,
    location_id=None,
    today=None,
    limit=MAX_GROUPS,
    expiry=None,
    quarantine_only=False,
):
    """The stock groups a user may see, with stock, in display order (IAZ-5).

    Ordered by item, variant, location name, expiration date (soonest first, none last) and lot.
    Returns at most ``limit`` groups and whether more exist. ``expiry`` (one of
    EXPIRY_FILTERS) keeps expired stock, stock in its item's active warning window, or both, before
    applying the bound.
    ``quarantine_only`` limits the visible groups to quarantine locations before applying the bound.
    """
    today = today or agency_today(user.organization)
    rows = visible_balances(
        user,
        item_id=item_id,
        location_id=location_id,
        today=today,
        expiry=expiry,
        quarantine_only=quarantine_only,
    )
    rows = list(
        rows.select_related("item", "variant", "location").order_by(
            "item__name",
            "item__internal_id",
            "variant__internal_id",
            "location__name",
            "location_id",
            F("expiry").asc(nulls_last=True),
            "lot",
        )[: limit + 1]
    )
    return build_groups(user.organization_id, rows[:limit], today), len(rows) > limit


def build_groups(organization_id, shown, today):
    """A StockGroup for each of the balances ``shown``, with why it is not usable (LOT-4)."""
    shown = list(shown)
    inventory_days = warning_intervals(organization_id)
    from cya.inventory import holds

    held = holds.held_quantities(shown)
    return [
        StockGroup(
            balance_id=str(row.pk),
            item=row.item,
            variant=row.variant,
            location=row.location,
            lot=row.lot,
            expiry=row.expiry,
            quantity=row.quantity,
            reasons=unusable_reasons(
                expiry=row.expiry,
                location_kind=row.location.kind,
                today=today,
                held=held.get(str(row.pk), 0) > 0,
            ),
            warning_days=expiry_warning(
                row.expiry, today, item=row.item, inventory_days=inventory_days
            ),
            held_quantity=held.get(str(row.pk), 0),
        )
        for row in shown
    ]


def usable_quantity(organization, *, item_id, variant_id=None, today=None):
    """The agency's usable stock of one target in base units (LOT-4).

    Counts groups that are not expired and are in ordinary locations. Thresholds (RPL-1) and
    allocation (MOV-2) compare against this, never against total stock.
    """
    today = today or agency_today(organization)
    rows = list(
        StockBalance.objects.filter(
            organization_id=organization.pk,
            item_id=item_id,
            variant_id=variant_id,
            quantity__gt=0,
            location__kind="ORDINARY",
        ).exclude(expiry__lt=today)
    )
    from cya.inventory import holds

    held = holds.held_quantities(rows)
    return sum(max(0, row.quantity - held.get(str(row.pk), 0)) for row in rows)


def allowed_at_root(user, permission):
    """Whether ``user`` holds ``permission`` at the agency root, which covers every location."""
    from cya.inventory.access import current_entries, current_role_ids, resolve_access

    if not user.active or not user.organization.active:
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=(None,), entries=entries
    ).allowed
