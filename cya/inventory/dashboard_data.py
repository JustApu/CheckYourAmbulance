"""Permission-filtered figures for the Inventory dashboard (IRP-2, issues #603 and #791).

Each widget gives cards: a figure, what it counts and the list behind it. A figure is a full
count of what the viewer may see, never the length of a bounded list. An unknown cost is said to
be unknown, never shown as zero (CST-4).
"""

from dataclasses import dataclass

from django.urls import reverse

from cya.inventory import costs, counts, discrepancies, holds, reports, stock, thresholds, transfers


@dataclass(frozen=True)
class Card:
    value: str
    label: str
    url: str
    note: str = ""


def _card(count, singular, plural, url_name, query="", note=""):
    url = reverse(url_name) + (f"?{query}" if query else "")
    return Card(f"{count:,}", singular if count == 1 else plural, url, note)


def _stock_levels(user):
    items = stock.count_items(user)
    return (_card(items, "item in stock", "items in stock", "inventory-stock"),)


def _expiry(user):
    return tuple(
        _card(
            stock.count_groups(user, expiry=kind),
            f"{words} stock group",
            f"{words} stock groups",
            "inventory-stock",
            f"expiry={kind}",
        )
        for kind, words in (("expired", "expired"), ("expiring", "soon-to-expire"))
    )


def _discrepancies(user):
    active = discrepancies.visible_discrepancies(
        user, statuses=("OPEN", "INVESTIGATING"), show_archived=False
    ).count()
    return (_card(active, "open discrepancy", "open discrepancies", "inventory-discrepancies"),)


def _transfers(user):
    moving, receivable = transfers.in_transit_totals(user)
    query = "show=in_transit"
    return (
        _card(moving, "transfer in transit", "transfers in transit", "inventory-transfers", query),
        _card(
            receivable,
            "delivery for you to receive",
            "deliveries for you to receive",
            "inventory-transfers",
            query,
        ),
    )


def _counts(user):
    total = counts.open_total(user)
    return (_card(total, "open count", "open counts", "inventory-counts", "show=open"),)


def _replenishment(user):
    states, _visibility = thresholds.states_for(user)

    def short(status):
        return sum(state.status == status for state in states)

    return (
        _card(
            sum(state.usable == 0 for state in states),
            "threshold out of stock",
            "thresholds out of stock",
            "inventory-thresholds",
            "status=OUT_OF_STOCK",
        ),
        # The suggestions page lists exactly these thresholds, with what would refill each.
        _card(
            short(thresholds.BELOW_MINIMUM),
            "threshold below minimum",
            "thresholds below minimum",
            "inventory-replenishment",
        ),
        _card(
            short(thresholds.BELOW_TARGET),
            "threshold below target",
            "thresholds below target",
            "inventory-thresholds",
            f"status={thresholds.BELOW_TARGET}",
        ),
    )


def _quarantine_holds(user):
    return (
        _card(
            stock.count_groups(user, quarantine_only=True),
            "stock group in quarantine",
            "stock groups in quarantine",
            "inventory-stock",
            "quarantine=only",
        ),
        _card(holds.active_total(user), "active hold", "active holds", "inventory-holds"),
    )


def _finance(user):
    value = costs.valuation(user)
    unknown = value.unknown_quantity
    note = f"{unknown:,} unit{'' if unknown == 1 else 's'} with an unknown cost" if unknown else ""
    url = reverse("inventory-value")
    if unknown and not value.known_quantity:
        return (Card("Unknown", "stock value", url, note),)
    return (Card(f"{value.rounded:,}", "known stock value" if note else "stock value", url, note),)


# Each widget's figures and the flag that allows them; the dashboard asks only for shown widgets.
_CARDS = {
    "stock_levels": ("can_view_stock", _stock_levels),
    "expiry": ("can_view_stock", _expiry),
    "discrepancies": ("can_view_discrepancies", _discrepancies),
    "transfers": ("can_transfer", _transfers),
    "counts": ("can_count", _counts),
    "replenishment": ("can_view_thresholds", _replenishment),
    "quarantine_holds": ("can_hold", _quarantine_holds),
    "finance": ("can_view_value", _finance),
}


def widget_cards(user, permissions, key):
    """The cards of widget ``key``, or () when it has none or the viewer may not see it."""
    flag, build = _CARDS.get(key, (None, None))
    return build(user) if build and permissions.get(flag) else ()


def recent_activity(user, permissions):
    """One line on the latest activity, for viewers of the user-activity report."""
    if not permissions.get("can_manage_destinations"):
        return ""
    events = reports.latest_user_activity(user, limit=3)
    if not events:
        return "No recent inventory activity."
    recent = "; ".join(
        f"{event['action']} by {event['actor']} ({event['outcome']})" for event in events
    )
    return f"{recent}."
