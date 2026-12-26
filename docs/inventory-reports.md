# Inventory reports and exports

SPEC 10.12 IRP-3, §14 RPT-2/RPT-3/RPT-8, CST-3/CST-4 and PROP-14; [issue #604](https://github.com/JustApu/CheckYourAmbulance/issues/604); property reports and search, [issue #619](https://github.com/JustApu/CheckYourAmbulance/issues/619).

Code:
- `cya/inventory/reports.py`: report definitions, permission-filtered reads, bounded query/aggregation, CSV/XLSX rendering and saved-definition commands;
- `cya/inventory/property_reports.py`: the rows of every property report, and the two-way property search;
- `cya/inventory/property_search_views.py` and `property_search.html`: the search page;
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
| `property` | Every asset: where it is, who has it, its custodian, responsible party, condition and acquisition cost where permitted |
| `property_assignments` | Every assignment ever made, returned ones included, with its dates, current status and values where permitted |
| `property_accountable` | What must still come back: the outstanding part of each open assignment, with custody, location and responsibility |
| `property_overdue` | The part of it expected back before today, with the days overdue |
| `property_permanent` | What is permanently issued, to whom and when |
| `property_recovery` | Each line of every recovery's checklist: recovered, still out, permanently issued instead, and exceptions |
| `property_incidents` | Reported loss, damage and malfunction, with the condition reported, and how each ended |
| `property_audits` | The current findings of every property audit and how each was reconciled |
| `property_entitlements` | Each active recipient's issuance template lines against what they have |

Every report supports filters, column selection, grouping and sorting. Grouping adds a row count and sums numeric columns; non-numeric columns show a value only when every row in the group agrees. CSV and Excel downloads use the same definition as the screen.

## Permissions and financial data

`available_reports(user)` decides which kinds a user may open. Rows are then filtered again by the same location grants:

- stock, ledger, usage, expiry, lot trace, counts, discrepancies and losses need **view stock** at the row's location; as-of stock reconstructs holds from placements/events at that instant, so historical held and usable quantities agree with the stock groups;
- replenishment uses the threshold visibility rules (RPL-3);
- valuation needs **financial view** at each group's location;
- quoted supplier prices need **financial view at the agency root**; paid prices need **view stock** and **financial view** at the receipt line's location, so a location finance user sees paid prices without root financial access;
- property reports need **property** at the asset's current home location, or at the location a quantity was taken from ([below](#property-reports-and-search));
- user activity needs **inventory settings at the agency root**; it is limited to Inventory-related audit targets/actions and excludes cost/quote events so it never reveals a cost author or evidence of a cost;

Financial columns are absent unless the user has the applicable financial view, and are blank on any row they may not see. Transfer ends are costed independently at their own locations, so source cost is never copied to a destination row without financial view there. Reports never widen the underlying page or command permissions (IAZ-5). The report page is readable under view-as, where it runs as the target user; report exports and saved-definition writes are refused in that frame. While an agency is offboarding, the report page and export remain readable so its Administrators can take records, using the routing audit and the in-memory XLSX writer.

## Property reports and search

PROP-14. The property reports and the search page share one reading of an assignment, so they agree:

- **Accountable and permanent are kept apart.** `accountability` is `ACCOUNTABLE`, `PERMANENTLY_ISSUED`, both (part of a quantity was issued for good), `RETURNED`, or `CLOSED` (its asset was retired or written off before it came back, so it is no longer outstanding, CST-5). What was issued for good is never overdue.
- **Overdue** is from the day after the expected return, in the agency's time zone. What is left of a partly returned quantity is still overdue.
- **Inactive and outside recipients** keep their rows, marked in `holder_state` and `holder_outside`. Only the entitlements report leaves inactive people out, because nothing more is due to them.
- **Rows** follow *property* at the asset's **current** home, as the property pages do, so re-homing an asset moves its whole history to the readers of its new home. An audit finding stays with the home it was found under, and also needs *property* at the audit's own scope.
- **Another asset** that holds one is named only to a reader with *property* at that asset's home. Otherwise it reads “Another asset”, and neither the search nor the holder filter matches its ID.
- **Values** need *financial view* at the same place. An unknown cost is left out of the value, and `outstanding_unknown` or `issued_unknown` beside it says how much of the property that is (CST-4).
- **Entitlements** count only property the reader may see, so something may read as missing that another location issued. Size preferences are not shown.

**Find property** (`/inventory/property/search/`) runs both ways from one box. An asset ID, serial number, barcode, item or variant finds who has it; a person, organization, vehicle, place or holding asset finds what they have, what was issued to them for good and what they had before. It needs *property* somewhere (otherwise refused, audited as `VIEW_INVENTORY_PROPERTY`), shows no cost, and says the same thing for a holder the reader may not see as for one who does not exist. Each list shows at most 200 rows and says when there are more; a search that would read more than the report bound is refused.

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

The feature belongs to Inventory. Its routes are marked in `cya/inventory/registry.py`; `saved_filter` is a mutable inventory table in the registry and data-model contract. The report code imports only Inventory-owned models and helpers. The property reports also show a vehicle's name, through the same `cya.vehicle_checks.facade.vehicle_labels` as the property pages; it finds nothing without Ambulance checks. No other cross-module dependency is added.