"""The stock page's rows: items under their categories or locations (issue #792).

One page holds PAGE_ITEMS items. An item appears once, with its variants and their stock groups
beneath it (LED-3, LOT-2). Filters combine, and are applied in the database before paging, so the
item count and every total are exact for what the viewer may see (IAZ-5). Quantities are added
only within one item, whose stock all has its base unit; different items are never added together
or treated as interchangeable (CAT-3).

An item without stock is an item the viewer could otherwise see here: OQ-105 lets people with a
stock permission see item names without catalog access. "No stock" always means none at the
locations the viewer may see.
"""

from collections import namedtuple
from dataclasses import dataclass, field, fields
from urllib.parse import urlencode

from django.db.models import F, Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.text import slugify

from cya.inventory import stock, thresholds
from cya.inventory.item_labels import ItemChoice, choice_options
from cya.inventory.models import CatalogItem, CatalogVariant, StorageLocation
from cya.inventory.receiving import Access

PAGE_ITEMS = 50
# Rows drawn for one item; its totals still count every group.
SHOWN_GROUPS = 200
# Whether stock is held is worked out from hold history, not in the database, so a usability
# filter reads the groups it chooses from. Past this many the page asks for a narrower filter.
MAX_JUDGED = 20000
MAX_QUERY = 100

VIEWS = {"category": "Category", "location": "Location"}
AVAILABILITY = {
    "": "In stock",
    "usable": "With usable stock",
    "unusable": "With stock that is not usable",
    "none": "No stock",
    "all": "All items, with or without stock",
}
EXPIRY = {
    "": "Any expiration",
    "attention": "Expired or expiring",
    "expired": "Expired",
    "expiring": "Expiring soon",
}
OUT_OF_STOCK = "OUT_OF_STOCK"
THRESHOLDS = {"": "Any threshold", OUT_OF_STOCK: "Out of stock", **thresholds.STATUS_LABELS}
# A category is free text, so its filter value is marked; UNCATEGORIZED stands for none.
UNCATEGORIZED = "none"
_CATEGORY = "is:"


class TooMuchStock(ValueError):
    """A usability filter would have to read more stock groups than one page may."""


@dataclass(frozen=True)
class Filters:
    q: str = ""
    category: str = ""
    location: str = ""
    expiry: str = ""
    quarantine: str = ""
    availability: str = ""
    threshold: str = ""
    item: str = ""
    view: str = "category"
    page: int = 1

    def query(self, **changes):
        """The page's address with ``changes``; values that are the default are left out."""
        values = {row.name: getattr(self, row.name) for row in fields(self)} | changes
        kept = {
            row.name: values[row.name] for row in fields(self) if values[row.name] != row.default
        }
        return reverse("inventory-stock") + (f"?{urlencode(kept)}" if kept else "")

    @property
    def narrowed(self):
        """Whether anything but the arrangement and the page was chosen."""
        plain = Filters(view=self.view, page=self.page)
        return self != plain


@dataclass
class VariantRow:
    variant: object
    label: str = ""
    ambiguous: bool = False  # reads the same as another choice, so it has no actions (OQ-105)
    groups: list = field(default_factory=list)  # (StockGroup, thresholds here, actions)


@dataclass
class ItemRow:
    item: object
    variants: list
    label: str = ""
    ambiguous: bool = False
    total: int = 0
    usable: int = 0
    group_count: int = 0
    location_count: int = 0
    warnings: tuple = ()
    thresholds: tuple = ()
    actions: tuple = ()
    key: str = ""  # names the row on the page, to open it again later

    @property
    def hidden_groups(self):
        return max(0, self.group_count - SHOWN_GROUPS)


@dataclass
class Section:
    label: str
    key: str = ""
    items: list = field(default_factory=list)


@dataclass
class Page:
    sections: list
    count: int
    number: int
    pages: int


def category_value(category):
    return f"{_CATEGORY}{category}" if category else UNCATEGORIZED


def _in_category(prefix, value):
    """The condition for a category filter value; ``prefix`` leads to the item."""
    if value == UNCATEGORIZED:
        return Q(**{f"{prefix}category": ""})
    return Q(**{f"{prefix}category": value.removeprefix(_CATEGORY)})


def _matching(prefix, text, *, technical):
    """Every word must match the item. Its internal ID counts only for people with catalog access
    (OQ-105)."""
    condition = Q()
    for word in text.split():
        found = (
            Q(**{f"{prefix}name__icontains": word})
            | Q(**{f"{prefix}alternate_names__icontains": word})
            | Q(**{f"{prefix}category__icontains": word})
            | Q(**{f"{prefix}description__icontains": word})
        )
        if technical:
            found |= Q(**{f"{prefix}internal_id__icontains": word})
        condition &= found
    return condition


