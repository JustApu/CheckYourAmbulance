# Inventory receiving

SPEC 10.8 MOV-1, 10.7 LED-5, CST-1 to CST-3, 10.6 CAT-8, 10.5 IAZ-1, IAZ-2 and IAZ-5; [issue #587](https://github.com/JustApu/CheckYourAmbulance/issues/587).

Code:
- `cya/inventory/receiving.py`: the receipt commands and who may see a receipt;
- `cya/inventory/ledger.py`: `prepare_posting`, the posting core that `post_transaction` and receipt posting share;
- `cya/inventory/receiving_views.py` and `templates/inventory/receipt*.html`: the pages;
- the cya_inventory migrations `receipts` (the tables) and `receipt_rules` (the database rules), which follow the discrepancy migrations (#589).

## A receipt (MOV-1)

A receipt has a header and lines.

The **header**:
- **source:** a supplier (`source_type` `SUPPLIER`, an active supplier of the agency), or another source named in text (`OTHER`, up to 200 characters on one line). Never both.
- **receipt type [P]:** `PURCHASE`, `DONATION` or `OTHER`. These values are provisional.
- **received on:** the date on the delivery document, not after the agency's today. It is informational only: the stock counts from when the receipt is posted (see Boundaries).
- **reference** (optional, up to 100 characters on one line) and **notes** (optional, up to 2,000 characters).
- **receiver:** an active user of the agency; it defaults to the user who creates the draft.

Each **line** names:
- an item, or a variant when the item has variants (CAT-2);
- a whole quantity, from 1 to 1,000,000, in the base unit or an active packaging unit (CAT-6);
- an active storage location (not an in-transit location);
- lot and expiry as the item's policies require (LOT-1); expired stock is received only into a quarantine location (LOT-3);
- optionally a cost per entered unit (CST-1). Leaving it out records it as **unknown**, which is not zero.

Two lines of one stock group (item or variant, location, lot and expiry) are refused with `DUPLICATE_STOCK_GROUP`: combine them. A receipt has at most 200 lines.

## Lifecycle (LED-5)

| Command | Audited as | What it does |
| --- | --- | --- |
| `create_receipt` | `INVENTORY_RECEIPT_CREATE` | creates a draft with its header and any lines |
| `update_receipt` | `INVENTORY_RECEIPT_UPDATE` | replaces a draft's header and all its lines, at the draft's current revision |
| `discard_receipt` | `INVENTORY_RECEIPT_DISCARD` | discards a draft; it is kept and never posts |
| `post_receipt` | `INVENTORY_RECEIPT_POST` | posts a draft, at its current revision |

All four have the audit target `INVENTORY_RECEIPT`.

- **Drafts hold nothing.** A draft or a discarded receipt changes no balance, reserves no stock and writes nothing to the ledger.
- **Saving validates.** Saving checks the header and every line as a posting made then would (catalog, units, locations, policies, the usable-through date, duplicate groups), so mistakes show early.
- **Posting validates again.** Everything is checked again when posting, against the state at that moment: an item, variant, unit or location made inactive or retired since, a changed lot or expiry policy, or a supplier made inactive, refuses the posting with its reason. Nothing changes.
- **One transaction.** Posting writes exactly one `RECEIPT` ledger transaction, whose lines are the receipt's lines in order, with one cost layer per line (CST-2), and marks the receipt posted with that transaction and the posting time. It is one command and one database transaction: the receipt is posted and the stock moves together, or neither happens.
- **Effective now.** The transaction is effective when it is posted (its recorded instant).
- **No empty posting.** A draft with no lines is refused with `RECEIPT_HAS_NO_LINES`.
- **Concurrency.** Every command holds the agency lock and checks the revision: a stale revision is refused with `STALE_REVISION`, and only a draft changes (`RECEIPT_NOT_DRAFT`).
- **Replay (REC-4).** Sending a command again with the same operation id returns the original result and changes nothing.
- **Posted is final.** A posted receipt and its lines are never changed or deleted.

## Permissions (IAZ-1, IAZ-2, CST-3)

- **Drafting, editing and discarding** need *manage stock* at every location the draft names, before and after the change. Removing a line therefore needs it at that line's location too. An empty draft needs *manage stock* at one active location or more.
- **Costs on a draft.** Any request that gives a line's `unit_cost`, even null or equal to the saved cost, needs *financial manage* at that line's location, so the outcome never reveals a saved cost. A line sent without `unit_cost` that names an existing draft line (`line_id`) keeps that line's cost when its item, variant, unit and location are unchanged. Changing those on a costed line needs *financial manage* at its old and new locations, and removing a costed line needs it at that line's location; otherwise the change is denied. So a user without financial rights can edit a costed draft but never change or clear its costs.
- **Posting** needs *manage stock* at every line's location (MOV-1). It also needs everything a ledger posting enforces, including *financial manage* at the location of every line that carries a cost (CST-3; owner decision 2026-12-16, option A): a user without it cannot post a costed draft. The page then says only "You can't post this receipt.", with no mention of costs.
- Posting a draft that finance has costed, by staff without financial manage: a later issue.
- Every denial is audited as a denied command.

## Adding a supplier while receiving (CAT-8)

Receivers never add suppliers: the owner decided on 2026-12-16 that only catalog managers do (SPEC 18.2.0 CAT-8, [issue #670](https://github.com/JustApu/CheckYourAmbulance/issues/670)). The receipt page offers **Add a supplier** only to users with the *catalog* grant at the agency root. `suppliers.create_supplier` has no receiving-location path: manage stock alone is refused. The new supplier is then chosen in the header and saved.

## History (AUD-1)

Each receipt command appends exactly one `inventory_receipt_event` in the same transaction: `CREATED`, `UPDATED`, `DISCARDED` or `POSTED`, numbered from 1 per receipt. Its snapshot is the header after the change and all the lines, each with its cost, so the before and after of every accepted change are consecutive events.

- **Audit snapshots.** The command's audit `new_snapshot` (and `prior_snapshot` for update, discard and post) carries the same header and lines **without** costs: audit records are visible without financial rights. Costs live only in the events.
- **The page** shows the history, oldest first, to anyone who may see the receipt, with the same line visibility as the receipt. A line's cost is shown only with *financial view* at that line's location; others see no cost and no sign of one.

## Pages

- **`/inventory/receipts/`** lists:
  - drafts the user may edit;
  - posted or discarded receipts with a line at a location where the user may *view stock*.

  It needs *view stock* or *manage stock* somewhere (or at the agency root). A refusal is audited as `VIEW_INVENTORY_RECEIPTS`.
- **`/inventory/receipts/new/`** needs *manage stock* at an active location. A refusal is audited as `CREATE_INVENTORY_RECEIPT`.
- **`/inventory/receipts/<id>/`** shows:
  - a draft, with the editor, to users who may edit it;
  - a posted or discarded receipt to users who may view stock at one of its lines' locations. It lists only the lines at locations where they may view stock.

  Anyone else gets *not found*, not a redacted page (IAZ-5).
- **The editor** has a header form and five empty line rows, with **Add 5 more rows**. Empty rows are ignored. Save, post and discard are separate forms, each with its own operation id.
- **Costs** are shown only where the user has *financial view* at the line's location: read-only, or as a field where they also have *financial manage*. Others see no cost and no sign of one (IAZ-2). The forms send a cost only from a cost field, and only when one is entered or a saved one is cleared, so users without *financial manage* never send one.
- **Actions.** The new-receipt form accepts only `save` and `more`; the receipt page only `save`, `more`, `post`, `discard` and `supplier`. Anything else is refused with 400 and changes nothing.
- **Shell:** the inventory home links to Receiving for users with *view stock* or *manage stock* somewhere, or at the agency root.
- **View-as and offboarding:** the three pages are readable; saving, posting and discarding are POSTs, which are refused there.

## Database rules (`receipt_rules`)

- **Tenant references:** every reference stays in the agency.
- **`inventory_receipt`:**
  - starts as a draft at revision 1 (`cya_inv_receipt_bi`);
  - changes only while it is a draft: edited, posted or discarded, each moving the revision by one; posting and discarding change no other detail (`cya_inv_receipt_bu`);
  - is posted only with a `RECEIPT` transaction of an `INVENTORY_RECEIPT_POST` command, recorded at `posted_at`, whose ledger lines and cost layers match its lines exactly, in order (`cya_inv_receipt_bu`);
  - its source, posted fields and revision are checked by CHECK constraints;
  - is never deleted.
- **`inventory_receipt_line`:** is written, changed and removed only while its receipt is a draft. A variant is of its item, and a packaging unit is of that item or variant.
- **`inventory_receipt_event`:** append-only (update and delete refused); one event per command (`command_id` is unique); each event comes from its receipt command, matched to its event type, actor and time (`cya_inv_receipt_evt_bi`); its sequence is the next for the receipt, and 1 exactly for `CREATED`. Its snapshot is bound to the live rows when inserted: thirteen header keys, each equal to the receipt (dates as ISO dates, `posted_at` as a UTC instant with microseconds), and `lines` ordered by line number, as many as the receipt has, each with ten keys equal to that line (the cost compared as a decimal, null for null). So a command writes its event after its receipt and line changes.
- **`cya_ledger_txn_bi`** accepts a `RECEIPT` transaction from an `INVENTORY_RECEIPT_POST` command only when its id is the `transaction_id` in that command's response, so a posting command attributes exactly one transaction. It still accepts `LEDGER_POST` as before.
- **Audit:** `INVENTORY_RECEIPT` is added to the audit target check and guard.
- **Reversing:** `receipt_rules` refuses to reverse (for example `migrate cya_inventory 0020_discrepancy_rules`) while receipts, receipt events, `INVENTORY_RECEIPT` audit targets or receipt postings exist, so `receipts` is reversed only with empty tables. Reversing restores the audit target check and guard of `0020_discrepancy_rules` (with `INVENTORY_DISCREPANCY`) and the ledger trigger of `0014_ledger_rules`.

## Boundaries

- **Corrections (#596):** a posted receipt is corrected by a linked ledger transaction (LCR-1, `LedgerTransaction.corrects`). That includes a cost: a layer's cost is corrected with `COST_CORRECT` (see [inventory-costs.md](inventory-costs.md)).
- **Backdating (#597):** posting is effective now. `received_on` does not backdate the posting; posting effective at an earlier instant within the agency's backdating window belongs to #597.
- **Imports (#605):** receipts are not imported yet. An import must apply the same validation and permissions.
- **Scanning (CAT-9):** filling lines by scanning is not part of this page yet.
