"""Permission-aware Inventory dashboard widget definitions and layout normalization (IRP-2).

The home page supplies the current permission flags. A saved layout can arrange or hide widgets
the viewer is allowed to see, but cannot grant access to a widget or preserve an inaccessible
widget in the rendered layout.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Widget:
    key: str
    label: str
    permissions: tuple[str, ...]
    url_name: str | None = None
    url_query: str | None = None

    def available(self, granted):
        """A widget is available when at least one listed capability is present."""
        return any(bool(granted.get(permission)) for permission in self.permissions)


@dataclass(frozen=True)
class QuickAction:
    label: str
    url_name: str
    permission: str


# In order of everyday use: the first QUICK_ACTIONS_SHOWN a viewer may use are buttons, and the
# rest are under "More actions".
QUICK_ACTIONS = (
    QuickAction("Receive stock", "inventory-receipt-new", "can_manage_stock"),
    QuickAction("Issue stock", "inventory-withdrawal-new", "can_start_withdrawal"),
    QuickAction("Start a transfer", "inventory-transfer-new", "can_manage_stock"),
    QuickAction("Scan a code", "inventory-scan", "can_scan"),
    QuickAction("Spot count", "inventory-count-spot", "can_count_workflow"),
    QuickAction("Return stock", "inventory-return-new", "can_manage_stock"),
    QuickAction("Record a disposition", "inventory-disposition-new", "can_adjust"),
    QuickAction("Place a hold", "inventory-hold-new", "can_adjust"),
    QuickAction(
        "Start a property audit", "inventory-property-audit-new", "can_use_property_audits"
    ),
)
QUICK_ACTIONS_SHOWN = 5


# Order is the default order for each viewer. Availability is evaluated on every request from
# current Inventory permissions, so defaults and saved layouts never become stale grants.
WIDGETS = (
    Widget(
        "quick_actions",
        "Quick actions",
        tuple(dict.fromkeys(action.permission for action in QUICK_ACTIONS)),
        None,
    ),
    Widget("stock_levels", "Stock levels", ("can_view_stock",), "inventory-stock"),
    Widget(
        "expiry",
        "Expiring and expired stock",
        ("can_view_stock",),
        "inventory-stock",
        "expiry=attention",
    ),
    Widget(
        "discrepancies",
        "Discrepancies",
        ("can_view_discrepancies",),
        "inventory-discrepancies",
    ),
    Widget("transfers", "Transfers", ("can_transfer",), "inventory-transfers", "show=in_transit"),
    Widget("counts", "Counts", ("can_count",), "inventory-counts", "show=open"),
    Widget("replenishment", "Replenishment", ("can_view_thresholds",), "inventory-replenishment"),
    Widget(
        "quarantine_holds",
        "Quarantine and holds",
        ("can_hold",),
        "inventory-stock",
        "quarantine=only",
    ),
    Widget("finance", "Stock value", ("can_view_value",), "inventory-value"),
    Widget(
        "recent_activity",
        "Recent activity",
        ("can_manage_destinations",),
        "inventory-activity",
    ),
)

WIDGET_BY_KEY = {widget.key: widget for widget in WIDGETS}
WIDGET_KEYS = tuple(WIDGET_BY_KEY)


class InvalidDashboardLayout(ValueError):
    """A submitted dashboard layout is malformed or names an unknown widget."""


def available_widget_keys(permissions):
    """Return the dashboard widgets the user's current permission context allows."""
    return tuple(widget.key for widget in WIDGETS if widget.available(permissions))


def default_layout(permissions):
    """A new user's default layout, derived from current permissions."""
    return {"order": list(available_widget_keys(permissions)), "hidden": []}


def available_quick_actions(permissions):
    """Return only actions whose existing workflow permission flag is currently granted."""
    return tuple(action for action in QUICK_ACTIONS if permissions.get(action.permission))