def categories(user):
    """``(value, label)`` for the category filter: those of the agency's stocked items."""
    names = _stocked(user).order_by("category").values_list("category", flat=True).distinct()
    names = list(names)
    found = [(category_value(name), name) for name in names if name]
    return found + ([(UNCATEGORIZED, "Uncategorized")] if "" in names else [])


def _stocked(user):
    """The items that can have stock here: assets tracked one by one are property (PROP-2)."""
    return CatalogItem.objects.filter(
        organization_id=user.organization_id, kind="INVENTORY"
    ).exclude(tracking_mode="INDIVIDUAL")


def _with_status(user, status):
    """The items with a visible threshold of ``status``."""
    states, _visibility = thresholds.states_for(user)
    if status == OUT_OF_STOCK:
        return {state.threshold.item_id for state in states if state.usable == 0}
    return {state.threshold.item_id for state in states if state.status == status}


def _judged(user, rows, today, availability):
    """Only the groups with, or with some, usable or unusable stock (LOT-4)."""
    found = list(rows.select_related("item", "variant", "location")[: MAX_JUDGED + 1])
    if len(found) > MAX_JUDGED:
        raise TooMuchStock("too many stock groups to judge")
    groups = stock.build_groups(user.organization_id, found, today)
    keep = [
        group.balance_id
        for group in groups
        if (
            group.available_quantity > 0
            if availability == "usable"
            else group.available_quantity < group.quantity
        )
    ]
    return rows.filter(pk__in=keep)


def _order(prefix=""):
    return (
        f"{prefix}category",
        f"{prefix}name",
        f"{prefix}internal_id",
        f"{prefix}id",
    )


def build(user, filters, *, today=None, access=None):
    """The page of ``filters`` for ``user``, as a Page of Sections."""
    today = today or stock.agency_today(user.organization)
    access = access or Access(user)
    technical = stock.allowed_at_root(user, "catalog")
    rows = stock.visible_balances(
        user,
        item_id=filters.item or None,
        location_id=filters.location or None,
        beneath=True,
        today=today,
        expiry=filters.expiry or None,
        quarantine_only=filters.quarantine == "only",
    )
    items = _stocked(user)
    if filters.item:
        items = items.filter(pk=filters.item)
    if filters.category:
        rows = rows.filter(_in_category("item__", filters.category))
        items = items.filter(_in_category("", filters.category))
    if filters.q:
        # Lots are stored case by case, but people search for them in any case.
        rows = rows.alias(lot_lower=Lower("lot")).filter(
            _matching("item__", filters.q, technical=technical)
            | Q(lot_lower__contains=filters.q.lower())
        )
        items = items.filter(_matching("", filters.q, technical=technical))
    if filters.threshold:
        wanted = _with_status(user, filters.threshold)
        rows = rows.filter(item_id__in=wanted)
        items = items.filter(pk__in=wanted)
    if filters.availability in ("usable", "unusable"):
        rows = _judged(user, rows, today, filters.availability)

    if filters.view == "location" and filters.availability not in ("none", "all"):
        return _by_location(user, filters, rows, today, access)
    return _by_category(user, filters, rows, items, today, access)


