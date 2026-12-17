# Stock selection and allocation

SPEC 10.8 MOV-2, 10.7 LOT-3/LOT-4 and CST-2; [issue #588](https://github.com/JustApu/CheckYourAmbulance/issues/588). Code: `cya/inventory/allocation.py`.

## Boundary: a read-only selection service

`suggest` returns a proposed split, `choices` lists every group the user may physically choose instead, and `validate` checks the groups the user actually chose. None of them writes, locks or reserves stock (LED-5). There is no selection table, migration, command, audit target or route.

The caller (#590 withdrawal, #591 transfer, #594 disposition) stores the returned groups and base-unit quantities on its own draft/document lines. At posting it passes the common line fields to `ledger.prepare_posting`, which serializes the posting under the agency and stock-group locks and rechecks permission, usability and balances. The posted `ledger_line` rows are the durable record of the groups and quantities chosen. The caller's audit snapshot records `selection_mode=CONFIRMED|PHYSICAL_OVERRIDE` and the picks; the service computes the mode by comparing the unordered `(balance_id, quantity)` set with a fresh suggestion, so a caller cannot assert it.

All selection queries are tenant-scoped. The operation fixes the required permission (`withdraw`, `manage_stock` or `adjust`). Because `suggest`, `choices` and `validate` return balance ids, quantities, lots and expiries, all three also require `view_stock` at the source (IAZ-1, IAZ-5). An inaccessible source is not found, and a visible source without the operation permission is denied. A transfer still needs `manage_stock` at both ends; only the source read needs `view_stock` there.

## Interface

```python
def suggest(user, *, operation, item_id, location_id, quantity,
            variant_id=None, destination_location_id=None,
            effective_at=None) -> Selection

def validate(user, *, operation, item_id, location_id, quantity, picks,
             variant_id=None, destination_location_id=None,
             effective_at=None) -> Selection

def choices(user, *, operation, item_id, location_id,
            variant_id=None, destination_location_id=None,
            effective_at=None) -> list[Allocation]
```

`choices` returns every group at the source whose unusability reasons the operation and direction accept as a physical pick (the table under Ordering and usability), with its reasons, in the same order as a suggestion. For routine movement the offered quantity is the unheld part; for a disposition it is the whole physical group. A picker offers these; `validate` still decides (#591's transfer pages, LOT-3).

`operation` is `WITHDRAWAL`, `TRANSFER`, `TRANSFER_DISPATCH` or `DISPOSITION`. `TRANSFER_DISPATCH` is a two-stage transfer's dispatch (MOV-8, issue #592): the same usability rules and source permissions as `TRANSFER`, but its destination is checked only to be an active location of the agency, not in transit and not the source, with no permission there. `quantity` and pick quantities are base units; callers use the existing unit conversion before calling. `picks` is `[{"balance_id": ..., "quantity": ...}]`.

`Allocation` carries `balance_id`, `item_id`, `variant_id`, `location_id`, `lot`, `expiry`, `quantity` and `unusable_reasons`. `Allocation.as_ledger_line()` returns the common `prepare_posting` fields; each caller adds its own destination, reason or unit fields.

`Selection` carries `requested`, `lines`, `shortfall = requested - sum(line quantities)` and `physical_override`. A short suggestion is not an error by itself: #590 uses the shortfall in its MOV-6 overdraw path; #591 and #594 require a complete selection.

## Ordering and usability

- Suggestions include **usable stock only** (LOT-4): expired, held, quarantined and in-transit groups are omitted.
- Order is first expiring first, then first received first (MOV-2), split across groups. The oldest remaining stock comes from `costs.held`, which preserves receipt order through transfers; unrecorded stock falls back to its first positive ledger line. Ties use ledger order and then balance id, for determinism.
- Unknown-expiry groups are not classified as expiring (AC-48(4)). They are placed after dated stock and ordered FIFO among themselves. This placement is an explicit, reversible implementation assumption: MOV-2 says "first expiring first, then first received first" and AC-48(4) says unknown expiry is never classified as expiring, but neither literally states where unknown dates sit relative to all dated groups.

`validate` applies the same ordering to its fresh comparison suggestion, but physical picks use the operation's movement rules:

| Operation and direction | Physical picks accepted |
|---|---|
| `WITHDRAWAL` | Usable groups only, including a physical override. Expired, held, quarantined and in-transit stock is never issued. |
| `TRANSFER`, ordinary source to ordinary destination | Usable groups only. |
| `TRANSFER`, ordinary source to quarantine destination | Usable groups plus the LOT-3 expired-only exception. Held, quarantined and in-transit stock is excluded. |
| `TRANSFER`, quarantine source | Only a group whose only reason is `QUARANTINED`: not expired, held or in transit. Manage stock is required at both ends and **adjust at the quarantine source**. Expired stock leaves quarantine only by disposition; held stock is not transferred. |
| `DISPOSITION` | Usable groups and any non-transit unusable group, including `EXPIRED`, `HELD` and `QUARANTINED`, with **adjust at the source**. This is a physical-pick path; `suggest` stays usable-only. [Dispositions](inventory-dispositions.md) use it for their draft lines and require complete picks. |

A partly held group offers only its unheld quantity for routine movement; a full item/lot hold leaves no available quantity. In-transit and retired locations are not selectable. The ledger remains the final guard and rechecks these rules, including holds, under its locks.

`stock_hold` supplies the real held quantities (#595). `stock.unusable_reasons(..., held=True)` adds `HELD`, and selection consumes both the reason and the per-group available quantity; its tests keep the synthetic held seam and add real quantity holds.

## Failure behavior

Nothing is written, so a refusal leaves no selection, ledger, command or audit rows. Input failures include `INVALID_OPERATION`, `INVALID_QUANTITY`, `INVALID_PICKS`, `INVALID_DESTINATION`, `DESTINATION_REQUIRED`, `TRANSFER_SAME_LOCATION`, `CATALOG_ITEM_NOT_FOUND`, `CATALOG_VARIANT_NOT_FOUND`, `VARIANT_REQUIRED`, `LOCATION_NOT_FOUND`, `LOCATION_RETIRED`, `LOCATION_NOT_POSTABLE`, `STOCK_GROUP_NOT_FOUND`, `DUPLICATE_STOCK_GROUP`, `INSUFFICIENT_STOCK`, `SELECTION_EXCEEDS_REQUEST` and `TOO_MANY_STOCK_GROUPS`.

Unusable physical picks are refused with the ledger's matching reason where one exists: `STOCK_EXPIRED`, `STOCK_HELD`, `LOCATION_QUARANTINED` or `LOCATION_NOT_POSTABLE`. A user without `view_stock` at the source is treated as not able to see that location; a user with visibility but without the operation permission is denied.

A pick may be at most the group's current quantity and the picks together may not exceed the requested quantity. This is checked when the user chooses. Between selection and posting there is no reservation: a group may shrink or become unusable, in which case the posting is refused rather than silently reallocated. #590 applies MOV-6 overdraw to concurrent depletion; #591 and #594 refuse a short group. The ledger's `INSUFFICIENT_STOCK` and non-negative balance guards prevent two postings from allocating the same stock.

## Tests

`cya/inventory/tests/test_allocation.py` covers FEFO/FIFO and unknown expiry, variant/location scoping, splitting and shortfalls, ordered confirmation versus physical override, operation permissions and tenant isolation, malformed input and over-group picks, the movement matrix, usable and unusable disposition, no-write behavior, concurrent depletion, ledger/cost history, and transfer cost preservation. Test runs happen on the 24-CPU host, requested by exact commit through `@claude` on the PR.