def validate_layout(permissions, order, hidden):
    """Validate a submitted layout against current permissions.

    ``order`` must be a duplicate-free permutation of every currently available widget. ``hidden``
    may name any subset of those widgets. Requiring a complete order means a client cannot
    accidentally make a newly introduced widget disappear for an existing user.
    """
    if not isinstance(order, list) or any(not isinstance(key, str) for key in order):
        raise InvalidDashboardLayout("widget order must be a list of widget keys")
    if not isinstance(hidden, list) or any(not isinstance(key, str) for key in hidden):
        raise InvalidDashboardLayout("hidden widgets must be a list of widget keys")

    available = set(available_widget_keys(permissions))
    submitted_order = set(order)
    if len(submitted_order) != len(order):
        raise InvalidDashboardLayout("widget order contains duplicates")
    if submitted_order != available:
        raise InvalidDashboardLayout("widget order must contain each available widget exactly once")
    submitted_hidden = set(hidden)
    if len(submitted_hidden) != len(hidden) or not submitted_hidden <= available:
        raise InvalidDashboardLayout("hidden widgets must be unique and currently available")
    return {"order": list(order), "hidden": list(hidden)}


def validate_positioned_layout(permissions, positions, hidden):
    """Validate the numeric order fields used by the accessible dashboard layout form."""
    if not isinstance(positions, Mapping):
        raise InvalidDashboardLayout("widget positions must be a mapping")
    available = available_widget_keys(permissions)
    if set(positions) != set(available):
        raise InvalidDashboardLayout("widget positions must include every available widget")
    numbered = {}
    for key in available:
        value = positions[key]
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise InvalidDashboardLayout("widget positions must be positive integers")
        try:
            numbered[key] = int(value) if isinstance(value, int) else int(value.strip())
        except (TypeError, ValueError):
            raise InvalidDashboardLayout("widget positions must be positive integers") from None
    if sorted(numbered.values()) != list(range(1, len(available) + 1)):
        raise InvalidDashboardLayout("widget positions must be unique and consecutive")
    order = sorted(available, key=numbered.__getitem__)
    return validate_layout(permissions, order, hidden)


def normalized_layout(permissions, saved=None):
    """Return a safe, complete layout view without changing the saved preference.

    A permission loss removes that widget from the response immediately. If permission later
    returns, a still-valid saved preference can take effect again because this function never
    writes or rewrites the saved record. Stale entries are ignored, new widgets use default order,
    and hidden state applies only to currently available widgets.
    """
    available = available_widget_keys(permissions)
    if saved is None:
        saved = default_layout(permissions)
    if not isinstance(saved, Mapping):
        saved = default_layout(permissions)
    order = saved.get("order")
    hidden = saved.get("hidden")
    if not isinstance(order, Sequence) or isinstance(order, (str, bytes)):
        order = ()
    if not isinstance(hidden, Sequence) or isinstance(hidden, (str, bytes)):
        hidden = ()

    allowed = set(available)
    result = []
    for key in order:
        if isinstance(key, str) and key in allowed and key not in result:
            result.append(key)
    result.extend(key for key in available if key not in result)
    hidden_keys = {key for key in hidden if isinstance(key, str) and key in allowed}
    return {"order": result, "hidden": [key for key in result if key in hidden_keys]}


def rendered_layout(permissions, saved=None):
    """Return the ordered visible widget keys, filtering hidden and inaccessible preferences."""
    layout = normalized_layout(permissions, saved)
    hidden = set(layout["hidden"])
    return [key for key in layout["order"] if key not in hidden]


def ordered_widgets(permissions, saved=None):
    """Return permitted widget definitions in the viewer's saved/default visible order."""
    return tuple(WIDGET_BY_KEY[key] for key in rendered_layout(permissions, saved))


def layout_controls(permissions, saved=None):
    """Return accessible position and visibility fields for every currently available widget."""
    layout = normalized_layout(permissions, saved)
    hidden = set(layout["hidden"])
    defaults = {
        key: position for position, key in enumerate(available_widget_keys(permissions), start=1)
    }
    return tuple(
        {
            "widget": WIDGET_BY_KEY[key],
            "position": position,
            "hidden": key in hidden,
            "default_position": defaults[key],
        }
        for position, key in enumerate(layout["order"], start=1)
    )
