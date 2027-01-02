# Inventory dashboard

The Inventory home page is a permission-aware dashboard (SPEC §10.12 IRP-2, issue #603; compact page, issue #791). It offers quick actions and widgets for stock levels, expiring and expired stock, discrepancies, transfers, counts, replenishment, quarantine and holds, stock value, and recent activity. Every other page is reached from the workspace navigation above it (see [Inventory workspaces](application-shell.md#inventory-workspaces-issues-717-and-789)).

When property audits are due or overdue, their count remains visible at the top of the dashboard.

## Permissions and links

Widget defaults are derived from the signed-in user's current Inventory permissions. Quick actions use the same permission flags as their existing pages. The dashboard recalculates availability on each request. Every destination continues to enforce its own location and agency-root checks, so a saved layout cannot grant access.

The page starts with up to five everyday actions as buttons (receive, issue, transfer, scan, spot count); the other permitted actions open under **More actions**. The figures below use the same cards as the ambulance home page, and each card opens the list behind it.

Expired stock and stock within an active expiration-warning interval are separate cards. They link to Stock with `expiry=expired` and `expiry=expiring`; the `expiry=attention` filter still shows both. Items with unknown expiration dates are not classified as expiring. The filter does not change whether stock is usable. The quarantine and holds widget counts the visible stock groups in quarantine locations and the visible active holds. It links to Stock with `quarantine=only` and to the hold list. The quarantine filter is applied before the stock-list bound. Replenishment shows thresholds out of stock (nothing usable, `status=OUT_OF_STOCK` on Stock thresholds), below minimum (linked to Replenishment suggestions) and below target. A threshold out of stock is also counted by its level status.

Figures are read on each request under the same visibility rules as the linked pages. Each is a full count of what the viewer may see, even where the linked list shows only its first rows, and never includes a location the viewer may not see. Financial value appears only to users with financial view. Stock with an unknown cost is reported beside the known value; when no cost is known, the card says "Unknown", not zero. Recent activity is a human-readable projection of permitted Inventory events. The preview and feed tell only events, and lines of them, at locations where the viewer may see stock now; a transfer needs both of its locations. Events are read in bounded parts, so a long history never makes the page unavailable, and the feed offers older activity. The preview shows completed stock work and leaves out drafts and housekeeping jobs; when it stops before finding any, it says so. They omit technical action and record identifiers, snapshots, and cost data. The existing user-activity report and export retain their audit-level contract and permission checks. If a summary read fails, the dashboard keeps its authorized links and layout controls, shows that card as "Unavailable" with its link, and displays an availability message.

The recent-activity widget is available only to users who may run the Inventory `user_activity` report. Its link opens the human-readable activity feed, which uses the same existing report permission while applying the event-specific visibility checks described above.

## Speed (issue #897)

`cya/inventory/tests/dashboard_benchmark.py` times the page and each widget on synthetic stock; its docstring has the command. It is not part of the test suite. It hides Stock value with the saved layout, as a person would, and a hidden widget is never read (`test_a_hidden_widget_is_not_read`).

It showed that Stock value was the slow part: before the change, its queries grew with the stock, while the other widgets each took under 30 ms. The valuation now reads history in bulk (see [inventory costs](inventory-costs.md)); `test_more_stock_does_not_mean_more_valuation_queries` keeps it so. Nothing is cached, so every figure is current on each load. Stock value stays shown by default to users with financial view.

Server time in one process on one test host, the median of seven repeats, with queries:

| Stocked items (groups, ledger lines) | Before, shown | Before, hidden | After, shown | After, hidden |
|---|---|---|---|---|
| 30 (120, 540) | 573 ms, 771 | 109 ms, 120 | 146 ms, 130 | 118 ms, 120 |
| 120 (480, 2160) | 1805 ms, 2661 | 129 ms, 120 | 206 ms, 130 | 126 ms, 120 |

The queries no longer grow with the stock. Replaying the history still takes time in proportion to its length: Stock value alone took 25 ms with 30 items and 71 ms with 120.

These are times for building the page only. They leave out the network, the browser and other work on the server.

## Saved layout

Each user's order and hidden-widget choices are stored in an organization-scoped `inventory_dashboard_preference` row. The row is written through the audited `SAVE_INVENTORY_DASHBOARD` command, attributed to that user, with the prior and new layouts in the audit snapshots. Repeated submissions with the same operation ID replay the original result. Reusing an operation ID for different layout details is reported as a conflict and does not say that the new layout was saved. The form preserves the attempted positions and hidden choices and issues a fresh operation ID for the next submission. Concurrent first saves are serialized on the user row.

On read, stale or inaccessible widget names are discarded and newly available widgets are appended in default order. A widget hidden earlier may reappear after its permission returns. Saving requires one unique position for every currently available widget and permits hiding only available widgets. If the preference store is unavailable, the page shows permission-based defaults and reports that the saved layout could not be loaded.

The settings form keeps one row for each currently available widget. With JavaScript disabled, each row exposes a labeled numeric position and a Hide checkbox, so the complete order and visibility choices can still be saved. The server rejects missing, duplicate, nonconsecutive or inaccessible positions and hidden widgets. With JavaScript, Move up and Move down controls and a drag handle update those same numeric values; keyboard movement keeps focus on a usable move control, and a live status announces the new position. The Hide checkbox remains independent of order. Restore defaults uses the current permission-based order and clears hidden choices, while Cancel changes reloads the last saved layout. Restore defaults and the move controls are enhancements and do not replace the numeric fallback.

The save action has a separate POST-only route. The read route remains read-only, and the write route is excluded from view-as and offboarding read allowlists.
