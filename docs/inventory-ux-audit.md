# Inventory UX audit and shared component plan

Version 1.0 · 2026-12-26 · issue #788

This is a reconnaissance and implementation handoff. It does not change product behavior or amend the approved `SPEC.md`. Route names below refer to Django names in `cya/inventory/urls.py` unless a path is shown. Proposed workspaces are navigation groupings, not new authorization scopes.

## Existing experience and source map

| Surface | Current source of truth | Audit finding |
|---|---|---|
| Routes and deep links | `cya/inventory/urls.py`, `cya/inventory/registry.py`, `cya/urls.py` | Inventory routes mount under `/inventory/`. Registry route marks are part of the module boundary and must stay synchronized with additions. Detail, receive, report, assignment and file routes are real destinations, not menu-only pages. |
| Entry points and menus | `cya/inventory/home_views.py` (`INVENTORY_LINKS`, `INVENTORY_GROUPS`), `cya/shell/navigation.py`, `cya/shell/templates/shell/base.html` | Inventory landing links are currently six groups. Each entry is filtered by a context permission flag, while the destination page and command independently authorize. Ambulance home and Administration supply shared entry-point patterns. |
| Inventory UI | `cya/inventory/templates/inventory/`, `cya/inventory/*views.py`, command modules | Templates are Inventory-owned and mostly route-specific. Existing list and detail pages cover stock, movement, control, replenishment, accountable property, catalog/configuration, reports, scan and labels. Preserve task-specific pages and audited command flows while consolidating navigation and repeated presentation. |
| Reports | `cya/inventory/reports.py`, `report_views.py`, `templates/inventory/reports.html`, `docs/inventory-reports.md` | Existing report builder has bounded results and independent per-row/location permissions. Financial columns and exports are permission-filtered. #619 owns current report/search development, so this audit leaves those files untouched. |
| Shared shell | `cya/shell/templates/shell/{home.html,administration.html,empty_state.html,save_state.html,dialogs.js,shell.css}` | Home uses concise summary tiles, “Needs you” and due/open lists that link to source records. Administration uses permission-available cards. Empty, saved and unavailable states have shared patterns. Reuse the shell's hierarchy, labels, responsive behavior and state language rather than duplicating a new design system. |
| Severity reorder precedent | `cya/deficiencies/severity.py`, `cya/deficiencies/tests/test_severity.py`, `cya/deficiencies/tests/test_administrator_closure.py` | Severity ranks are agency data and revisions, not hard-coded display order. The redesign can use this as a precedent for visible, understandable ordering controls where the product already allows ordering. Do not infer that Inventory needs drag sorting or allow visual order to supersede domain ordering. |
| Forms and tables | Inventory route templates; shared `shell.css` and `dialogs.js` | Retain labeled fields, inline field errors, clear required/optional indications, stable table headings, row-level links and keyboard-operable actions. Use a confirmation dialog only for a consequential action and preserve server-side validation and denial behavior. |

### Route-to-workspace proposal

The groups below organize current routes into the eight requested workspaces. Each row is discoverable only when its current capability permits it. The map does not grant access. A user can still follow a copied deep link to the route's existing authorization check, and sign-in/return handling should preserve that target.

