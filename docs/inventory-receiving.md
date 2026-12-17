# Inventory receiving

SPEC 10.8 MOV-1, 10.7 LED-5, CST-1 to CST-3, 10.6 CAT-8, 10.5 IAZ-1, IAZ-2 and IAZ-5; [issue #587](https://github.com/JustApu/CheckYourAmbulance/issues/587); receipt types [issue #668](https://github.com/JustApu/CheckYourAmbulance/issues/668) (AC-50 item 8); posting finance-entered costs without financial manage, cost option B, [issue #667](https://github.com/JustApu/CheckYourAmbulance/issues/667) (AC-49 item 7).

Code:
- `cya/inventory/receiving.py`: the receipt commands and who may see a receipt;
- `cya/inventory/receipt_types.py`, `receipt_type_views.py` and `templates/inventory/receipt_types.html`: the agency's receipt types and their page (#668);
- `cya/inventory/ledger.py`: `prepare_posting`, the posting core that `post_transaction` and receipt posting share;
- `cya/inventory/receiving_views.py` and `templates/inventory/receipt*.html`: the pages;
- the cya_inventory migrations `receipts` (the tables) and `receipt_rules` (the database rules), which follow the discrepancy migrations (#589), then `receipt_types` and `receipt_type_rules` (#668), then `receipt_cost_author` and `receipt_cost_author_rules` (#667).

## A receipt (MOV-1)

A receipt has a header and lines.

The **header**:
- **source:** a supplier (`source_type` `SUPPLIER`, an active supplier of the agency), or another source named in text (`OTHER`, up to 200 characters on one line). Never both.
- **receipt type:** one of the agency's receipt types (see Receipt types). A new receipt, or a draft whose type changes, needs an active type of the agency.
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

## Receipt types (MOV-1, IAZ-2, AC-50 item 8)

Each agency has its own list of receipt types: a name (up to 100 characters, unique in the agency ignoring case and spacing), a sort order (0 to 1,000,000; the list is ordered by sort order, then name) and an active flag.

- **Seeded.** Every agency starts with Purchase, Donation and Other (sort orders 10, 20, 30). Provisioning and `create_organization` call `receipt_types.ensure_default_receipt_types`, and migration `receipt_types` seeded the agencies that existed before. Each seeded row has a `seed_key` (`PURCHASE`, `DONATION`, `OTHER`) that never changes, so seeding again matches by key, never by name: it neither duplicates a type nor overwrites one the agency renamed or deactivated. Seeding is part of creating the agency and writes no command or history. The database admits a seeded row only as its exact default, and an added type only from its create command.
- **Managed by catalog management.** Only a user with the *catalog* grant at the agency root adds, renames, reorders, deactivates and reactivates types; *manage stock* alone does not permit it.

  | Command | Audited as | What it does |
  | --- | --- | --- |
  | `create_receipt_type` | `RECEIPT_TYPE_CREATE` | adds an active type; without a sort order it goes 10 after the last type |
  | `update_receipt_type` | `RECEIPT_TYPE_UPDATE` | renames a type or changes its sort order, at its current revision |
  | `set_receipt_type_active` | `RECEIPT_TYPE_SET_ACTIVE` | deactivates or reactivates a type, at its current revision |

  All three have the audit target `RECEIPT_TYPE`, record the type before (update and active changes) and after, and append one `receipt_type_event` whose snapshot is the type after the change. The database binds each change of a type to that event (see Database rules), so a type cannot change without its command.
- **Never deleted.** A type is deactivated instead. A posted receipt keeps its type, whatever later happens to the type.
- **Inactive types on receipts.** A new receipt takes an active type only (`RECEIPT_TYPE_INACTIVE` otherwise). A draft whose type is deactivated later keeps and displays that type, may be saved with it unchanged and may be posted with it. When the draft is edited the user may keep that type or switch to an active one; switching to another inactive type is refused. Once the draft switches away, the deactivated type is no longer its own.
- **Other agencies.** An unknown id, or a type of another agency, is refused with `INVALID_RECEIPT_TYPE`; the database refuses it too.
- **Existing receipts.** Migration `receipt_types` pointed every receipt at its agency's seeded row for its old `PURCHASE`, `DONATION` or `OTHER` value. Receipt events written before keep the old value in their snapshot; the history shows it with its old label.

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
- **Effective now, or earlier.** The transaction is effective when it is posted (its recorded instant), or at an earlier instant given under the agency's [backdating window](inventory-backdating.md).
- **No empty posting.** A draft with no lines is refused with `RECEIPT_HAS_NO_LINES`.
- **Concurrency.** Every command holds the agency lock and checks the revision: a stale revision is refused with `STALE_REVISION`, and only a draft changes (`RECEIPT_NOT_DRAFT`).
- **Replay (REC-4).** Sending a command again with the same operation id returns the original result and changes nothing.
- **Posted is final.** A posted receipt and its lines are never changed or deleted.

## Permissions (IAZ-1, IAZ-2, CST-3)

- **Drafting, editing and discarding** need *manage stock* at every location the draft names, before and after the change. Removing a line therefore needs it at that line's location too. An empty draft needs *manage stock* at one active location or more.
- **Costs on a draft.** Any request that gives a line's `unit_cost`, even null or equal to the saved cost, needs *financial manage* at that line's location, so the outcome never reveals a saved cost. A line sent without `unit_cost` that names an existing draft line (`line_id`) keeps that line's cost when its item, variant, unit and location are unchanged. Changing those on a costed line needs *financial manage* at its old and new locations, and removing a costed line needs it at that line's location; otherwise the change is denied. So a user without financial rights can edit a costed draft but never change or clear its costs.
- **Posting** needs *manage stock* at every line's location (MOV-1). It also needs everything a ledger posting enforces, including *financial manage* at the location of every line whose known cost is not finance-authored (see Cost authorship; CST-3, owner decisions 2026-12-16, options A and B). A user without it cannot post that draft. The page then says only "You can't post this receipt.", with no mention of costs, exactly as for any other denied post, so the refusal does not tell whether the draft has costs.
- Every denial is audited as a denied command.

## Cost authorship (MOV-1, CST-3, AC-49 item 7; #667, option B)

The owner chose "cost option B" on 2026-12-16: a user with *manage stock* but without *financial manage* may post a draft whose known costs finance entered, when nothing that affects those costs changed since. Option A still holds for every other cost.

- **Cost author.** Each line with a known cost records `cost_author`: the user who entered or last changed the cost. Only a user with *financial manage* at the line's location can give a cost, so the author had it there when the cost was given. An unknown cost has no author.
- **Entering a cost.** A command line that carries `unit_cost` enters the cost, even with the saved value: its actor becomes the author and the cost is current. On the page that is a financial manager saving the form, whose cost field sends the line's cost (a saved cost is in the field), so saving the page is entering the costs again.
- **Cost-affecting fields.** Item or variant, unit, quantity, location, lot and expiry (MOV-1). A changed item, variant, unit or location drops the cost, as before, and needs *financial manage* at the old and new locations. A changed quantity, lot or expiry keeps the cost but makes it **stale** (`cost_stale`), whoever makes the change, financial managers included, unless that same command gives the cost again.
- **Lineage, not values.** A stale cost stays stale even when the field is changed back to its old value, until a command gives the cost again. It is a flag on the line, carried forward by every save, so a restore cannot clear it.
- **Finance-authored.** A known cost with an author that is not stale. A user without *financial manage* at a line's location may post the draft only when every known cost at such locations is finance-authored; one stale cost, or one with no author (saved before #667), refuses the whole posting until a financial manager gives it again or posts it. Posting a finance-authored cost is not changing it.
- **Where it is enforced.** `post_receipt` reads the locked draft's lines and passes the indexes of the finance-authored lines to `ledger.prepare_posting` as `authored_costs`. The ledger's CST-3 check then skips those lines and still requires *financial manage* for every other known cost. Only a `RECEIPT` posting accepts `authored_costs`; `post_transaction` never passes it, so a direct ledger posting of a cost still needs *financial manage*.
- **History and audit.** Every receipt event's snapshot keeps each line's `cost_author` and `cost_stale` with its cost. The command's audit snapshot names each line's `cost_author` but carries no cost and no staleness, and the audit's actor is the poster, so the audit of a posting names both.
- **What a poster without financial view sees.** Nothing about costs: no cost, no cost field, no cost author and no note. With *financial view* at the line's location, the receipt page and its history show each known cost with "Entered by" its author (the display name, else the email), or "Entered before cost authors were recorded" only for a cost saved before issue #667 with no author, and "the line changed since" when it is stale.

## Adding a supplier while receiving (CAT-8)

Receivers never add suppliers: the owner decided on 2026-12-16 that only catalog managers do (SPEC 18.2.0 CAT-8, [issue #670](https://github.com/JustApu/CheckYourAmbulance/issues/670)). The receipt page offers **Add a supplier** only to users with the *catalog* grant at the agency root. `suppliers.create_supplier` has no receiving-location path: manage stock alone is refused. The new supplier is then chosen in the header and saved.

## History (AUD-1)

Each receipt command appends exactly one `inventory_receipt_event` in the same transaction: `CREATED`, `UPDATED`, `DISCARDED` or `POSTED`, numbered from 1 per receipt. Its snapshot is the header after the change and all the lines, each with its cost, cost author and staleness (#667), so the before and after of every accepted change are consecutive events. Events written before #667 have no cost author or staleness.

- **Audit snapshots.** The command's audit `new_snapshot` (and `prior_snapshot` for update, discard and post) carries the same header and lines **without** costs or staleness, but with each line's `cost_author`, which CST-3 requires the audit to record. Costs live only in the events. A `cost_author` shows that a line has a known cost, so it is financial data: the audit keeps it internally, and no page, API or export may show receipt audit snapshots to a user without *financial view* at that line's location. No such reader exists today; any future one must drop or gate `cost_author` (CST-3, IAZ-2; Codex review 7771470980).
- **The page** shows the history, oldest first, to anyone who may see the receipt, with the same line visibility as the receipt. A line's cost, and who entered it, are shown only with *financial view* at that line's location; others see no cost and no sign of one.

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
- **The receipt type** select lists the agency's active types in list order. On a draft whose type was deactivated since, it also lists that type, labelled "(inactive)". A new receipt starts with the first active type.
- **`/inventory/receipt-types/`** lists the agency's types, active first, with forms to add, rename and reorder them and to make them inactive or active, and the newest 50 changes, with older pages. It needs the *catalog* grant at the agency root; a refusal is audited as `MANAGE_INVENTORY_RECEIPT_TYPES`. A malformed request is refused with 400 and changes nothing.
- **Shell:** the inventory home links to Receiving for users with *view stock* or *manage stock* somewhere, or at the agency root, and to Receipt types beside Suppliers for catalog managers.
- **View-as and offboarding:** the four pages are readable; saving, posting, discarding and receipt-type changes are POSTs, which are refused there.

## Database rules (`receipt_rules`)

- **Tenant references:** every reference stays in the agency.
- **`inventory_receipt`:**
  - starts as a draft at revision 1 (`cya_inv_receipt_bi`);
  - changes only while it is a draft: edited, posted or discarded, each moving the revision by one; posting and discarding change no other detail (`cya_inv_receipt_bu`);
  - is posted only with a `RECEIPT` transaction of an `INVENTORY_RECEIPT_POST` command, recorded at `posted_at`, whose ledger lines and cost layers match its lines exactly, in order (`cya_inv_receipt_bu`);
  - its source, posted fields and revision are checked by CHECK constraints;
  - is never deleted.
- **`inventory_receipt_line`:** is written, changed and removed only while its receipt is a draft. A variant is of its item, and a packaging unit is of that item or variant.
- **`inventory_receipt_event`:** append-only (update and delete refused); one event per command (`command_id` is unique); each event comes from its receipt command, matched to its event type, actor and time (`cya_inv_receipt_evt_bi`); its sequence is the next for the receipt, and 1 exactly for `CREATED`. Its snapshot is bound to the live rows when inserted: thirteen header keys, each equal to the receipt (dates as ISO dates, `posted_at` as a UTC instant with microseconds), and `lines` ordered by line number, as many as the receipt has, each with ten keys equal to that line (the cost compared as a decimal, null for null); twelve keys since #667 (see below). So a command writes its event after its receipt and line changes.
- **`cya_ledger_txn_bi`** accepts a `RECEIPT` transaction from an `INVENTORY_RECEIPT_POST` command only when its id is the `transaction_id` in that command's response, so a posting command attributes exactly one transaction. It still accepts `LEDGER_POST` as before.
- **Audit:** `INVENTORY_RECEIPT` is added to the audit target check and guard.
- **`receipt_type_rules` (#668):**
  - a `receipt_type` row is inserted only by its create command or as a seeded default (`cya_receipt_type_bi`): a row without `seed_key` needs the `RECEIPT_TYPE_CREATE` command receipt of its agency whose response `receipt_type_id` is the row's id (the command appends its receipt before it inserts the row), and must start active at revision 1 ("a new receipt type needs its create command"); a seeded row must be exactly its key's default (Purchase/purchase/10, Donation/donation/20 or Other/other/30, compared byte for byte), active, at revision 1 ("a seeded receipt type must be its default"), and the unique key allows one per agency. The defaults are the frozen copy in migration `receipt_types`, which a test compares with `DEFAULT_RECEIPT_TYPES`;
  - `receipt_type` is never deleted, and its id, agency and `seed_key` never change (`cya_receipt_type_bd`, `cya_receipt_type_bu`);
  - every other change to a `receipt_type` row (name, name_key, sort_order, active or revision) must move the revision by exactly one and leave the row equal to the snapshot (name byte for byte, sort_order, active, revision) of the type's latest event; otherwise `cya_receipt_type_bu` refuses it ("receipt type change needs its event"). So a raw update, or a replay of an earlier event, is refused, and each event allows one change;
  - `receipt_type_event` is append-only (update and delete refused); one event per command (`command_id` is unique); each event comes from its receipt-type command, matched to its event type, actor and time, and the command's response `receipt_type_id` names the event's type (`cya_receipt_type_evt_bi`); its sequence is the next for the type, and only sequence 1 may be `CREATED`;
  - the event's snapshot has exactly name (text), sort_order (integer), active (boolean) and revision (integer). A `CREATED` snapshot must equal the live row, inserted just before at revision 1. Any other snapshot must be at the live revision plus one (the row is updated just after); `UPDATED` keeps the live active flag, and `DEACTIVATED`/`REACTIVATED` keep the live name and sort order and flip the live active flag. The type's previous event, if any, must carry the live revision, so an event the row never took blocks the next one and snapshot revisions run without gaps;
  - so the create command inserts the row and then its event, while the update and set-active commands write the event first and then update the row. Seeded rows are inserted at revision 1 with no event; their first change is event 1, at revision 2;
  - `inventory_receipt.receipt_type_id` is a type of the receipt's agency (a tenant foreign key);
  - `cya_inv_receipt_bi` refuses a new receipt without an active type, and `cya_inv_receipt_bu` refuses changing a draft's type to an inactive one, each under a share lock on the type row; posting or keeping a deactivated type is allowed;
  - `cya_inv_receipt_evt_bi` compares the snapshot's `receipt_type` with `receipt_type_id`;
  - `RECEIPT_TYPE` is added to the audit target check and guard.
- **`receipt_cost_author` and `receipt_cost_author_rules` (#667):**
  - `inventory_receipt_line.cost_author_id` is a user of the line's agency (a tenant foreign key); a CHECK keeps an unknown cost without an author and not stale;
  - a direct change to a line (`cya_inv_receipt_line_bu`) never sets, changes or clears a cost author and never clears a stale cost unless the cost is cleared too; a change to a costed line's item, variant, unit, quantity, location, lot, expiry or cost marks the cost stale. Receipt commands never update a line: they replace the draft's lines;
  - `cya_inv_receipt_evt_bi` binds each snapshot line's `cost_author` and `cost_stale` (a JSON boolean) to the live row, so lines have twelve keys; and a current (not stale) cost whose author is not the event's actor must appear unchanged in the receipt's previous event: same item, variant, unit, quantity, location, lot, expiry, cost and author, not stale. So a command names itself as a cost's author or carries a cost exactly as the previous command left it, and a `CREATED` event names only its own actor. Whether that actor had *financial manage* is checked by the command, as for every permission;
  - reversing `receipt_cost_author_rules` restores the line update trigger of `receipt_rules` and the event trigger of `receipt_type_rules` exactly. `receipt_cost_author_rules` ends with a guard, so reversing it refuses, before any trigger is dropped, while any line records a cost author or a stale cost, or any receipt event or audit snapshot records them (since 0028 every snapshot line carries `cost_author` and `cost_stale`, and commands replace a draft's lines, so history can name an author no current line has).
- **Reversing:** `receipt_type_rules` (0027) refuses to reverse once an agency added a type, a type changed, a `RECEIPT_TYPE` audit target exists, or any append-only history names a receipt type by id: a receipt event snapshot, an audit snapshot or a command response written since 0026. Reversing would orphan those ids, so in practice it is possible only before any receipt is written under 0026. Reversing restores the audit target check and guard of `0025_property_rules`. Reversing `receipt_types` (0026) then maps every receipt back to its type's old value and restores the receipt triggers of `receipt_rules` exactly. `receipt_rules` refuses to reverse (for example `migrate cya_inventory 0020_discrepancy_rules`) while receipts, receipt events, `INVENTORY_RECEIPT` audit targets or receipt postings exist, so `receipts` is reversed only with empty tables. Reversing restores the audit target check and guard of `0020_discrepancy_rules` (with `INVENTORY_DISCREPANCY`) and the ledger trigger of `0014_ledger_rules`.

## Boundaries

- **Corrections (#596):** a posted receipt is corrected by a linked ledger transaction (LCR-1, `LedgerTransaction.corrects`). That includes a cost: a layer's cost is corrected with `COST_CORRECT` (see [inventory-costs.md](inventory-costs.md)).
- **Backdating (#597):** `received_on` does not backdate the posting. The posting is backdated only by the effective instant entered when posting, under the ledger's [backdating window](inventory-backdating.md); `received_on` stays the document's date.
- **Imports (#605):** receipts are not imported yet. An import must apply the same validation and permissions.
- **Scanning (CAT-9):** filling lines by scanning is not part of this page yet.
