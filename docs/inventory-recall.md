# Recall traceability

SPEC 10.8 MOV-12 and AC-50(6); [issue #595](https://github.com/JustApu/CheckYourAmbulance/issues/595). Code: `cya/inventory/recall.py` and `cya/inventory/recall_views.py`.

## What the trace is

A recall trace is a read of **posted ledger history** for an exact item and lot, optionally narrowed to one variant or expiry. It lists:

- **Issues:** withdrawals to their MOV-4 destination, using the destination text written on the ledger transaction at posting time.
- **Transfers:** one row per paired out/in legs, with the historical source and destination locations and quantity.
- **Two-stage transfers** (MOV-8, [issue #592](https://github.com/JustApu/CheckYourAmbulance/issues/592)): the dispatch (source into the transfer's own in-transit location, shown as going to the destination), each receipt from transit at the destination, and a close-short write-off (`TRANSIT_SHORTFALL`) with the quantity that never arrived and the close reason. A later MOV-9 return of stock found afterwards is not a recall event and does not change these rows.
- **Disposals:** the stock location, quantity and immutable ledger reason.

It does not include drafts, unsealed ledger lines, current balances or estimates of what is somewhere now. A consumable issued to a destination leaves Inventory at its effective instant (LED-6/INVM-3). The page therefore says: “This is historical posted Inventory movement only … it does not show or estimate current vehicle contents.” It never subtracts later returns to claim a vehicle's on-hand stock.

## Visibility and failure behavior

The page needs **view_stock** at one location or more (or at the agency root). Results are tenant-scoped and omit locations the viewer cannot see. A transfer is shown only when both its source and destination are visible, so a hidden endpoint's name is never exposed. A two-stage transfer's in-transit location has no parent, so its legs and write-off are read through the transfer's actual endpoints (IAZ-5): view stock at both shows them, and either end hidden shows none of them. There is no cost data. A transfer's pair must have equal opposite quantities; an incomplete pair is omitted rather than guessed.

The trace is bounded to 2,000 movements and says when more exist. A malformed or foreign item/variant/expiry simply returns no rows, not an existence oracle. Successful reads are not audited, and a read failure answers 503 with no partial list.

## Page and verification

`/inventory/recall/` (`inventory-recall`) has an item/variant/lot/expiry form and the historical results table. It is registered as an Inventory route and as a read-only view-as/offboarding page.

`cya.inventory.tests.test_recall` covers ledger-only issues, transfers and disposals, exact lot/case matching, the both-endpoints rule, two-stage dispatch/receipt/close-short legs for both-end, source-only and destination-only viewers, immutable destination text, access denial and the historical-vehicle wording. Host runs use the serial pre-ready process; CI runs the full suite.