| Workspace | Routes and capabilities to place here |
|---|---|
| **Overview** | `inventory-home` and `inventory-dashboard-save`. Show available summaries and task links only. A summary links to its underlying authorized list/detail page; saving personal dashboard preferences remains separate from operational writes. |
| **Stock** | `inventory-stock` (view stock), `inventory-scan` (scan), `inventory-labels` (print labels). Keep location, lot and expiry context. Scan and labels remain optional actions governed by their own capabilities. |
| **Transactions** | Receipts (`inventory-receipts`, `inventory-receipt-new`, `inventory-receipt`), withdrawals, transfers and receive, returns, dispositions, plus `inventory-transaction`. Preserve each operation's specific receive/withdraw/transfer/return/dispose authorization and transaction detail links. |
| **Stock control** | Counts (`inventory-counts`, `inventory-count-new`, `inventory-count-spot`, `inventory-count`), discrepancies, holds, recall trace. Keep count, discrepancy, hold and recall capabilities distinct. |
| **Replenishment** | `inventory-thresholds`, `inventory-threshold-new`, `inventory-threshold`, and `inventory-replenishment`, gated by threshold visibility and write permissions already enforced by the respective pages/commands. |
| **Property** | Property assets, assignments, recipients, recipient property and entitlements; property audits, schedules and details; recoveries; incidents and attached files; `inventory-my-property`, `inventory-my-sizes`. Preserve property, directory, audit, and self-service capabilities independently. |
| **Reports** | `inventory-reports`, report save/remove/export, `inventory-export`, `inventory-value`. Preserve report-kind filtering, export restrictions, and financial/location checks. `inventory-value` belongs with read/analysis even though the current dashboard labels it “Stock value.” |
| **Administration** | Catalog and item detail; suppliers and detail; receipt types; return policies; destinations; disposition reasons; property conditions; confirmation policies; eligibility groups; issuance templates; backdating; archive; imports/templates; inventory access; and storage locations. Show each card only for its existing gate. |

The path families represented above include all routes in `cya/inventory/urls.py`: home/dashboard, import/export, reports, access, stock/value, receipts, counts, withdrawals, returns, destinations/dispositions, holds, recall, thresholds/replenishment, transactions, disposition/property configuration, archive/backdating, transfers, discrepancies, catalog/suppliers/receipt types, recipients/property/recoveries, eligibility/issuance/entitlements/sizes/assignments, return/confirmation policies, property audits, incidents/files, scan, labels and locations. Keep the route registry and complete route tests authoritative for exact names and paths.

### Permission-aware navigation

`INVENTORY_LINKS` currently associates each entry with a context flag. Those flags are a presentation filter only. The route and command remain the security boundary. Preserve that split when moving links into the proposed workspaces. Do not infer permission from a workspace, role label, hidden link, prior page or saved navigation state.

Current landing-entry gate inventory (`None` means the entry is available to users who can open Inventory; it does not mean every linked operation is authorized):

| Current entry names | `home_views.py` flag |
|---|---|
| Stock | `can_view_stock` |
| Receiving | `can_receive` |
| Withdrawals | `can_withdraw` |
| Transfers | `can_transfer` |
| Returns | `can_return` |
| Dispositions | `can_dispose` |
| Scan a code | `can_scan` |
| Labels | `can_print_labels` |
| Counts | `can_count` |
| Discrepancies | `can_view_discrepancies` |
| Holds | `can_hold` |
| Recall trace | `can_recall` |
| Thresholds; Replenishment | `can_view_thresholds` |
| Stock value | `can_view_value` |
| Inventory export | `can_export` |
| Inventory reports | `can_view_reports` |
| Property; Property recovery; Entitlements | `can_use_property` |
| Property audits | `can_use_property_audits` |
| My property; Property incidents | `None` |
| Recipients | `can_use_directory` |
| Catalog; Suppliers; Receipt types; Return policies | `can_use_catalog` |
| Withdrawal destinations; Disposition reasons; Property confirmations; Eligibility groups; Issuance templates; Property conditions; Backdating window; Archive and legal holds | `can_manage_destinations` |
| Inventory import | `can_import` |
| Manage Inventory access | `can_manage_inventory_access` |
| Storage locations | `can_manage_storage_locations` |

`inventory-my-sizes` is a self-service route without a separate dashboard entry in this table. Keep it reachable from the relevant self-service property flow and preserve its route-level checks.

| Capability family | Navigation visibility cue | Authorization that remains authoritative |
|---|---|---|
| Stock and transactions | View stock, receive, withdraw, transfer, return, dispose, scan, print labels | Per-page and per-command operation grant, including location-level scope where applicable |
| Control and replenishment | Count, view discrepancies, hold, recall, view thresholds | Existing operation-specific grants and threshold rules |
| Reports and finance | View reports, export, view value | Report availability plus row/location checks; finance data only where financial view is granted |
| Property and people | Property, property audits, directory, or self-service entry | Property/audit/directory and target-user rules remain separate; do not widen visibility by placing links together |
| Configuration | Catalog, destination/settings, import, inventory access, storage locations | Existing `can_use_catalog`, `can_manage_destinations`, `can_import`, `can_manage_inventory_access`, and `can_manage_storage_locations` gates plus page/command checks |

