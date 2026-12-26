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
| Severity reorder precedent | `cya/deficiencies/templates/deficiencies/configuration.html`, `configuration.js`, `cya/vehicle_checks/urls.py` (`api-deficiency-severity-reorder`); `cya/deficiencies/severity.py` holds defaults/rank reads | The actual control has Move up/Move down buttons, pointer drag by handle, the `severity-reorder` editor, save/cancel and unconfirmed-save handling, plus screen-reader accommodations. `severity.py` is not the UI. The route/control belongs to the Ambulance Checks experience. Inventory is standalone under INVM, so a later reuse must extract genuinely shared interaction into `cya/shell`, not import Ambulance Checks code into Inventory. |
| Forms and tables | Inventory route templates; shared `shell.css` and `dialogs.js` | Retain labeled fields, inline field errors, clear required/optional indications, stable table headings, row-level links and keyboard-operable actions. Use a confirmation dialog only for a consequential action and preserve server-side validation and denial behavior. |

### Route-to-workspace proposal

The groups below organize current routes into the eight requested workspaces. Each row is discoverable only when its current capability permits it. The map does not grant access. A user can still follow a copied deep link to the route's existing authorization check, and sign-in/return handling should preserve that target.

| Workspace | Routes and capabilities to place here |
|---|---|
| **Overview** | `inventory-home`, `inventory-dashboard-save`. Show available summaries and task links only. A summary links to its underlying authorized list/detail page; saving personal dashboard preferences remains separate from operational writes. |
| **Stock** | `inventory-stock`, `inventory-scan`, `inventory-labels`. Keep location, lot and expiry context. Scan and labels remain optional actions governed by their own capabilities. |
| **Transactions** | `inventory-receipts`, `inventory-receipt-new`, `inventory-receipt`, `inventory-withdrawals`, `inventory-withdrawal-new`, `inventory-withdrawal`, `inventory-transfers`, `inventory-transfer-new`, `inventory-transfer`, `inventory-transfer-receive`, `inventory-returns`, `inventory-return-new`, `inventory-return`, `inventory-dispositions`, `inventory-disposition-new`, `inventory-disposition`, `inventory-transaction`. Preserve each operation's specific receive/withdraw/transfer/return/dispose authorization and transaction detail links. |
| **Stock control** | `inventory-counts`, `inventory-count-new`, `inventory-count-spot`, `inventory-count`, `inventory-discrepancies`, `inventory-discrepancy`, `inventory-holds`, `inventory-hold-new`, `inventory-hold`, `inventory-recall`. Keep count, discrepancy, hold and recall capabilities distinct. |
| **Replenishment** | `inventory-thresholds`, `inventory-threshold-new`, `inventory-threshold`, `inventory-replenishment`, gated by threshold visibility and write permissions already enforced by the respective pages/commands. |
| **Property** | `inventory-property`, `inventory-property-asset`, `inventory-recipients`, `inventory-recipient`, `inventory-recipient-property`, `inventory-recoveries`, `inventory-recovery`, `inventory-entitlements`, `inventory-recipient-entitlements`, `inventory-my-sizes`, `inventory-assignment`, `inventory-my-property`, `inventory-property-audits`, `inventory-property-audit-new`, `inventory-property-audit-schedules`, `inventory-property-audit`, `inventory-incidents`, `inventory-incident-new`, `inventory-incident`, `inventory-incident-files`, `inventory-incident-file`, `inventory-incident-file-remove`, `inventory-incident-file-purge`. Preserve property, directory, audit, and self-service capabilities independently. |
| **Reports** | `inventory-reports`, `inventory-report-export`, `inventory-reports-save`, `inventory-reports-remove`, `inventory-export`, `inventory-value`. Preserve report-kind filtering, export restrictions, and financial/location checks. `inventory-value` belongs with read/analysis even though the current dashboard labels it “Stock value.” |
| **Administration** | `inventory-import`, `inventory-import-template`, `inventory-access`, `inventory-destinations`, `inventory-disposition-reasons`, `inventory-property-conditions`, `inventory-archive`, `inventory-backdating`, `inventory-catalog`, `inventory-catalog-item`, `inventory-suppliers`, `inventory-supplier`, `inventory-receipt-types`, `inventory-eligibility-groups`, `inventory-eligibility-group`, `inventory-issuance-templates`, `inventory-issuance-template`, `inventory-return-policies`, `inventory-confirmation-policies`, `location-manage`. Show each card only for its existing gate. |

