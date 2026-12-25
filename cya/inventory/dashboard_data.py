"""Permission-filtered summaries for Inventory dashboard widgets (IRP-2, issue #603)."""

from cya.inventory import costs, counts, discrepancies, holds, reports, stock, thresholds, transfers
from cya.inventory.models import StockHold
from cya.inventory.receiving import Access


def _count_text(count, more=False):
    return f"At least {count}" if more else str(count)


def widget_summaries(user, permissions, widget_keys=None):
    """Return small summaries from the same visibility services as the linked pages."""
    selected = set(widget_keys) if widget_keys is not None else None

    def wanted(key):
        return selected is None or key in selected

    result = {}
    if permissions.get("can_view_stock") and (wanted("stock_levels") or wanted("expiry")):
        if wanted("stock_levels"):
            groups, more = stock.stock_groups(user, limit=200)
            result["stock_levels"] = (
                f"{_count_text(len(groups), more)} visible stock groups; "
                f"{sum(group.quantity for group in groups)} units in the displayed groups."
            )
        if wanted("expiry"):
            attention, more_attention = stock.stock_groups(user, limit=200, attention_only=True)
            result["expiry"] = (
                f"{_count_text(len(attention), more_attention)} expiring or expired stock groups."
            )

    if wanted("discrepancies") and permissions.get("can_view_discrepancies"):
        active_discrepancies = discrepancies.visible_discrepancies(
            user, statuses=("OPEN", "INVESTIGATING"), show_archived=False
        )
        result["discrepancies"] = f"{active_discrepancies.count()} active discrepancies."

    if wanted("transfers") and permissions.get("can_transfer"):
        in_transit, more = transfers.visible_transfers(user, "IN_TRANSIT", show_archived=False)
        incoming, more_incoming = transfers.incoming_transfers(user)
        result["transfers"] = (
            f"{_count_text(len(in_transit), more)} transfers in transit; "
            f"{_count_text(len(incoming), more_incoming)} awaiting your receipt."
        )

    if wanted("counts") and permissions.get("can_count"):
        open_counts, more = counts.visible_counts(user, ("OPEN",), show_archived=False)
        result["counts"] = f"{_count_text(len(open_counts), more)} open counts."

    if wanted("replenishment") and permissions.get("can_view_thresholds"):
        states, _visibility = thresholds.states_for(user)
        below_minimum = sum(state.status == thresholds.BELOW_MINIMUM for state in states)
        below_target = sum(state.status == thresholds.BELOW_TARGET for state in states)
        result["replenishment"] = f"{below_minimum} below minimum; {below_target} below target."

    if wanted("quarantine_holds") and permissions.get("can_hold"):
        quarantined, more_quarantined = stock.stock_groups(
            user, limit=200, quarantine_only=True
        )
        access = Access(user)
        rows = list(
            StockHold.objects.filter(organization_id=user.organization_id)
            .select_related("location")
            .order_by("-recorded_at", "-id")[:2000]
        )
        visible = [row for row in rows if holds.may_view(access, row)]
        active = sum(state.active for state in holds.hold_states(visible))
        result["quarantine_holds"] = (
            f"{_count_text(len(quarantined), more_quarantined)} stock groups in quarantine; "
            f"{_count_text(active, len(rows) == 2000)} active holds in visible history."
        )

    if wanted("finance") and permissions.get("can_view_value"):
        value = costs.valuation(user)
        completeness = (
            "complete" if value.complete else f"{value.unknown_quantity} units have unknown cost"
        )
        result["finance"] = f"Known stock value {value.rounded}; valuation {completeness}."

    if wanted("recent_activity") and permissions.get("can_manage_destinations"):
        events = reports.latest_user_activity(user, limit=3)
        if events:
            recent = "; ".join(
                f"{event['action']} by {event['actor']} ({event['outcome']})" for event in events
            )
            result["recent_activity"] = f"Recent activity: {recent}."
        else:
            result["recent_activity"] = "No recent inventory activity."
    return result