For a direct URL, retain the requested path through authentication and return to it after sign-in only when existing return validation accepts it. A denied or unavailable target must remain denied/unavailable with the existing safe response. Never silently redirect a user to a more privileged page or treat menu omission as sufficient denial.

## Shared component and identity decisions

- Prefer the shell's existing heading, breadcrumb, summary-card, empty/unavailable, saved-state, form, table and dialog patterns. Consolidate repeated Inventory markup only after checking actual template differences and accessibility behavior. Keep specialized transaction forms specialized where their domain fields or audited outcomes differ.
- Use consistent item labels in pickers and tables: catalog item name first, then the selected variant's human-readable label when present. Add the item `internal_id` and variant `internal_id` as secondary disambiguators where the picker is operationally authorized to expose them. Avoid using UUID primary keys as user-facing identifiers.
- **IAZ-2 / OQ-105 is resolved, not a remaining SPEC conflict.** The owner-approved amendment 18.3.0 (2026-12-16) permits Inventory stock-flow pickers to show catalog internal IDs without catalog access. Follow that exact allowance. Catalog browsing/editing still requires catalog authorization. If a UI cannot distinguish item and variant IDs clearly, label their scope explicitly instead of showing an ambiguous number.
- Do not add a generated SKU requirement. `CatalogItem.internal_id` is the existing catalog identifier, while `asset_tag` and serial number are human/physical asset identifiers where applicable. A label or QR may encode a supported internal identifier, but it should display a useful human label alongside it. UUIDs remain implementation identifiers.
- Catalog category is current flat category data. Display existing values and a clear **Uncategorized** fallback. Do not create parent/child categories, derive a hierarchy, or make category a new authorization boundary.
- Responsive disclosure should retain visible labels and keyboard operation. Use native/details disclosure or the established shell pattern for secondary filters. For narrow screens, keep transaction identity, item/variant, quantity/status and primary action visible; move secondary metadata into an explicitly labeled disclosure. Dialogs need a clear title, focus handling, keyboard close behavior and a non-dialog fallback for critical information. Never rely on color alone for status.

## Synthetic acceptance journeys for implementation children

Use synthetic agency, locations, catalog names and people only. These journeys are interaction and authorization checks, not a request to change behavior.

1. **Overview to stock:** a user with stock view at one location sees its summary and follows the link to the matching stock list; a user without that grant sees neither its summary nor list data. Directly opening the list still enforces the same grant.
2. **Receive to trace:** an authorized receiver opens a receipt deep link, sees an item and variant label that disambiguates the internal IDs, posts using the existing command, and follows the resulting transaction link. Replaying or denying the operation follows the existing audited outcome behavior.
3. **Count and resolve:** a counter creates a count, reviews a discrepancy and reaches the source record. A user lacking discrepancy resolution can still not resolve by entering the detail URL or invoking the command directly.
4. **Replenishment to transfer:** a threshold viewer opens a suggestion and follows the proposed transfer workflow. Transfer authority is independently checked; threshold visibility alone does not authorize the movement.
5. **Property and directory split:** a property user sees the permitted assignment/entitlement information. Directory contact details and group membership management remain gated by their existing directory requirements. Recheck the merged #784 behavior, especially group membership denial paths.
6. **Report and finance split:** a user sees only available report kinds and authorized rows. A user without finance access receives no financial columns or values, including by export. Keep #619's report/search implementation isolated until its PR is reviewed and merged.
7. **Configuration entry points:** catalog/supplier configuration appears only for catalog users. Inventory-only configuration such as destinations, backdating, archive and access keeps its separate setting gates. A hidden menu never replaces endpoint denial.
8. **Small viewport and recovery:** keyboard-only user opens filters/disclosures, submits a form with a server-side validation error, and recovers without losing the intended context. A failed save/export displays the shared safe failure state and does not imply success.