The route names in the workspace rows enumerate the full current `cya/inventory/urls.py` surface. For future change, derive from the URL table and verify against `cya/inventory/registry.py` and route tests. Claude's issue #619 work may add `inventory-property-search` (Property, `can_use_property`) and additional property report kinds (Reports); include those when that branch lands.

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
- Use consistent item labels in pickers and tables: catalog item name first, then named variant attributes and meaningful unit when needed to distinguish choices. Under the owner-approved #790 amendment direction, routine visible labels omit `CatalogItem.internal_id`, `CatalogVariant.internal_id` and SKU values. Preserve stable identifiers for exact server-side selection and authorized matching/lookup. Avoid using UUID primary keys as user-facing identifiers.
- **IAZ-2 / OQ-105 conflicts with the approved redesign direction and needs a narrow §25.4 amendment before implementation.** SPEC §10.5 IAZ-2 and amendment 18.3.0 currently require stock-page pickers to show catalog item names and internal IDs, including variant internal IDs, without granting catalog access. Owner direction in #787 and the owner decision recorded in #790 comment 8082210510 approve ordinary picker labels that identify items and variants by human-readable names and attributes instead of displaying internal IDs/SKUs. OQ-105 is decided under the current text, but the owner-approved direction would change that presentation requirement, so the exact amendment is still required before changing behavior.
- **Recommended amendment wording for #790, implementing the owner-approved direction:** “Ordinary stock item and variant pickers identify each choice with the catalog item’s human-readable name and, where needed, named variant attributes and meaningful unit. They do not display `CatalogItem.internal_id`, `CatalogVariant.internal_id` or SKU values as routine visible labels. Stable identifiers continue to bind the exact item or variant selected and remain available for authorized import/export round-trip matching and existing authorized lookup. This presentation rule does not change catalog-access boundaries, stock authorization, audit history, identity data, or barcode scanning.” Record the exact amended IAZ-2/OQ-105 text through §25.4 and obtain the required owner approval before implementation. Until then, this audit changes no picker behavior.
- **The code and the term “system-generated” differ.** Current code has no system-generated SKU field or generation path. `cya/inventory/models.py` stores required `internal_id` values for `CatalogItem` and `CatalogVariant`; `cya/inventory/catalog.py` validates and writes values supplied at catalog create/update/import. Those are stable identifiers chosen by the agency's catalog manager, not generated by the server. The approved direction therefore needs to name these exact fields so implementers do not confuse them with UUID primary keys or invent a SKU. `asset_tag`, serial number, barcode and supplier/manufacturer codes remain distinct identities with their current meanings. Preserve a useful human label alongside any barcode/QR representation.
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
| §10.5 authorization | The mapping is only link organization. Preserve separate operation, location, finance, catalog, directory and settings gates, including deny precedence and direct-route checks. Current 18.3.0 picker-ID wording conflicts with the owner-approved redesign direction; no picker label behavior changes until the exact §25.4 amendment is approved. |
| §10.6 catalog, units, suppliers and barcodes | Catalog and supplier records are shared records under INVM-2, with current Inventory screens guarded by catalog access. No mandatory branded SKU. |
| §10.7 ledger, lots, expiration and cost | Transaction/history links retain lot, expiry and ledger identity. Do not show cost or cost authors outside existing financial-view scope. |
| §10.8 stock operations | Receipts, withdrawals, returns, transfers and dispositions stay separate operation flows with their existing grant and audited command behavior. |
| §10.9 corrections and backdating | Correction/backdating configuration stays distinct from routine movement links; existing reason, window and permission behavior remains unchanged. |
| §10.10 counts and discrepancies | Counts, findings and discrepancy resolution belong under Stock control, with distinct capabilities and deep links to source records. |
| §10.11 thresholds and expiration warnings | Thresholds and replenishment form one workspace while visibility and action permissions remain independent. |
| §10.12 notifications, dashboard, reports, imports and archive | Overview summaries link to source work. Reports, exports, imports and archive retain their bounded data and separate permission behavior. |
| §10.13 accountable property | Property, recovery, assignment, entitlement, audit and self-service entry points can be grouped while preserving each property/directory/audit boundary. |
| §25.4 amendments | No amendment is proposed. Any later change to a normative rule must follow the owner approval and recording process. |

