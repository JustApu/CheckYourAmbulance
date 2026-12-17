# Inventory transfers

A transfer moves stock from one storage location to another in one step. It is drafted, then posted as one `TRANSFER` ledger transaction that keeps each stock group's lot, expiry and cost layers (SPEC 10.8 MOV-2, MOV-3, MOV-7, 10.7 LED-4, LED-5; issue #591). Two-stage transfers through an in-transit location are issue #592 and are not part of this.

The service is `cya.inventory.transfers`; the pages are in `cya.inventory.transfer_views`. No change to the ledger posting core (`cya.inventory.ledger`) was needed: transfers use its existing `TRANSFER` support through `prepare_posting`.

## A transfer (MOV-3, MOV-7)

- **source** and **destination:** two different storage locations of the agency, both active and neither in transit (`TRANSFER_SAME_LOCATION`, `LOCATION_RETIRED`, `LOCATION_NOT_POSTABLE`). Every line moves from the source to the destination.
- **notes** (optional, up to 2,000 characters).
- **lines** (up to 50), each with an item (and a variant when the item has variants), an optional packaging unit and the quantity moved in entered units. Stocked inventory items move whatever their tracking mode, except individually tracked property (`ITEM_IS_ASSET`), which moves as an asset.
- **picks:** each line names the stock groups (lot and expiry) at the source it moves, with a base-unit quantity for each.

## Choosing stock groups (MOV-2)

- **Suggested first.** The page pre-fills each new line with the groups the stock selection suggests (`allocation.suggest` with the `TRANSFER` operation, FEFO then FIFO among usable groups). Where usable stock falls short, the other groups this move allows fill the rest in the same order (`allocation.choices`): the unheld part of a partly held group, quarantined stock leaving a quarantine source, and expired stock going into a quarantine destination. The user may keep them or choose other groups at the source from every group the move allows, each unusable one named as such (expired, in quarantine); a choice that differs from the suggestion is recorded as `physical_override`. Changing the source chooses the groups again.
- **Checked when saved.** Saving checks the picks against current stock (`allocation.validate`): each group is of the line's item or variant at the source, usable for this move, holds what is picked, and appears once in the whole transfer (`DUPLICATE_STOCK_GROUP`).
- **The whole quantity.** A transfer never moves less than it says: a line needs picks (`SELECTION_REQUIRED`) that add up to its base quantity exactly (`SELECTION_SHORT`, `SELECTION_EXCEEDS_REQUEST`). A transfer names at most 200 groups in all, one ledger request line each (`TOO_MANY_STOCK_GROUPS`). The ledger's 200 limit counts request lines, so a transfer at the limit still posts, with two ledger lines per group (400).

## Expired and quarantined stock (LOT-3)

- Expired stock moves only into a quarantine location (`STOCK_EXPIRED` otherwise).
- Held stock is not moved: only the unheld part of a partly held group is available (`STOCK_HELD` otherwise).
- Stock leaves a quarantine location only when it is not expired, and only for a user with *adjust* there. A held part remains in quarantine.

## Lifecycle (LED-5)

- **Drafts hold nothing.** A draft or a discarded transfer changes no balance, reserves no stock and writes nothing to the ledger. Another posting may take the same stock first.
- **Concurrency.** Editing, discarding and posting hold the agency lock and check the revision (creating a draft takes no lock, since a draft holds nothing): a stale revision is refused with `STALE_REVISION`, and only a draft changes (`TRANSFER_NOT_DRAFT`). An empty draft is refused when posted (`TRANSFER_HAS_NO_LINES`).
- **Posting revalidates everything.** Under the lock it checks the locations, the permissions and each line's saved picks against current stock again, as saving does. A group that now holds less than its pick, or is no longer usable for this move, refuses the posting with the selection's reason (`INSUFFICIENT_STOCK`, `STOCK_EXPIRED`, …); nothing moves and the transfer stays a draft for the user to correct. The ledger checks the balances once more as it writes.
- **One transaction.** Posting writes one `TRANSFER` transaction, effective when posted, with two ledger lines per pick: the pick's quantity out of its group at the source and the same lot and expiry into the destination, each naming the other location as its counterpart. Cost layers follow the stock through the ledger's replay (CST-2); see [inventory-costs.md](inventory-costs.md).
- **Replay (REC-4).** Sending a command again with the same operation id returns the original result and changes nothing.
- **Posted is final.** A posted or discarded transfer, its lines and picks are never changed or deleted.