## SPEC and implementation boundaries

| SPEC section | Workspace/design consequence |
|---|---|
| §10.3 scope and invariants | Inventory stays a separate module. A visually unified workspace must not imply that vehicle kits or Purchasing are Inventory records. |
| §10.4 storage locations | Keep location hierarchy and location management available in Administration; location context and grants remain visible in operational pages. |
| §10.5 authorization | The mapping is only link organization. Preserve separate operation, location, finance, catalog, directory and settings gates, including deny precedence and direct-route checks. The item/variant picker exception is the settled 18.3.0 decision below. |
| §10.6 catalog, units, suppliers and barcodes | Catalog and supplier records are shared records under INVM-2, with current Inventory screens guarded by catalog access. No mandatory branded SKU. |
| §10.7 ledger, lots, expiration and cost | Transaction/history links retain lot, expiry and ledger identity. Do not show cost or cost authors outside existing financial-view scope. |
| §10.8 stock operations | Receipts, withdrawals, returns, transfers and dispositions stay separate operation flows with their existing grant and audited command behavior. |
| §10.9 corrections and backdating | Correction/backdating configuration stays distinct from routine movement links; existing reason, window and permission behavior remains unchanged. |
| §10.10 counts and discrepancies | Counts, findings and discrepancy resolution belong under Stock control, with distinct capabilities and deep links to source records. |
| §10.11 thresholds and expiration warnings | Thresholds and replenishment form one workspace while visibility and action permissions remain independent. |
| §10.12 notifications, dashboard, reports, imports and archive | Overview summaries link to source work. Reports, exports, imports and archive retain their bounded data and separate permission behavior. |
| §10.13 accountable property | Property, recovery, assignment, entitlement, audit and self-service entry points can be grouped while preserving each property/directory/audit boundary. |
| §25.4 amendments | No amendment is proposed. Any later change to a normative rule must follow the owner approval and recording process. |

No unresolved UI/SPEC conflict was found that this audit can resolve. Preserve each section's existing workflow, permission and data guarantees. If implementation uncovers a conflict, stop the affected behavior and record the exact clause and proposal for owner decision. This note makes no product or SPEC change.

The merged PR #784 (`84d70486`) added issuance templates/groups, entitlements, sizes, replenishment demand and related routes. Its group membership behavior requires both inventory settings and directory authority. Keep that distinction in the workspace links and all direct-route/command checks. Do not reinterpret property entitlement reporting as directory administration.

At the audit snapshot, Claude owns issue #619 and its report/search files (`cya/inventory/reports.py` and new search work), and PR #786 is a separate dependency update. This PR is documentation-only and should contain only this new note. Do not edit #619 or #786 files. The design note can inform later children, but each child must be claimed and scoped independently. Prefer one implementation child per cohesive workspace or shared component, with explicit file ownership before parallel edits. Shared shell, `home_views.py`, route registry, and navigation changes need a single owner or a sequenced integration PR. Any new route must update the Inventory registry/route tests and its owning module manifest where required. Do not create overlapping children or silently change SPEC in this audit.

## Validation and handoff

For this Markdown-only change, verify the note against the live route file, `INVENTORY_LINKS`, templates, registry, manifest, approved SPEC and report guide; run repository Markdown link/consistency checks, scenario validation, normative-document registry validation and secret scanning when available. Run `git diff --check`. No product test or host check is made applicable by a documentation-only plan. A future behavior-changing child must add synthetic offline authorization and failure-path tests, run its targeted tests, and follow CI routing and host requirements for its actual changed paths.

Evidence should be recorded on the PR at the full head SHA: owner Fresh Eyes on the complete note and acceptance criteria; documentation audit for SPEC and code-path claims; local check results; no unresolved claims; then request Claude's independent cross-family review. Do not mark review handoff complete until that review is returned and any findings are resolved.