The IAZ-2/OQ-105 versus #787/#790 identifier wording is the exact conflict to carry into issue #790. The owner approved the amendment direction in comment 8082210510; the precise text above remains a proposal until the required §25.4 amendment is approved. Preserve all current product behavior until then, and preserve the remaining section workflows, permissions and data guarantees. This note makes no product or SPEC change.

The merged PR #784 (`84d70486`) added issuance templates/groups, entitlements, sizes, replenishment demand and related routes. Its group membership behavior requires both inventory settings and directory authority. Keep that distinction in the workspace links and all direct-route/command checks. Do not reinterpret property entitlement reporting as directory administration.

At the audit snapshot, Claude owns issue #619 and its report/search files (`cya/inventory/reports.py` and new search work), and PR #786 is a separate dependency update. This PR is documentation-only and should contain only this new note. Do not edit #619 or #786 files. The design note can inform later children, but each child must be claimed and scoped independently. Prefer one implementation child per cohesive workspace or shared component, with explicit file ownership before parallel edits. Shared shell, `home_views.py`, route registry, and navigation changes need a single owner or a sequenced integration PR. Any new route must update the Inventory registry/route tests and its owning module manifest where required. Do not create overlapping children or silently change SPEC in this audit.

## Validation and handoff

For this Markdown-only change, verify the note against the live route file, `INVENTORY_LINKS`, templates, registry, manifest, approved SPEC and report guide; run repository Markdown link/consistency checks, scenario validation, normative-document registry validation and secret scanning when available. Run `git diff --check`. No product test or host check is made applicable by a documentation-only plan. A future behavior-changing child must add synthetic offline authorization and failure-path tests, run its targeted tests, and follow CI routing and host requirements for its actual changed paths.

Evidence should be recorded on the PR at the full head SHA: owner Fresh Eyes on the complete note and acceptance criteria; documentation audit for SPEC and code-path claims; local check results; no unresolved claims; then request Claude's independent cross-family review. Do not mark review handoff complete until that review is returned and any findings are resolved.

## Final audit (issue #797, 2026-12-26)

The route sweep of `cya/view_as/test_routes.py` opened every readable Inventory route with synthetic records. Its 78 pages were rendered in Edge at 375, 768, 1024 and 1440 CSS pixels, in the light and dark themes, and measured for page overflow, control height, field labels, text contrast (4.5:1), visible record identifiers and a single `<h1>`.

| Found | Now |
|---|---|
| Tables on 36 pages could widen a phone screen | Every table scrolls in a named, focusable region |
| Browser-default fields on most forms, and 33 unstyled buttons 21 px high | The shared form and button styles, at least 48 px high |
| Labels beside fields of varying width | Each label above its field |
| Numbers aligned left | Quantities and costs aligned right |
| Raw transaction identifiers on documents and discrepancies | A link to the transaction, only where the viewer may open it |
| Stock and dashboard disclosures under 48 px | 48 px |

No overflow, small control, missing label or low contrast remains in those 78 pages. Pressing Tab through each page at 375 and 1440 pixels reached every control, and each showed its focus outline.

The same measurement passed on 44 refusal pages and 12 pages with a refused or failed form, all captured from existing tests, except that the location page's plain 404 and 503 answers have no heading.

Record identifiers stay in three places: the transaction page, because linking a correction to a discrepancy asks for it; the backdating window's history; and the recorded values in the catalog's history. The browser smoke test keeps a synthetic Overview and Stock page under check in CI.

Not covered: form errors on every page, very long lists, and a screen reader session.