def _slice(filters, count):
    pages = max(1, -(-count // PAGE_ITEMS))
    number = min(max(1, filters.page), pages)
    start = (number - 1) * PAGE_ITEMS
    return number, pages, slice(start, start + PAGE_ITEMS)


def _by_category(user, filters, rows, items, today, access):
    stocked = rows.order_by().values("item_id")
    if filters.availability == "none":
        chosen = items.filter(active=True).exclude(pk__in=stocked)
        rows = rows.none()
    elif filters.availability == "all" or (
        # A threshold is most often short because nothing is left, so the item must still show.
        filters.threshold and not (filters.availability or filters.expiry or filters.quarantine)
    ):
        chosen = items.filter(Q(active=True) | Q(pk__in=stocked))
    else:
        chosen = CatalogItem.objects.filter(organization_id=user.organization_id, pk__in=stocked)
    count = chosen.count()
    number, pages, window = _slice(filters, count)
    # Uncategorized items come last.
    ordered = list(
        chosen.annotate(uncategorized=Q(category="")).order_by("uncategorized", *_order())[window]
    )
    found = {item.pk: [] for item in ordered}
    for balance in _groups_of(rows.filter(item_id__in=list(found))):
        found[balance.item_id].append(balance)
    units = [(item, found[item.pk]) for item in ordered]
    sections = []
    for item, row in zip(ordered, _rows(user, units, today, access), strict=True):
        label = item.category or "Uncategorized"
        if not sections or sections[-1].label != label:
            sections.append(Section(label, slugify(label) or "section"))
        sections[-1].items.append(row)
    return Page(sections, count, number, pages)


def _by_location(user, filters, rows, today, access):
    """One row for each item at each location."""
    pairs = (
        rows.order_by("location__name", "location_id", *_order("item__"))
        .values_list("location_id", "item_id")
        .distinct()
    )
    count = pairs.count()
    number, pages, window = _slice(filters, count)
    chosen = list(pairs[window])
    condition = Q(pk__in=[])
    for location_id, item_id in chosen:
        condition |= Q(location_id=location_id, item_id=item_id)
    found = {pair: [] for pair in chosen}
    for balance in _groups_of(rows.filter(condition)):
        found[(balance.location_id, balance.item_id)].append(balance)
    # A group used up since the pairs were read leaves an empty pair.
    units = [(balances[0].item, balances) for balances in found.values() if balances]
    sections, last = [], None
    for (_item, balances), row in zip(units, _rows(user, units, today, access), strict=True):
        location = balances[0].location
        if location.pk != last:
            sections.append(Section(location.name, str(location.pk)))
            last = location.pk
        row.key = f"{location.pk}-{row.item.pk}"
        sections[-1].items.append(row)
    return Page(sections, count, number, pages)


def _groups_of(rows):
    """The stock groups of one page, in the order they are listed. The totals need every group, so
    a page with more than MAX_JUDGED is refused rather than counted in part."""
    found = list(
        rows.select_related("item", "variant", "location").order_by(
            "item_id",
            F("variant__internal_id").asc(nulls_first=True),
            "location__name",
            "location_id",
            F("expiry").asc(nulls_last=True),
            "lot",
            "id",
        )[: MAX_JUDGED + 1]
    )
    if len(found) > MAX_JUDGED:
        raise TooMuchStock
    return found


def _rows(user, units, today, access):
    """An ItemRow for each ``(item, balances)``."""
    everything = [balance for _item, balances in units for balance in balances]
    groups = {
        group.balance_id: group
        for group in stock.build_groups(user.organization_id, everything, today)
    }
    states = {}
    for state in thresholds.item_states(user, {item.pk for item, _balances in units}):
        states.setdefault(state.threshold.item_id, []).append(state)
    names = _names(user, units)
    return [
        _row(
            item,
            [groups[str(row.pk)] for row in balances],
            states.get(item.pk, ()),
            access,
            names,
        )
        for item, balances in units
    ]


def _names(user, units):
    """``(labels, ambiguous keys)`` of the listed items and variants, as a picker would show them.

    An action names one exact record, so a record that reads the same as another has none: the
    viewer could not tell which one they chose (OQ-105). The comparison takes in the
    active items this page can list and whatever it lists now, not property or other records.
    """
    items = {item.pk: item for item, _balances in units}
    variants = {
        row.variant_id: row.variant for _item, balances in units for row in balances if row.variant
    }
    names = {item.name for item in items.values()}
    for item in _stocked(user).filter(name__in=names, active=True):
        items.setdefault(item.pk, item)
    for variant in CatalogVariant.objects.filter(
        organization_id=user.organization_id, item__in=items, active=True
    ):
        variants.setdefault(variant.pk, variant)
    varied = {variant.item_id for variant in variants.values()}
    whole = [ItemChoice(str(pk), item) for pk, item in items.items()]
    exact = [ItemChoice(str(pk), item) for pk, item in items.items() if pk not in varied]
    exact += [ItemChoice(str(pk), items[row.item_id], row) for pk, row in variants.items()]
    labels, ambiguous = {}, set()
    for choices in (whole, exact):
        options, _any, omitted = choice_options(choices)
        labels |= dict(options) | omitted
        ambiguous |= set(omitted)
    return labels, ambiguous


def _row(item, groups, states, access, names):
    labels, ambiguous = names
    variants = []
    for group in groups[:SHOWN_GROUPS]:
        if not variants or variants[-1].variant != group.variant:
            key = str(group.variant.pk if group.variant else item.pk)
            variants.append(VariantRow(group.variant, labels[key], key in ambiguous))
        offered = [] if variants[-1].ambiguous else actions(access, group)
        variants[-1].groups.append((group, _here(group, states), offered))
    warnings = []
    for reason, label in stock.REASON_LABELS.items():
        amount = sum(
            group.held_quantity if reason == stock.HELD else group.quantity
            for group in groups
            if reason in group.reasons
        )
        if amount:
            warnings.append(f"{amount:,} {label.lower()}")
    expiring = sum(group.quantity for group in groups if group.warning_days)
    if expiring:
        warnings.append(f"{expiring:,} expiring soon")
    if any(state.status == thresholds.BELOW_MINIMUM for state in states):
        warnings.append("below minimum")
    return ItemRow(
        item=item,
        variants=variants,
        label=labels[str(item.pk)],
        ambiguous=not groups and str(item.pk) in ambiguous,
        total=sum(group.quantity for group in groups),
        usable=sum(group.available_quantity for group in groups),
        group_count=len(groups),
        location_count=len({group.location.pk for group in groups}),
        warnings=tuple(warnings),
        thresholds=tuple(states),
        actions=() if groups or str(item.pk) in ambiguous else tuple(item_actions(access, item)),
        key=str(item.pk),
    )


def _here(group, states):
    """The thresholds of exactly this location, for this variant or the whole item (RPL-1)."""
    return [
        state
        for state in states
        if state.threshold.scope == "DIRECT"
        and state.threshold.location_id == group.location.pk
        and state.threshold.variant_id in (None, group.variant.pk if group.variant else None)
    ]


# What may be done with one stock group: its name, the page it starts on, the permission it needs
# there, and when it is left out. Each page still decides for itself what is allowed.
Action = namedtuple("Action", "label url")
_USABLE, _LOT, _ACTIVE = "usable", "lot", "active"
_CONSUMABLE, _RETURNABLE = "CONSUMABLE", "RETURNABLE"
_ACTIONS = (
    ("Issue", "inventory-withdrawal-new", "withdraw", {_ACTIVE, _USABLE, _CONSUMABLE}),
    # A returnable item is assigned to someone who must give it back, not used up (PROP-1).
    ("Assign", "inventory-property", "property", {_ACTIVE, _USABLE, _RETURNABLE}),
    ("Transfer", "inventory-transfer-new", "manage_stock", {_USABLE}),
    ("Receive more", "inventory-receipt-new", "manage_stock", {_ACTIVE}),
    ("Return", "inventory-return-new", "manage_stock", {_CONSUMABLE}),
    ("Dispose", "inventory-disposition-new", "adjust", set()),
    ("Count", "inventory-count-spot", "manage_stock", set()),
    ("Hold", "inventory-hold-new", "adjust", set()),
    ("Label", "inventory-labels", "view_stock", set()),
    ("Lot history", "inventory-recall", "view_stock", {_LOT}),
)


def actions(access, group):
    """What the viewer may start with ``group``, in the order of _ACTIONS.

    The address names the exact item, variant, location and stock group, for the page to start
    from. Stock that is not usable is not issued, assigned or transferred for use (LOT-3, LOT-4).
    An item or variant no longer in use is not issued, assigned or received; what is left of it can
    still be moved, returned, counted, held or disposed of.
    """
    location = group.location
    if location.state != "ACTIVE" or location.kind == "IN_TRANSIT":
        return []
    holds_true = {group.item.tracking_mode}
    if group.item.active and (group.variant is None or group.variant.active):
        holds_true.add(_ACTIVE)
    if group.available_quantity:
        holds_true.add(_USABLE)
    if group.lot:
        holds_true.add(_LOT)
    return [
        Action(label, f"{reverse(name)}?{urlencode(_context(name, group))}")
        for label, name, permission, needs in _ACTIONS
        if needs <= holds_true and access.may(permission, location.pk)
    ]


def _context(name, group):
    item_id, location_id = str(group.item.pk), str(group.location.pk)
    variant_id = str(group.variant.pk) if group.variant is not None else ""
    target = f"{item_id}/{variant_id}" if variant_id else item_id
    lot = {"lot": group.lot, "expiry": group.expiry.isoformat() if group.expiry else ""}
    if name == "inventory-labels":
        found = {"kind": "STOCK_GROUP", "item": item_id, "variant": variant_id}
        found |= {"location": location_id, **lot}
    elif name == "inventory-recall":
        found = {"item_id": item_id, "variant_id": variant_id, **lot}
    elif name == "inventory-property":
        found = {"item": target, "source": location_id}
    else:
        found = {"target": target, "source": location_id, "group": group.balance_id}
    return {key: value for key, value in found.items() if value}


def item_actions(access, item):
    """What the viewer may start with an item that has no stock to choose from."""
    if not item.active or not access.anywhere("manage_stock"):
        return []
    return [
        Action("Receive", f"{reverse('inventory-receipt-new')}?{urlencode({'target': item.pk})}")
    ]


def locations(user):
    """``(id, label)`` of the active locations for the filter, in tree order by full path."""
    viewable = set(stock.viewable_location_ids(user))
    known = {
        row.pk: row for row in StorageLocation.objects.filter(organization_id=user.organization_id)
    }
    found = []
    for pk in viewable:
        row = known[pk]
        if row.state != "ACTIVE":
            continue
        # A parent the viewer may not see is left out of the path (IAZ-5).
        names, current = [], row
        while current is not None:
            if current.pk in viewable:
                names.append(current.name)
            current = known.get(current.parent_id)
        label = " › ".join(reversed(names))
        found.append((str(pk), label + (" (quarantine)" if row.kind == "QUARANTINE" else "")))
    return sorted(found, key=lambda pair: (pair[1].casefold(), pair[0]))
