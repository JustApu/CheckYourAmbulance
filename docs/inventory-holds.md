# Stock holds

SPEC 10.8 MOV-12, 10.7 LOT-3/LOT-4, 10.5 IAZ-1/IAZ-5; [issue #595](https://github.com/JustApu/CheckYourAmbulance/issues/595). Code: `cya/inventory/holds.py`, `cya/inventory/hold_views.py`, the hold migrations, and the shared usability checks in `stock.py`, `allocation.py` and `ledger.py`.

## What a hold covers

A hold has a reason and an agency or location scope. Location scope includes the location and its descendants, like grant paths. Item and lot holds apply to stock present at placement and stock that arrives later. A quantity hold is allocated once, at placement, to exact stock groups; later receipts never change it.

| Target | Match | Quantity covered |
|---|---|---|
| Item | The item, optionally one variant; no variant means every variant | Every matching group in scope |
| Lot | The item/variant and exact lot, every expiry date | Every matching group in scope |
| Quantity | The item/variant, optional exact lot and expiry, across the scope | The requested amount, split in first-expiry/first-received order over unheld stock groups. One immutable hold row is written per group, so a group can be partly held. |

Quantity placement is refused with `INSUFFICIENT_STOCK` unless the whole request can be covered by currently unheld stock. In-transit groups are not allocated. The allocation is deterministic and is not a reservation for a draft.

## Permissions and lifecycle

- Placement needs **adjust** at the scope: agency root for agency scope, or the location for location scope. Quantity allocation also needs **view_stock** at that scope because it reads stock groups.
- Release needs **adjust** at the hold's scope. A quantity row releases its full outstanding quantity; an item/lot hold releases the whole target.
- Disposing of held stock needs **adjust** at the stock location, through the existing [disposition](inventory-dispositions.md) path. A posted disposition consumes quantity holds in placement order and appends their `DISPOSED` events, reducing outstanding held quantity. Item/lot holds stay active for future matching stock until released; a disposition does not silently release them.
- Placement and release are audited commands with operation-id replay. `stock_hold` rows are immutable; `stock_hold_event` is append-only `PLACED`, `RELEASED`, `DISPOSED` history, plus `RESTORED` and `UNRESTORED` when a [ledger correction](inventory-corrections.md) takes back a disposition (#596). State is derived from events: an item/lot hold is active until released, and a quantity hold is active while its outstanding quantity is positive. A refused or replayed command writes no new hold.

## Effect on stock and movements

`stock.unusable_reasons(..., held=True)` adds `HELD` after `EXPIRED` and before the location reasons. `stock_groups`, `usable_quantity`, [thresholds](inventory-thresholds.md) and stock pages use the same hold state. A partly held group reports its held and unheld quantities rather than calling the whole group unusable.

Allocation suggests and accepts only the unheld part of a group for withdrawals and transfers, and still applies the expiry, quarantine and in-transit rules. Disposition keeps its physical-pick exception: usable, expired, held and quarantined stock may be disposed of with adjust, but never in-transit stock. Receipts, returns and inbound transfer legs are not blocked because their destination is held; the stock is held when read afterwards.

The ledger rechecks the held quantity under its locks for every `WITHDRAWAL` and `TRANSFER` source movement, so a hold placed after a draft was saved refuses the posting (`STOCK_HELD`) rather than allowing a bypass. A direct posting path that writes a `DISPOSITION` also records the quantity-hold disposals.

## Pages and visibility

- `/inventory/holds/` (`inventory-holds`): visible holds and their state.
- `/inventory/holds/new/` (`inventory-hold-new`): place an item, lot or quantity hold.
- `/inventory/holds/<id>/` (`inventory-hold`): target, current state and full event history, with release for a user who has adjust at the scope.
- `/inventory/recall/` (`inventory-recall`): read-only recall trace, described in [recall traceability](inventory-recall.md).

Agency holds are visible to a user with view stock anywhere. Location holds are visible where view stock reaches the location or its descendants. Quantity holds follow their stock group. A hold outside that visibility is absent, not redacted. Read failures answer 503 without a partial list. A successful read is not audited; denied section access is.

## Failure behavior

Refusals include `HOLD_REASON_REQUIRED`, `INVALID_HOLD_TARGET`, `INVALID_HOLD_SCOPE`, `CATALOG_ITEM_NOT_FOUND`, `CATALOG_VARIANT_NOT_FOUND`, `VARIANT_REQUIRED`, `ITEM_NOT_STOCKED`, `ITEM_IS_ASSET`, `INVALID_LOT`, `INVALID_EXPIRY`, `INVALID_QUANTITY`, `LOCATION_NOT_FOUND`, `LOCATION_RETIRED`, `INSUFFICIENT_STOCK`, `TOO_MANY_STOCK_GROUPS`, `HOLD_NOT_FOUND` and `HOLD_NOT_ACTIVE`. A missing permission is `CommandDenied` (403), not a refusal code. Cross-agency identifiers are not found.

The hold tables have tenant foreign keys, command-bound insert triggers and append-only update/delete guards. `stock_hold_event` also checks sequence, event command/actor/instant, placement quantity and that released plus disposed quantities never exceed the placed quantity. A `DISPOSED` event needs a running command (one with no audit row yet; every command writes its audit row last), so a completed receipt is never reused even at an equal timestamp, and a `DISPOSITION` ledger transaction of that command, recorded no earlier than the hold, and a command's `DISPOSED` quantities for a stock group never exceed what that transaction removed from the group, so a completed receipt cannot be reused to shrink a hold without moving stock. Hold quantities are signed 64-bit like stock balances, so any quantity `INVALID_QUANTITY` allows (at most 10^12) is stored. The rules migration refuses to reverse while hold rows, hold audit events or hold command receipts exist.

## Verification

`cya.inventory.tests.test_holds` covers item, lot, quantity and partial-group holds, agency/location scope, future stock, permissions (including a view-stock DENY on a descendant of the scope, whose balances are never allocated), tenant isolation, replay, invalid input, no overlapping allocations, direct-ledger revalidation, disposition consumption through the ledger and through a posted disposition with its audit snapshot, quantities above the 32-bit range, forged `DISPOSED` events, append-only inserts/updates, the reverse guard and pages. Host runs use `--parallel 1` without failfast for the changed test modules; CI then runs the full MariaDB 11.8 suite once.
