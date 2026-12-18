# Inventory returns

A return records supply stock that comes back into a storage location: unused stock back from an ambulance, training, a station, an event or elsewhere. It is posted at once as one `RETURN` ledger transaction; there is no draft. It may be effective earlier, under the agency's [backdating window](inventory-backdating.md), but never before the withdrawal or shortfall it names. A return may name the posted withdrawal the stock left with, and is then capped by what that withdrawal took (SPEC 10.8 MOV-9, 10.7 LED-2, CST-1, LOT-1, LOT-3; issue #593).

The service is `cya.inventory.returns`; the pages are in `cya.inventory.return_views`. The command is `INVENTORY_RETURN_POST`.

## A return (MOV-9, MOV-4)

- **source:** where the stock came back from, one of a withdrawal's destination kinds: `AMBULANCE`, `TRAINING`, `STATION`, `EVENT`, `DONATION`, `CUSTOM` or `OTHER`.
  - `AMBULANCE`: when the agency has vehicle checks, one of the agency's vehicles; otherwise the ambulance is named in text.
  - `CUSTOM`: one of the agency's [custom destinations](inventory-withdrawals.md#custom-destinations-mov-4).
  - `OTHER`: needs an explanation (up to 200 characters on one line).
  - The others take no detail.
  - An inactive custom destination or vehicle is accepted only when it is the linked withdrawal's own (`DESTINATION_INACTIVE`, `VEHICLE_INACTIVE` otherwise).
- **notes** (optional, up to 2,000 characters).
- **withdrawal** (optional): a posted withdrawal the user may see. A draft or discarded one is refused (`WITHDRAWAL_NOT_POSTED`); one the user may not see is not found (`WITHDRAWAL_NOT_FOUND`).
- **lines** (up to 50), each with a consumable item (and a variant when the item has variants), an optional packaging unit, a whole quantity, the location it comes back into, and a lot and expiry as the item's policies allow (LOT-1).

## Linked returns

When a return names a withdrawal, every line names one of its lines (`RETURN_LINK_REQUIRED`, `WITHDRAWAL_LINE_NOT_FOUND`), with the same item and variant (`RETURN_LINK_MISMATCH`). A line that names a withdrawal line is refused on a return that names no withdrawal.

- **With a pick:** the line returns stock of one stock group the withdrawal removed.
  - The pick must be of that withdrawal line and must have removed something (`RETURN_LINK_MISMATCH`).
  - The lot (compared exactly, case included) and expiry are the pick's group's (`RETURN_LOT_MISMATCH`).
  - All returns of the pick together are at most what it removed (`RETURN_EXCEEDS_WITHDRAWN`).
- **Without a pick:** the line returns the withdrawal line's overdrawn part, the quantity taken beyond the recorded balance. All such returns of the line together are at most its overdrawn quantity, so a line that was not overdrawn takes none (`RETURN_EXCEEDS_WITHDRAWN`). Only the item's lot and expiry policies apply to its lot.
- **Caps count everything:** earlier returns and the other lines of the same return. The service checks them under the agency lock, and the database checks each line again as it is inserted, so two returns posted at once never exceed a cap.
- **The withdrawal never changes (AC-50(4)).** Its lines, picks, results, history and transaction stay as posted.

## Stock a transfer wrote off (MOV-8, issue #592)

When a two-stage transfer is closed short, what never arrived is written off as a transit shortfall, one per stock group (see [inventory-transfers.md](inventory-transfers.md#two-stage-transfers-mov-8)). Stock found later comes back as a return whose line names that shortfall.

- **Unlinked returns only.** A shortfall is named on a line of a return that names no withdrawal, and never together with a withdrawal line (`RETURN_LINK_MISMATCH`). A return may mix such lines with ordinary ones.
- **Seen first.** The shortfall must be one the user may see: its transfer needs *view stock* at both ends (IAZ-5). Otherwise it is `SHORTFALL_NOT_FOUND`.
- **Same group.** The line has the shortfall's item or variant (`RETURN_LINK_MISMATCH`) and its lot and expiry (`RETURN_LOT_MISMATCH`), and may come back into any location where the user may return stock.
- **Capped.** All returns of the shortfall together are at most what it wrote off (`RETURN_EXCEEDS_SHORTFALL`). The service checks this under the agency lock, and the database checks each line again with the shortfall row locked, so two returns posted at once never exceed it.
- **The transfer never changes.** Its shortfall, discrepancy and history stay as closed; the discrepancy is resolved on its own page.
- **The page.** The transfer page links "Return stock found later" to `/inventory/returns/new/?shortfall=<id>`, which proposes one line for the group at what is not yet returned, at the transfer's destination when the user may return stock there, with the source Other and an explanation naming the transfer.

## Posting

- **Permission:** *manage stock* at every line's location (IAZ-1). Others are denied.
- **Stock:** each line adds its quantity to its stock group, in base units. Returnable property is not returned here (`PROPERTY_RETURN_REQUIRED`): it comes back through its assignment (PROP-6, #613). Expired stock comes back only into a quarantine location (`STOCK_EXPIRED`, LOT-3).
- **Cost (CST-1, CST-2):** a return carries no cost; each line's cost layer is unknown, linked or not. A user with *financial manage* may give it a cost later with `COST_CORRECT` ([costs](inventory-costs.md)).
- **Replay (REC-4):** sending the command again with the same operation id returns the original result and changes nothing.
- **History (AUD-1):** the command writes one `inventory_return_event` (`POSTED`) with a snapshot of the return and its lines, and one audit event with the target `INVENTORY_RETURN`.

## Seeing a return (IAZ-1, IAZ-5)

A return is seen by those with *view stock* at one of its lines' locations; lines at other locations are left out. Others find it absent (404), not denied.

## Pages

- **Shell:** the inventory home links to Returns for users with *view stock* or *manage stock* somewhere or at the root.
- **`/inventory/returns/`** lists the returns the user may see, newest first.
- **`/inventory/returns/new/`** records a return. From a posted withdrawal's page (`?withdrawal=<id>`), the form starts from the withdrawal's destination and proposes one line per pick that removed stock, with its lot and expiry, plus one for any overdrawn part, each at the quantity still returnable. The user sets what actually came back; a proposed line left at 0 is skipped.
- **`/inventory/returns/<id>/`** shows a return and links to its withdrawal.
- **The withdrawal page** lists the withdrawal's returns.
- **View-as and offboarding:** the pages are readable; posting is a POST, which is refused there.

## Database rules (`return_rules`)

- **Tenant references:** every reference stays in the agency.
- **Only the command writes.** A return, its lines and its event are inserted only while an `INVENTORY_RETURN_POST` command naming the return is running; a raw insert outside it is refused. All three tables are append-only.
- **`inventory_return`:** its transaction is a `RETURN` of that command, recorded at the return's `posted_at` by its `posted_by`; a linked withdrawal is posted.
- **`inventory_return_line`:** equals its ledger line in the return's transaction (line number, item, variant, location, lot, expiry, quantities and unit), and the link and cap rules above.
- **`inventory_return_event`:** one `POSTED` event at sequence 1, bound to the live return and its lines.
- **`cya_ledger_txn_bi`** also accepts a `RETURN` transaction from an `INVENTORY_RETURN_POST` command when its id is the `transaction_id` in that command's response.
- **Audit:** `INVENTORY_RETURN` is added to the audit target check and guard.
- **Reversing:** `return_rules` refuses to reverse while returns, their lines or events, audit events with that target, or receipts of the command exist; restore a backup or rebuild the database instead.
