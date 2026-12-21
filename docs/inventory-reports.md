# Inventory reports and exports

SPEC 10.12 IRP-3, §14 RPT-2/RPT-3/RPT-8, CST-3/CST-4 and PROP-14; [issue #604](https://github.com/JustApu/CheckYourAmbulance/issues/604).

Code:
- `cya/inventory/reports.py`: report definitions, permission-filtered reads, bounded query/aggregation, CSV/XLSX rendering and saved-definition commands;
- `cya/inventory/report_views.py`: the report page, saved-definition POSTs and audited export downloads;
- `cya/inventory/templates/inventory/reports.html`: filters, columns, grouping, sort, saved definitions and accessible results;
- `cya/inventory/models.py` (`SavedFilter`) and migration `0070_inventory_reports`: the `saved_filter` table.

## Report types

| Kind | Contents |
|---|---|
| `stock` | Current stock, or stock at an effective date with the `as_of` filter; quantity, usable quantity, held quantity and unusable reasons |
| `ledger` | Posted ledger lines with transaction type, effective/recorded instants, actor, item, location, both transfer ends, lot, expiry, entered/base quantity and financial columns where permitted |
| `usage` | Withdrawals aggregated by item, variant, location and destination |
| `replenishment` | Threshold levels, usable stock, status and suggested transfer/purchase |
| `expiry` | Stock with an expiration date, days to expiry and warning interval |
| `lot_trace` | Every posted movement of one exact lot |
| `counts` | Count lines, findings, counter and the latest reconciliation result |
| `discrepancies` | Discrepancies, source and current status |
| `valuation` | Known and unknown cost quantities and value, only at locations with financial view |
| `supplier_prices` | Quoted prices (financial view at the agency root) and prices paid on posted receipts (financial view at the line's location) |
| `losses` | Dispositions and transit shortfalls with reasons |
| `user_activity` | Audit actions, restricted to inventory settings at the agency root |
| `property` | Assets, custody, condition and acquisition cost where permitted |
| `property_assignments` | Assignment status, outstanding/issued quantities and values where permitted |

Every report supports filters, column selection, grouping and sorting. Grouping adds a row count and sums numeric columns; non-numeric columns show a value only when every row in the group agrees. CSV and Excel downloads use the same definition as the screen.

## Permissions and financial data

`available_reports(user)` decides which kinds a user may open. Rows are then filtered again by the same location grants:

- stock, ledger, usage, expiry, lot trace, counts, discrepancies and losses need **view stock** at the row's location; as-of stock reconstructs holds from placements/events at that instant, so historical held and usable quantities agree with the stock groups;
- replenishment uses the threshold visibility rules (RPL-3);
- valuation needs **financial view** at each group's location;
- quoted supplier prices need **financial view at the agency root**; paid prices need **view stock** and **financial view** at the receipt line's location, so a location finance user sees paid prices without root financial access;
- property reports need **property** at the asset's home location;
- user activity needs **inventory settings at the agency root**; it is limited to Inventory-related audit targets/actions and excludes cost/quote events so it never reveals a cost author or evidence of a cost;

Financial columns are absent unless the user has the applicable financial view, and are blank on any row they may not see. Transfer ends are costed independently at their own locations, so source cost is never copied to a destination row without financial view there. Reports never widen the underlying page or command permissions (IAZ-5). The report page is readable under view-as, where it runs as the target user; report exports and saved-definition writes are refused in that frame. While an agency is offboarding, the report page and export remain readable so its Administrators can take records, using the routing audit and the in-memory XLSX writer.

## Bounds and failure behavior

- A report reads at most 20,000 source rows and returns at most 5,000 rows. Source overflows are refused with a safe “narrow the filters” error rather than a partial answer. A result over 5,000 rows carries an explicit truncation message and `X-Report-Truncated: true` on export.
- Cost-history replay also has a total budget of 50,000 ledger lines per report, shared across the report's stock identities; an overflow is refused rather than partially valued.
- The screen shows the first 200 rows; exports contain the bounded result (up to 5,000).
- Invalid report kinds, groupings, sorts, dates and filters are refused with a safe 400 response. Database or authorization failures fail closed with the same 503-style unavailable page as the other Inventory pages; unexpected export failures do not return a file.
- CSV text cells neutralize spreadsheet formulas. XLSX is written without formula evaluation; read-only frames use an in-memory writer because `openpyxl` creates temporary files.
- There is no scheduled delivery (RPT-6).

## Saved definitions and audit

A saved definition stores only the report kind and its presentation definition, never report rows. It is private until shared with roles the owner holds. A shared definition is readable by users whose current roles intersect its `shared_roles`; removing a role hides it again. Owners may update or deactivate their definitions; deactivation is the removal path (IRP-6), and there is no hard delete. An owner can deactivate a definition even after losing access to its report kind, so its sharing cannot be stranded. A user may have at most 50 active definitions; a name is unique among that user's active definitions and may be reused after deactivation. Updates and removals require the revision the user read, so a lost update is refused.

- `INVENTORY_SAVED_FILTER_SAVE` creates, updates or shares a definition with name, revision and role validation, under the agency lock. Its before/after audit snapshots retain the full presentation definition.
- `INVENTORY_SAVED_FILTER_REMOVE` deactivates one with the prior definition in its audit snapshot.
- `INVENTORY_REPORT_EXPORT` records the report kind, full definition, format, row count, truncation and outcome. The audit entry names the actor and time through the command receipt; no exported rows or file contents are logged. A SHA-256 digest of the canonical report content is retained so an identical operation replay proves it returns the same report data.
- Exports are idempotent by operation ID and request digest. A replay rechecks the user's current report and row permissions and returns 409 when the report data has changed or the operation ID was reused for a different request, rather than returning different data under the original receipt. Saved-definition commands use the same operation-ID replay and optimistic revision rules as other Inventory commands.

## Module boundary

The feature belongs to Inventory. Its routes are marked in `cya/inventory/registry.py`; `saved_filter` is a mutable inventory table in the registry and data-model contract. The report code imports only Inventory-owned models and helpers, and no Ambulance-checks data. It adds no cross-module dependency.