# Inventory ledger corrections

SPEC 10.9 LCR-1 to LCR-4, 10.8 MOV-12, 10.10 DSC-1 (SPEC 18.6.0); [issue #596](https://github.com/JustApu/CheckYourAmbulance/issues/596). Code: `cya/inventory/corrections.py`, `cya/inventory/transaction_views.py`, migrations `0056_ledger_corrections` and `0057_ledger_correction_rules`, and the restore steps in `holds.py` and `costs.py`.

## What a correction is

A posted transaction is never edited or deleted. A guided correction (`INVENTORY_CORRECT`) appends:

- a `CORRECTION` transaction whose lines take back some or all of chosen lines of the original. Each line names the line it reverses (`reverses_line`), is in the same stock group, has the opposite sign and the same counterpart. Over all corrections, what a line has taken back never exceeds the line;
- optionally a replacement, a new transaction of the original's type with the right values.

Both are posted at the original's effective instant, name it in `corrects`, and carry the correction's reason. For an incoming original (receipt, opening balance, return) the replacement posts first, so a correction that swaps 10 for 12 never dips below zero. Otherwise the reversal posts first.

A transfer's legs are taken back in pairs at the same quantity (`TRANSFER_LEGS_UNPAIRED`). A correction can itself be corrected, but only by reversal: it has no replacement (`REPLACEMENT_NOT_ALLOWED`).

Not corrected here (`NOT_CORRECTABLE`): two-stage transfer legs and transit shortfalls, which are fixed through their transfer, and property issues and returns, which are fixed through their assignment. The page links to that workflow instead.

## Permissions and refusals

A correction needs **adjust** at every location it touches, and a reason. When the original's effective instant is beyond the agency's [backdating window](inventory-backdating.md), it also needs **backdate beyond window** at each of those locations. The replacement also needs its own type's posting permission. The command refuses with:

| Reason | When |
|---|---|
| `STALE_REVISION` | Another correction was recorded since the page was read |
| `EXCEEDS_REMAINING` | A reversal is more than what is left of its line |
| `WOULD_GO_NEGATIVE` | Taking stock back would leave a group negative now or at any later instant (LCR-2) |
| `STOCK_HELD` | Taking stock back would take held stock (MOV-12) |
| `LOCATION_RETIRED` | Putting stock back into a retired location |

## Reversals that are impossible

When the stock to take back is gone (`WOULD_GO_NEGATIVE`), the page offers **Record for reconciliation**. `INVENTORY_CORRECTION_RECONCILE` opens a `REVERSAL_IMPOSSIBLE` [discrepancy](inventory-discrepancies.md) for the line's location and the quantity, with a summary naming the transaction. Nothing is posted.

## Holds

Taking back a disposition puts held units back on hold. A `RESTORED` hold event names the `DISPOSED` event it restores; restorations go to the most recently placed quantity holds first. A hold that has been released is not restored, and the correction reports it. Taking back that correction appends `UNRESTORED` events. The hold's outstanding quantity is placed − released − disposed − unrestored + restored. The database checks each restoration against the chain of reversals back to the disposition.

A reversal that removes stock never takes held stock.

## Costs

Cost layers follow the corrections when they are replayed. A reversal of an incoming line takes back the units its line brought, at their cost. A reversal of an outgoing line brings back what that line took, newest layer first. See [costs](inventory-costs.md).

## Page

`/inventory/transactions/<id>/` (`inventory-transaction`) shows a transaction to a user with view stock at every location it touched, otherwise it is absent. The page lists its lines, the corrections recorded against it and what it corrects, and offers the correction form to a user who may correct it. Receipt, return, transfer and withdrawal pages link their posted transaction here. The audit target is `LEDGER_CORRECTION`, the `CORRECTION` transaction.
