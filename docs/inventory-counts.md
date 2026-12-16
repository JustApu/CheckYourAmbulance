# Inventory counts

SPEC 10.10 CNT-1 to CNT-3, with STO-2, IAZ-1, IAZ-5 and AUD-1; [issue #598](https://github.com/JustApu/CheckYourAmbulance/issues/598).

Code:
- `cya/inventory/counts.py`: rules and commands;
- `cya/inventory/count_views.py`: pages;
- `cya/testing/counts.py`: a synthetic open session for route and isolation fixtures;
- migrations `0033_counts` and `0034_count_rules`. Both are numbered after withdrawals (#590: `0030`, `0031`) and supplier binding (#675: `0032`). Until those merge, `0033_counts` depends on `0029_receipt_cost_author_rules`; renumber or re-point the dependency when they land, and rebuild the audit target CHECK in `0034` from the newest one.

What #598 does **not** do: expected quantities, differences and their review (CNT-4) are [issue #599](https://github.com/JustApu/CheckYourAmbulance/issues/599). No count page, snapshot or audit event shows or stores an expected or on-hand quantity, and finishing a count opens no discrepancy.

## Kinds

| Kind | What it is | Lifecycle |
|---|---|---|
| `SESSION` | A formal count of a scope, possibly by several people over time (CNT-1) | `OPEN`, then `FINISHED` or `CANCELLED` |
| `SPOT` | One observation of one stock group, recorded and finished at once (CNT-2) | created `FINISHED` |

**A count never changes stock.** None of the five commands takes a balance or stock lock or writes the ledger, and stock keeps moving while a session is open (CNT-3). Adjustments from counts are made later, through the review that #599 adds.

## Scope

A count has a required **scope location**, which covers that location and every location beneath it (STO-1). A session may narrow the scope to one catalog **category** (the item's category text, compared byte for byte) or to one **item** or one **variant**, never both. The scope, title and note are fixed when the session opens.

**The scope stays as opened.** Recording checks each line, worklist or `UNEXPECTED` alike, against the scope using the current location tree and the item's current category. So that the current data always equals the data at opening, the changes that would alter an open session's membership are refused while it is open:
- **Items and variants.** Catalog items have no reliable creation instant, so new items are refused instead: creating a countable item (an `INVENTORY` item that is not `INDIVIDUAL`) is refused with `ITEM_IN_OPEN_COUNT` while an open session counts all items or the new item's category. An item-scoped session never covers a new item, and items that are not countable are created as usual. No variant is created for an item an open session covers (one that counts all items, that item, or its category), whether it is the item's first variant or a further one (`ITEM_IN_OPEN_COUNT`): a variant is a new countable identity. Spot counts are not sessions and are not affected.
- **Creating a location** (`create_location`) beneath a location within an open session's scope (the parent or one of its ancestors is the scope location) is refused with `LOCATION_HAS_OPEN_COUNT`. With the move, retire and restore rules below, no location joins or leaves the scope while a session is open.
- **Moving a location** (`move_location`) is refused with `LOCATION_HAS_OPEN_COUNT` when an open session's scope location is an ancestor of the moved location before the move and not after it, or after and not before (the symmetric difference of the two ancestor chains). This is the narrowest rule: a session scoped at the moved location or beneath it keeps the same subtree, and one scoped at a common ancestor keeps the location. So a move within a session's subtree is allowed unless it enters or leaves a nested open session's scope.
- **Changing an item's category** (`CATALOG_ITEM_UPDATE`) is refused with `ITEM_IN_OPEN_COUNT` when an open session is scoped to the item's old or new category (compared byte for byte).
- **Changing an item's kind or tracking mode** (`CATALOG_ITEM_UPDATE`), which decide whether it is countable, is refused with `ITEM_IN_OPEN_COUNT` while an open session covers the item: one that counts all items, that item, or its old or new category. (An item with posted transactions cannot change these at all.) An item's active state does not decide whether it is counted, so it may change. Adding a first variant is already refused for an item with posted transactions, so no worklist group loses its identity; a zero-stock item that gains one is then counted by variant.

Both commands take the agency lock, as opening and recording do, so these checks serialize with them. The database enforces the same rules (`cya_storage_location_count_bi`, `cya_storage_location_count_bu`, `cya_catalog_item_count_bi`, `cya_catalog_variant_count_bi`, `cya_catalog_item_count_bu`). Once the session is finished or cancelled, the change is allowed again.

Countable stock is stock of an `INVENTORY` item that is not individually tracked property (property is audited, PROP-11), at an active location that is not the in-transit place.

## The worklist (blind)

Opening a session captures its **worklist** (`inventory_count_group`): each stock group in scope that held stock at that moment, by location, item, variant, lot and expiry. At most 2,000 groups; a larger scope is refused (`COUNT_SCOPE_TOO_LARGE`).

**The worklist is only a membership snapshot, not a reconciliation baseline.**
- It stores no quantity: the count sheet is blind (CNT-1), and no page shows a balance.
- It never changes after opening. Its rows are inserted only by `INVENTORY_COUNT_OPEN`, and the database refuses any update or delete. A movement posted while the session is open does not change it.
- The `OPENED` event's snapshot holds the whole worklist, so the list is auditable.
- Stock found that is not on the worklist is recorded as `UNEXPECTED` lines by `INVENTORY_COUNT_RECORD`. It is never added to the worklist.
- #599 computes each line's expected quantity **from the ledger at that line's `counted_at`** (CNT-4), not from the worklist.

## Lines

A **line** (`inventory_count_line`) records what one person found for one stock group, at one instant:
- `COUNTED`: a quantity found for a worklist group (or, in a spot count, for an existing stock group);
- `NOT_FOUND`: a worklist group marked missing, which is quantity 0;
- `UNEXPECTED`: stock not on the worklist (or, in a spot count, a group with no stock record).

Each line keeps its counter and `counted_at` (the server instant of the command that recorded it). Several people may record lines in the same session; each save is one command.

**Lines are never edited.** A correction records a new line that replaces an earlier one (`replaces_line_id`); a line is replaced at most once, so the current lines are the ones nothing replaces. A correction keeps the stock group of the line it replaces: the same location, item, variant, lot and expiry, so the same worklist group and stock group (`CORRECTION_IDENTITY_MISMATCH`). Its quantity may change, and on a worklist group its finding may change between `COUNTED` and `NOT_FOUND`; an `UNEXPECTED` line stays `UNEXPECTED`. A miscounted lot or item is fixed by correcting the wrong line to 0 and recording the right stock as a line of its own. Each stock group has at most one current line in a session (`DUPLICATE_COUNT_LINE`): count it again by correcting its line.

## Commands

| Command | What it does | Permission |
|---|---|---|
| `INVENTORY_COUNT_OPEN` | Opens a session with its scope and worklist | *manage stock* and *view stock* at the scope location |
| `INVENTORY_COUNT_RECORD` | Records up to 100 lines (counts, not found, unexpected, corrections) | *manage stock* and *view stock* at each line's location (unexpected stock included), and at the location of each line it replaces |
| `INVENTORY_COUNT_FINISH` | Finishes an open session that has a line (`COUNT_HAS_NO_LINES`) | *manage stock* and *view stock* at the scope location |
| `INVENTORY_COUNT_CANCEL` | Cancels an open session, with a required reason | *manage stock* and *view stock* at the scope location |
| `INVENTORY_SPOT_COUNT` | Records one spot count, finished at once | *manage stock* and *view stock* at the location counted |

Every count command needs *view stock* as well as *manage stock* at the location it acts on, as withdrawals do: the count sheet lists the location's stock groups, and seeing them is what *view stock* grants (CNT-1, IAZ-1). A user with *manage stock* alone at a location is offered no count there and is refused if they try, rather than opening a count they could not then see.

Finish and cancel take the count's revision (`STALE_REVISION`). Recording takes none, so people counting together do not refuse each other; a correction of a line someone else already replaced is refused (`LINE_ALREADY_REPLACED`). Each command is audited against the `INVENTORY_COUNT` target and writes one `inventory_count_event`.

## Who sees a count

A count is visible to users with *view stock* at its scope location (IAZ-1); to anyone else it does not exist (IAZ-5). On the sheet and in the history, worklist groups and lines are shown only at locations where the user may view stock. Nothing derived from the others is shown either: the opening's worklist size counts only visible groups, an event that recorded only hidden lines is left out, and lines and events are numbered among those shown, so no gap reveals hidden stock.

## Pages

- **Counts** (`/inventory/counts/`): open, finished or cancelled counts the user may see, newest first.
- **Open a count session** (`/inventory/counts/new/`): the scope picker (location; everything, one category, or one item or variant), title and note.
- **Record a spot count** (`/inventory/counts/spot/`): location, item, lot, expiry and quantity found.
- **A count** (`/inventory/counts/<id>/`): the facts, and for an open session the **count sheet**: the worklist groups without quantities, each with its recorded count if any, a quantity field and a not-found box; rows for stock not on the sheet; corrections of unexpected lines; finish and cancel. Then the recorded lines and the history.

The Inventory page links to Counts for users with *view stock* somewhere. The buttons to open a session or record a spot count, and the locations offered, need *manage stock* and *view stock* at the same location (or both at the agency root).

## Locations (STO-2)

A location is not retired while open count work covers it: an open session scoped to it, or whose worklist lists stock there (`LOCATION_HAS_OPEN_COUNT`). More generally, a location within an open session's scope (the location or one of its ancestors is the scope location) is neither retired nor restored, even when it is empty, so the countable part of the scope stays as opened. Nor is a location moved into or out of an open session's scope (see [Scope](#scope)). The database enforces both (`cya_storage_location_count_bu`).

## Database rules (`0034_count_rules`)

- Every reference stays in the count's agency (tenant foreign keys).
- `inventory_count` is inserted only by `INVENTORY_COUNT_OPEN` (a session, `OPEN`, revision 1) or `INVENTORY_SPOT_COUNT` (a spot count, finished by its opener at opening), whose receipt names it and has no event yet. Its scope must be countable. It changes only from `OPEN` to `FINISHED` or `CANCELLED`, by its command, at the next revision; nothing else changes. It is never deleted.
- `inventory_count_group` rows are inserted only by the open command of their open session, numbered from 1, inside the scope, matching their stock group; update and delete are refused.
- `inventory_count_line` rows are inserted only by `INVENTORY_COUNT_RECORD` of an open session, or as the one line of a spot count by `INVENTORY_SPOT_COUNT`, attributed to the command's actor and instant, numbered next, of countable stock in scope. A worklist line has its group's identity; a line without a group is `UNEXPECTED` and names no worklist group of that identity; a correction replaces an earlier line of the same count and keeps its stock group (location, item, variant, lot, expiry, worklist group and stock group). Update and delete are refused.
- `inventory_count_event` rows are bound to their command (type, actor, instant and count), numbered from 1 (`OPENED`, or `FINISHED` for a spot count), and their snapshot must equal the live header, the worklist (on `OPENED`) and the lines that command recorded. Update and delete are refused.
- `storage_location` changes its parent only when no open session's scope location is in the symmetric difference of the old and new ancestor chains, and changes its state (retired or restored) only when neither it nor an ancestor is an open session's scope location (`cya_storage_location_count_bu`); a location is inserted beneath a parent only when neither the parent nor an ancestor is one (`cya_storage_location_count_bi`).
- `catalog_item` changes its category only when no open session is scoped to the old or new category, and changes its kind or tracking mode only when no open session covers it (`cya_catalog_item_count_bu`). No countable item is inserted while an open session counts all items or its category (`cya_catalog_item_count_bi`), and no variant is inserted for an item an open session covers (`cya_catalog_variant_count_bi`).
- The audit target CHECK and guard admit `INVENTORY_COUNT` for an existing count.
- Reversing the migration is refused once any count, worklist row, line, event, count audit event or count command receipt exists.