## Permissions (MOV-7, IAZ-1, IAZ-5)

- **Drafting, editing, discarding and posting** need *manage stock* at both the source and the destination, *view stock* at the source to see its groups, and *adjust* at a quarantine source. An edit needs them for the locations before and after the change.
- **Seeing a transfer:** a draft is seen by those who may edit it; a posted or discarded transfer only by those with *view stock* at both ends, with all its lines and history (but see History for earlier versions of a draft). IAZ-5 needs the permission at both endpoints, so *view stock* at one end is not enough: everyone else finds the transfer absent from the lists and gets a 404, not a denial. Two-stage receipt by someone at the destination only is MOV-8 (issue #592), not this page.

## History (AUD-1)

- **Events.** Each command writes one `inventory_transfer_event` (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`) with a snapshot of the header, the lines and each line's picks, and one audit event with the target `INVENTORY_TRANSFER`.
- **The page** shows the history, oldest first, to anyone who may see the transfer. A draft's ends can change, so an earlier version may name other locations: a change whose two ends the viewer may not both view stock at is left out, not redacted (IAZ-5). The page numbers the changes it shows 1, 2, 3 in order, so a left-out change leaves no gap.

## Pages

- **Shell:** the inventory home links to Transfers for users with *view stock* or *manage stock* somewhere or at the root.
- **`/inventory/transfers/`** lists the transfers the user may see, with filters for drafts, posted and discarded.
- **`/inventory/transfers/new/`** and **`/inventory/transfers/<id>/`** are the editor and the detail page: the two locations, lines with their suggested or chosen groups, and save, post and discard as separate forms, each with its own operation id.
- **Scanning:** the editor's scan field fills the next empty row from an item, variant, packaging or stock-group label, and fills an empty From, then To, from a location label.
- **View-as and offboarding:** the pages are readable; every change is a POST, which is refused there.

## Failure behavior

- A refused command changes nothing: the page shows the reason and keeps what was entered.
- When the database or the authorization data cannot be read, the pages answer 503 and change nothing.
- A transfer the user may not see answers 404; a change the user may not make answers 403.

## Database rules (`transfer_rules`)

- **Tenant references:** every reference stays in the agency.
- **Only their commands write.** A change to a transfer, its lines or picks is refused unless a command of the matching type is running for that transfer: its command receipt, which names the transfer and is appended before the rows change, has not yet written its event. That includes inserting a transfer: only the running create command, whose receipt names the new transfer's id, may insert it, recording that command's actor and time as its creator and creation time, and the command then writes the `CREATED` event, so no transfer exists without its history. Route tests that only need a draft record it the same way, with `cya.testing.transfers.record_transfer`.
- **`inventory_transfer`:** starts as a draft at revision 1 with nothing posted, between two different locations. Only a draft changes, each change adds 1 to the revision, and its creator and creation time never change. While picks exist, the source does not change. Posting or discarding changes no detail. A posted transfer has lines, each line's picks add up to it, and it names the posting command's `TRANSFER` transaction, recorded at its posting time, with two ledger lines per pick and, for each pick, a line out of its group at the source toward the destination for exactly its quantity. Never deleted.
- **`inventory_transfer_line` and `inventory_transfer_pick`:** written and removed only while their transfer is a draft, never changed. A variant is of its item, a packaging unit of that item or variant, and a pick's group of its line's item or variant at the transfer's source.
- **`inventory_transfer_event`:** append-only; one event per command; each comes from its command, matched to its event type, actor and time; the sequence is the next, and 1 exactly for `CREATED`; the snapshot is bound to the live rows when inserted.
- **`cya_ledger_txn_bi`** also accepts a `TRANSFER` transaction from an `INVENTORY_TRANSFER_POST` command when its id is the `transaction_id` in that command's response.
- **Audit:** `INVENTORY_TRANSFER` is added to the audit target check and guard.
- **Reversing:** `transfer_rules` refuses to reverse while transfers, their lines, picks or events, audit events with the target `INVENTORY_TRANSFER`, or command receipts of transfer commands exist; restore a backup or rebuild the database instead.
