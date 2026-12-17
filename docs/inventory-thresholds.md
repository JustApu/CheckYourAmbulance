# Stock thresholds and replenishment

SPEC 10.11 RPL-1 to RPL-3, 10.7 LOT-4, 10.5 IAZ-1/IAZ-5, AUD-4; [issue #600](https://github.com/JustApu/CheckYourAmbulance/issues/600). Code: `cya/inventory/thresholds.py`, `cya/inventory/threshold_views.py` and the threshold migrations.

## What a threshold is

A threshold has an optional **minimum**, **target** and **maximum**, in whole base units. At least one is set, and minimum ≤ target ≤ maximum wherever two are set (`NO_LEVEL_SET`, `INVALID_LEVELS`). It applies to one of three scopes:

| Scope | Location | Counts |
|---|---|---|
| `DIRECT` | Required | Stock at that location only |
| `SUBTREE` | Required | Stock at that location and every location beneath it |
| `AGENCY` | None | Stock at every location |

It is for a stock item (`ITEM_NOT_STOCKED` otherwise), either the **whole item** or **one variant** of it (`VARIANT_NOT_OF_ITEM`). A location must be active and ordinary (`LOCATION_NOT_ELIGIBLE`): quarantine and in-transit stock is never usable, so a threshold there would never be met. There is one threshold per scope, location, item and variant. The database enforces this with a stored, never-NULL `threshold_key` and a unique index, so agency and whole-item thresholds are unique too.

A whole-item threshold and a variant threshold may both exist at the same place. Each has its own status.

## Setting and clearing

| Command | Takes | Writes |
|---|---|---|
| `STOCK_THRESHOLD_SET` | scope, location (not for `AGENCY`), item, variant, levels, optional reason, revision | The threshold on first use, then a `SET` event |
| `STOCK_THRESHOLD_CLEAR` | threshold, revision, optional reason | A `CLEARED` event |

- **Permission:** both need **manage stock** at the threshold's location, or at the agency root for an agency threshold (IAZ-1, §10.5).
- **Revision:** the latest event's sequence, 0 before the first `SET`. A stale revision is refused (`STALE_REVISION`), and so is a second first `SET` for the same key.
- **Audit:** both are audited commands with operation-id replay and the audit target `STOCK_THRESHOLD`.
- **History (AUD-4):** `stock_threshold` is the immutable identity, and `stock_threshold_event` its append-only history. The levels in force are the latest `SET`'s. `CLEARED` ends them, and a later `SET` revives the threshold with the next sequence.
- **No other effect:** nothing touches the ledger, and **a receipt is never checked against a threshold** (RPL-3).

## Status

A threshold counts only **usable** stock (LOT-4). Expired stock, held stock (the unheld part of a partly held group still counts), quarantined stock and stock in transit are left out.

- **Each unit counts once.** Each stock group is at one location, so even an aggregate counts each unit once (RPL-2).
- **A variant threshold** counts that variant only.
- **A whole-item threshold** counts all the item's variants when it has any; stock recorded on the item itself is then not counted. For an item without variants, it counts the item's own stock.

The status is the first level crossed, skipping unset levels:

| Status | When |
|---|---|
| Below minimum | usable < minimum |
| Below target | usable < target |
| Above maximum | usable > maximum |
| Within levels | otherwise |

Everything is read in one pass, capped at 2,000 thresholds and 20,000 stock groups. If the read fails or exceeds the cap, the page answers 503 and shows no partial list.

## Replenishment suggestions (RPL-3)

Suggestions are computed when the page is read. Nothing is stored, created or sent.

- **What triggers them:** a threshold below its minimum.
- **What it needs:** its target (or its minimum when it has no target), less its usable stock, less what earlier rows already bring into its scope for the same item and variant.
- **One pass, in a fixed order:** variant thresholds before whole-item ones; then direct, subtree, agency; then by location path, then by item internal id. Rows from one threshold count toward every later threshold whose scope they reach. So when a variant row already covers a whole-item shortfall, or a direct row a subtree shortfall, no extra rows are suggested.
- **Transfers come first.** A source is a direct threshold for the same item and variant, at an active ordinary location **outside** the short threshold's scope, with a target or maximum. Sources are taken largest surplus first, then by location path.
- **A source never goes too low.** It keeps at least the target (else the maximum, else the minimum) of every direct threshold it has for that variant and for the whole item, and never gives more than its unheld usable stock. Each unit offered is taken from all of these at once, so **no stock is offered twice**.
- **Exact variants (CAT-3).** A whole-item transfer is split into exact variants, taken by variant internal id. The new-transfer form then suggests that variant's stock groups first-expiry/first-received.
- **Purchases:** what transfers cannot cover becomes a purchase row. An agency threshold is only ever bought.
- **Visibility (IAZ-5).**
  - A short threshold is served only if the user may view stock at its location (at the root for an agency threshold).
  - A source is used only if the user may draft that transfer: manage and view stock at the source, and manage stock at the destination.
  - Both checks happen **before** the pass. A hidden source never uses surplus a shown row could have used; its share falls into the purchase.
- **Acting on a row:** a transfer row links to the new-transfer form, prefilled with source, destination, item or variant and quantity. Nothing is saved until the user saves the draft. Notifications are #602's (IRP-1, EXW-3).

## Pages

| Page | Route | Shows |
|---|---|---|
| `/inventory/thresholds/` | `inventory-thresholds` | Visible thresholds with levels, usable stock and status; filters by location, item and status |
| `/inventory/thresholds/new/` | `inventory-threshold-new` | The set form, for a user with manage stock somewhere |
| `/inventory/thresholds/<id>/` | `inventory-threshold` | Current levels, status and full history; change or clear with manage stock |
| `/inventory/replenishment/` | `inventory-replenishment` | The suggestions |

The stock page shows, for each group, the status of the direct thresholds at its location for its variant and for its whole item.

All four pages are readable under view-as and while offboarding. Under view-as, their POSTs are refused.

## Database rules

- **`stock_threshold`:**
  - tenant foreign keys and a UUID check;
  - inserted only by its running `STOCK_THRESHOLD_SET`, whose response names it, before that command's first event;
  - for a stock item, a variant of that item, and an active ordinary location;
  - never updated or deleted.
- **`stock_threshold_event`:**
  - one event per running command (no audit row yet), whose type matches the event and whose response names the threshold;
  - consecutive sequences, the first the creating command's `SET`;
  - `CLEARED` only after a `SET`, and a `SET` only while the location is still active and ordinary;
  - level CHECKs: non-negative, ordered, at least one on `SET` and none on `CLEARED`;
  - never updated or deleted.
- **Reverse:** the rules migration refuses to reverse while threshold rows, threshold audit events or threshold command receipts exist.
