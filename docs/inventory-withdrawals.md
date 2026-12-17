# Inventory withdrawals

A withdrawal records stock taken out of a storage location for use somewhere else: restocking an ambulance, training, a station, an event, a donation, or a destination the agency names itself. It is drafted, then posted as one `WITHDRAWAL` ledger transaction. Posting never blocks on the recorded balance: what was actually taken is kept on the document, the ledger removes only what the record holds, and the rest opens an `OVERDRAW` discrepancy for review (SPEC 10.8 MOV-2 to MOV-6, 10.7 LED-5, 10.10 DSC-1; issue #590).

The service is `cya.inventory.withdrawals`; the pages are in `cya.inventory.withdrawal_views`.

## A withdrawal (MOV-3, MOV-4)

- **destination:** one of `AMBULANCE`, `TRAINING`, `STATION`, `EVENT`, `DONATION`, `CUSTOM` or `OTHER`.
  - `AMBULANCE`: when the agency has vehicle checks, one of the agency's vehicles (an active one, or the one the draft already names); otherwise the ambulance is named in text.
  - `CUSTOM`: one of the agency's custom destinations (an active one, or the one the draft already names).
  - `OTHER`: needs an explanation (up to 200 characters on one line).
  - The others take no detail.
- **notes** (optional, up to 2,000 characters).
- **lines** (up to 50), each with an item (and a variant when the item has variants), an optional packaging unit, the quantity **actually taken** in entered units, and the source location.
- **picks:** each line names the stock groups (lot and expiry) it was taken from, with a base-unit quantity for each, covering the line.
- **Only active consumable stock is issued (CAT-1).** A line's item and variant must be active when the draft is created, saved and posted (`CATALOG_ITEM_INACTIVE`), so a draft made before its item or variant was deactivated is refused until the line is changed; the stock itself stays readable and can still be moved, counted or disposed of.

## Choosing stock groups (MOV-2)

- **Suggested first.** The page pre-fills each new line with the groups the stock selection suggests (`allocation.suggest`, FEFO then FIFO among usable groups). The user may keep them or choose other usable groups at that location; a choice that differs from the suggestion is recorded as `physical_override`. For a posting to be backdated, the editor can choose the groups as of an earlier date and time, judging expiry then ([backdating](inventory-backdating.md)).
- **Checked when saved.** Saving checks the picks against current stock (`allocation.validate`): each group is usable, of the line's item or variant and location, holds what is picked, and appears once in the whole withdrawal (`DUPLICATE_STOCK_GROUP`). Picks short of the line are refused (`SELECTION_SHORT`) unless the location has no more usable stock than they cover.
- **No groups only when there is no stock.** A line without picks is accepted only while the location has no usable stock of that target (otherwise `SELECTION_REQUIRED`), and posting checks this again.

## Lifecycle (LED-5, MOV-6)

- **Drafts hold nothing.** A draft or a discarded withdrawal changes no balance, reserves no stock and writes nothing to the ledger. Another posting may take the same stock first.
- **Concurrency.** Every command holds the agency lock and checks the revision: a stale revision is refused with `STALE_REVISION`, and only a draft changes (`WITHDRAWAL_NOT_DRAFT`). An empty draft is refused when posted (`WITHDRAWAL_HAS_NO_LINES`).
- **Posting revalidates usability and holds, but not the picked quantity against the balance.** It checks that each confirmed group has no expiry, quarantine or in-transit reason and that the pick is within the group's unheld quantity, refusing with `STOCK_EXPIRED`, `STOCK_HELD`, `LOCATION_QUARANTINED` or `LOCATION_NOT_POSTABLE` as applicable. Unusable stock is never issued by flooring. Then, under the lock, it removes from each group the smaller of the picked quantity and what the group holds (the ledger's floor-at-zero mode, `prepare_posting(floor_at_zero=True)`).
- **The document keeps what was taken.** Each pick records `removed`; each line records `removed` (the sum of its picks) and `overdrawn` (the line's base quantity less what was removed).
- **Overdraw (DSC-1).** Every line with an overdrawn quantity opens one `OVERDRAW` discrepancy at the line's location for the line's item and variant and exactly that quantity, naming the posting transaction as its source when there is one, with the summary "Overdraw on withdrawal *id* line *n*: *q* taken beyond the recorded balance". The line links to it.
- **One transaction or none.** The groups that removed something form one `WITHDRAWAL` transaction to the withdrawal's destination, effective when posted, one ledger line per such pick. A withdrawal backdated under the agency's [backdating window](inventory-backdating.md) does not floor: it removes every pick in full or is refused, and opens no overdraw. For `CUSTOM` the transaction's `destination_text` is the custom destination's name; for an ambulance chosen from the vehicles, the vehicle's name. When nothing at all was removed, no transaction is written: the withdrawal is still posted, with no `posted_transaction`, and its discrepancies have no source transaction. They are traced through the posting command, which wrote both the `POSTED` event and each discrepancy's `OPENED` event, and through their summary. Under the agency lock, posting knows before it writes anything whether any group will give stock, so the command's response names the `transaction_id` only when that transaction is written, and is `null` otherwise.
- **Example (AC-47(3)).** A group holds 10. Two drafts each pick 8. The first posted removes 8. The second keeps 8 on its document, removes 2 and opens an `OVERDRAW` discrepancy of 6.
- **Replay (REC-4).** Sending a command again with the same operation id returns the original result and changes nothing.
- **Posted is final.** A posted or discarded withdrawal, its lines and picks are never changed or deleted.
- **Returns (MOV-9).** Stock that comes back is recorded as a [return](inventory-returns.md), which may name the posted withdrawal and is capped by what each pick removed and by each line's overdraw. A return never changes the withdrawal; the withdrawal page lists its returns and links to a new one.

## Custom destinations (MOV-4)

- The agency's own named destinations: name (up to 100 characters, unique in the agency ignoring case), sort order (0 to 9999) and active.
- Managed with *inventory settings* at the agency root. They are renamed or deactivated, never deleted; a deactivated destination stays on the drafts and postings that name it but cannot be chosen again.
- Their history is in `inventory_destination_event` (`CREATED`, `UPDATED`), with the audit target `INVENTORY_DESTINATION`.

## Permissions (MOV-5, IAZ-1, IAZ-2)

- **Drafting, editing, discarding and posting** need *withdraw* and *view stock* at every location the draft names, before and after the change.
- **Seeing a withdrawal:** a draft is seen by those who may edit it (an empty draft, by those with *withdraw* at one active location or more); a posted or discarded withdrawal by those with *view stock* at one of its lines' locations. Whatever the status, a draft's included, history lines at locations where the viewer lacks *view stock* are left out, and so are lines at other locations. Others find it absent (404), not denied (IAZ-5).
- **Custom destinations** are managed with *inventory settings* at the agency root.

## History (AUD-1)

- **Events.** Each command writes one `inventory_withdrawal_event` (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`) with a snapshot of the header, the lines with their posting results and overdraw discrepancy, and each line's picks, and one audit event with the target `INVENTORY_WITHDRAWAL`.
- **The page** shows the history, oldest first, to anyone who may see the withdrawal.

## Pages

- **Shell:** the inventory home links to Withdrawals for users with *view stock* or *withdraw* somewhere or at the root, and to Withdrawal destinations for users with *inventory settings* at the root.
- **`/inventory/withdrawals/`** lists the withdrawals the user may see, with filters for drafts, posted and discarded.
- **Scanning:** the editor's scan field fills the next empty row from an item, variant, packaging or stock-group label, and sets the location of the first row that has none from a location label.
- **`/inventory/withdrawals/new/`** and **`/inventory/withdrawals/<id>/`** are the editor and the detail page: destination, lines with their suggested or chosen groups, and save, post and discard as separate forms, each with its own operation id. A posted withdrawal shows per line what was taken, removed and overdrawn, with a link to the overdraw discrepancy.
- **`/inventory/destinations/`** lists and manages the custom destinations for users with *inventory settings* at the root.
- **View-as and offboarding:** the pages are readable; every change is a POST, which is refused there.

## Linked to a problem (INT-3, INT-4)

While an agency has Inventory and Ambulance checks, a withdrawal may be created from a problem's restocking panel and name that problem (`deficiency_id`). The link is set only on create, never changed or cleared, and keeps the withdrawal going to the problem's ambulance. Posting is unchanged and leaves the problem, its obligations and checks alone. The detail page shows "Restocks problem" with a link while both modules are on, and only to a user who may view problems (the Problems section role the problem page requires). See [Inventory and Ambulance checks together](inventory-ambulance-integration.md) for the panel, the starting line and its unit, and the failure behavior.

## Database rules (`withdrawal_rules`)

- **Tenant references:** every reference stays in the agency.
- **Only their commands write.** A change to a withdrawal, its lines or picks, or a custom destination (and a destination's insert) is refused unless a command of the matching type is running for that row: its command receipt, which names the row and is appended before the row changes, has not yet written its event. Every committed command has written its event, so a raw write outside a command is refused. The empty draft header itself may be inserted directly, as a receipt header may, but it gains lines only through its commands.
- **`inventory_withdrawal`:** starts as a draft at revision 1 with nothing posted. Only a draft changes, each change adds 1 to the revision, and its creator and creation time never change. Posting or discarding changes no detail. A posted withdrawal has a result on every line; it names the posting command's `WITHDRAWAL` transaction to the same destination, recorded at its posting time, with one ledger line per pick that removed something, for exactly that quantity from that group, or, when it names none, no pick removed anything. Never deleted.
- **`inventory_withdrawal_line` and `inventory_withdrawal_pick`:** written and removed only while their withdrawal is a draft. A variant is of its item, a packaging unit of that item or variant, and a pick's group of its line's item or variant at its location. Posting sets the results once: a line's `removed` equals its picks' `removed`, `removed` + `overdrawn` equals its base quantity, and its discrepancy is an `OVERDRAW` for exactly the overdrawn quantity at its location, item and variant.
- **`inventory_withdrawal_event` and `inventory_destination_event`:** append-only; one event per command; each comes from its command, matched to its event type, actor and time; the sequence is the next, and 1 exactly for `CREATED`; the snapshot is bound to the live rows when inserted.
- **`inventory_destination`:** starts active at revision 1; each change adds 1 to the revision; never deleted.
- **`cya_ledger_txn_bi`** also accepts a `WITHDRAWAL` transaction from an `INVENTORY_WITHDRAWAL_POST` command when its id is the `transaction_id` in that command's response.
- **Problem link (`0049_withdrawal_deficiency_link_rules`):** `deficiency_id` is a tenant reference; a linked withdrawal is `AMBULANCE` to its problem's vehicle; the link never changes; the event snapshot has eleven header keys, its `deficiency_id` equal to the row's.
- **Audit:** `INVENTORY_WITHDRAWAL` and `INVENTORY_DESTINATION` are added to the audit target check and guard.
- **Reversing:** `withdrawal_rules` refuses to reverse while withdrawals, destinations, their lines, picks or events, audit events with either target, command receipts of their commands, or ledger transactions to a `CUSTOM` destination exist; restore a backup or rebuild the database instead.
