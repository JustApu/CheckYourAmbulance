# Lot and expiration tracking

SPEC 10.7 LOT-1 to LOT-4 and STO-3; [issue #585](https://github.com/JustApu/CheckYourAmbulance/issues/585). Code:
- `cya/inventory/ledger.py`: rules at posting;
- `cya/inventory/stock.py`: usability and the stock view;
- `cya/inventory/stock_workspace.py` and `cya/inventory/stock_views.py`: the stock page.

## Policies (LOT-1)

Each inventory item has a lot policy and, separately, an expiry policy. Each policy is **not tracked**, **optional** or **required**. A variant may override either policy, and otherwise inherits it (CAT-2).

**Policies apply to stock entering Inventory:** receipts, [returns](inventory-returns.md) and opening balances, and count findings when counts arrive (#598).
- A required value must be given.
- A value that is not tracked must be left blank.
- An optional value may be blank, and blank stock forms its own group.

**Stock already held keeps the lot and expiry it entered with.** A withdrawal, transfer or disposal names that existing group, whatever the policies say now. So a policy may be changed at any time without stranding stock that is already on the shelves:
- a lot policy changed to *not tracked* still lets lot-numbered stock be used;
- a lot made *required* still lets lot-less stock be used.

The base unit, tracking mode and kind of an item with posted stock still cannot change (CAT-7, PROP-1).

## Groups (LOT-2)

Stock is grouped by item or variant, location, lot and expiration date (LED-3). Two lots or two dates are never merged. Lots are compared exactly, so `L1` and `l1` are different lots.

## Expiry (LOT-3)

Stock is usable through its expiration date, and expired from the next day. The day is the agency's, in its time zone (TIME-5). Stock without an expiration date never expires.

Expired stock is still physical stock and is still counted. What can happen to it:

| Action | Expired stock |
|---|---|
| Withdraw | Refused: `STOCK_EXPIRED` |
| Transfer to an ordinary location | Refused: `STOCK_EXPIRED` |
| Transfer to a quarantine location | Allowed, with manage stock at both locations (MOV-7) |
| Receive, return or enter as an opening balance | Only into a quarantine location |
| Dispose of | Allowed, with adjust and a reason (MOV-11) |
| Count | Arrives with counts (#598) |

## Quarantine (STO-3, LOT-3)

Stock in a quarantine location is never usable, and is never withdrawn (`LOCATION_QUARANTINED`). It leaves the location in one of two ways:
- **by disposition**;
- **by a transfer**, when the stock is not expired, made by a user with:
  - manage stock at both locations, and
  - adjust at the quarantine location.

  Without adjust there, the request is denied and the denial is audited.

Holds also keep stock from being usable and from leaving by routine issue (MOV-12). Item and lot holds cover their scope; a quantity hold covers exact groups and may be partial. See [holds](inventory-holds.md) and [recall](inventory-recall.md).

A location's kind is fixed when it is created. The posting reads the kind before it takes the agency lock, to know whether adjust is needed. It checks the kind again under the lock, and refuses the transfer if the kind no longer matches.

## Usable stock (LOT-4)

A stock group is **usable** unless it is in one of these states:
- **expired:** the agency's date is after its expiration date;
- **held:** an active item/lot hold covers its scope, or the held part of a quantity hold (MOV-12, #595);
- **in quarantine:** its location is a quarantine location;
- **in transit:** its location is an in-transit location (MOV-8, #592).

`stock.unusable_reasons` gives the reasons in a fixed order; a group with no reasons is usable.

`stock.usable_quantity(organization, item_id=…, variant_id=…)` is the agency's usable stock of one target, in base units. It counts groups that are not expired and are in ordinary locations. Thresholds (RPL-1, #600) and allocation (MOV-2, #588) use it, never total stock. Unlike the stock view, it is not filtered by user.

## The stock page

`/inventory/stock/` (`inventory-stock`) lists items, each once, under their category; `cya/inventory/stock_workspace.py` builds it (issue #792). An item opens to show its variants, and under each variant its stock groups: location, lot, expiration date, quantity, status, the thresholds of that location, and what the viewer may do there. An item without variants has no variant level.

- **Access:** the page needs *view stock* at one location or more (IAZ-1). A refused page is audited as `VIEW_INVENTORY_STOCK`.
- **What it shows:** only groups at locations where the user may view stock. Other locations are absent, not redacted, from the rows, totals, item count and location choices (IAZ-5). A location filter naming a location the user may not view is ignored.
- **Grouping:** by category (free text, with uncategorized items last) or by location, where an item is listed once at each location.
- **Filters:** search, category, location with the locations beneath it, availability, expiration, threshold status and quarantine. They combine, and stay in the address with the page number. Search covers the name, category, description, alternate names and lot. It covers the internal ID only for someone with catalog access (IAZ-2).
- **Items without stock:** *No stock* and *All items* list active catalog items with nothing at the locations the viewer may see. A threshold filter lists them too, because a threshold is most often short when nothing is left.
- **Totals:** *in stock* is everything physically there and *usable* leaves out expired, held, quarantined and in-transit stock. Both count only the groups that match the filters. Threshold states always compare all the usable stock they cover (RPL-1). An item has one base unit, so quantities of different units are never added.
- **Actions:** Issue, Assign (returnable items), Transfer, Receive more, Return, Dispose, Count, Hold, Label and Lot history, each only where the viewer has its permission at that location. Issue, Assign and Transfer are left out for stock that is not usable. An item without stock offers Receive. Stock whose item or variant reads the same as another catalog choice has no actions and says so, until a catalog manager adds a distinction (OQ-105). See [starting from the stock page](#starting-from-the-stock-page).
- **Size:** 50 items a page. An item lists its first 200 groups and says how many more its totals include. A page that would read more than 20,000 groups answers 400 and asks for a narrower filter, never a partial total.
- **Auditing:** reading stock is not audited, because it changes nothing.
- **View-as and offboarding:** the page is readable as the target user, and while the agency is offboarding.

### Starting from the stock page

An action opens the existing page for that work with the item, variant, location and, where it applies, the lot and stock group filled in (issue #796). Nothing is saved until the person submits, and the page and its command check everything again.

- **What is filled in:** `cya/inventory/stock_context.py` checks each value in the address against what the viewer may see. A value that does not hold is left empty, never replaced by another item or lot. *Receive more* leaves the lot empty, because what arrives may be another lot.
- **The chosen stock group:** Issue, Transfer and Dispose offer to take the whole line from it. Clearing the box, or changing the line's item or location, takes the usual suggestion instead (MOV-2). If the group no longer holds enough, the save is refused and the entry is kept.
- **Coming back:** `stock_return.js` keeps the stock page's filters, page, open items and scroll position in the browser tab. The pages an action opens, including the saved record and an error, link back to that place, where quantities are read again. Without scripts the pages work the same, without that link.
- **Submitting twice:** each form keeps its operation ID, so a repeated submission returns the first result.

## Failure behavior

- **Refused postings:** a refused posting changes nothing and returns its reason, such as `LOT_REQUIRED`, `EXPIRY_REQUIRED`, `LOT_NOT_TRACKED`, `EXPIRY_NOT_TRACKED`, `STOCK_EXPIRED` or `LOCATION_QUARANTINED`.
- **Unavailable data:** if the stock or permission data cannot be read, the page answers 503 with a message, and shows no partial list.

## Module boundaries

All of this belongs to Inventory (TEN-7). It covers what the ledger's posting rules and the stock view need. These belong to other issues:
- expiration warnings (EXW, #601);
- holds and recall ([holds](inventory-holds.md), [recall](inventory-recall.md));
- thresholds and replenishment suggestions ([thresholds](inventory-thresholds.md));
- allocation suggestions and physical picks (#588, [selection and allocation](inventory-selection.md));
- dispositions of stock, including expired, held and quarantined physical stock (#594, [dispositions](inventory-dispositions.md));
- counts (#598).

Vehicle checklist items and kit contents still record no lot number (STK-E).
