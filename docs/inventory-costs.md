# Inventory acquisition costs

SPEC 10.7 CST-1 to CST-4, 10.6 CAT-8 (quoted prices) and IAZ-2; [issue #586](https://github.com/JustApu/CheckYourAmbulance/issues/586).

Code:
- `cya/inventory/costs.py`: layers, valuation and corrections;
- `cya/inventory/ledger.py`: cost entry and layer recording when posting;
- `cya/inventory/cost_views.py`: the stock value page;
- migrations `0015_costs` and `0016_cost_rules`.

## Entering a cost (CST-1)

A receipt or opening-balance line may carry `unit_cost`: the cost of one entered unit (the base unit or the line's packaging unit).
- **Unknown is not zero.** Leaving the cost out records it as unknown. A cost of `0` is a known cost.
- **What is stored:** the cost as entered and the cost per base unit (the entered cost divided by the unit's base quantity, kept to 10 places).
- **Valid values:** zero or more, below 1,000,000,000, with up to 4 decimal places, as text, an integer or a decimal. Anything else is refused with `INVALID_COST`.
- **Other transaction types:** a cost on any other line is refused with `COST_NOT_ALLOWED`. This covers withdrawals, dispositions, transfers and returns.
- **Permission:** entering a cost needs **financial manage** at the line's location (CST-3), in addition to the posting's own permission. A denial is audited.

## Cost layers (CST-2)

Posting creates the cost layers of each incoming line, in the same transaction:

| Incoming line | Layers |
|---|---|
| Receipt or opening balance | One layer, at the cost entered or unknown |
| Return | One layer of unknown cost: a return is not linked to its issue yet **[P]** (#593) |
| Transfer, at its destination | One layer for each layer it takes from the source, first in, first out. Each keeps its source layer's cost by pointing at it (MOV-7) |

**What a group still holds** is derived from the ledger, never stored:
- incoming lines are taken in ledger order;
- a transfer's picks are its layers;
- every other outgoing quantity (withdrawals, dispositions) leaves the oldest layers first.

A group's layers always add up to what entered it, so what remains equals its balance.

**Stock posted before costs were kept** has no layer. It counts as *unrecorded* stock of unknown cost, oldest in its group. Transferred, it arrives as an *unrecorded* layer, which a correction may then give a cost.

**Not here yet:** returnable assignments (PROP-5), linked returns, write-offs and permanent issue (CST-5) arrive with property (#613 onward), and take and return layers by the same rules.

## Corrections (CST-3, LCR-1)

`COST_CORRECT` changes the cost of a layer that carries its own cost: a receipt, opening balance, return or unrecorded layer. It:
- needs **financial manage** at that layer's location and a reason of up to 2,000 characters;
- is audited against the posting's `LEDGER_TRANSACTION` target;
- may record the cost as unknown again;
- appends a `cost_correction` row. The layer keeps the cost it was entered with, and its current cost is the latest correction.

A transferred layer takes its cost from its source, so a correction there is refused (`COST_LAYER_NOT_ORIGIN`). Correcting the origin changes the value wherever that stock went.

## Valuation (CST-3, CST-4)

`valuation(user)` values the stock groups at locations where the user has **financial view**; groups elsewhere are absent (IAZ-5).

A value gives:
- the known value and the quantity it covers;
- the quantity of unknown cost.

It is **complete** only when no quantity has an unknown cost.

**The page:** `/inventory/value/` shows the total and each group's layers, oldest first. It:
- never shows an incomplete value as complete;
- shows a correction form only where the user has financial manage;
- refuses a user with financial view nowhere, and audits the refusal as `VIEW_INVENTORY_VALUE`;
- is readable under view-as and while offboarding. Corrections are POSTs, which are refused there.

## Database rules (`0016_cost_rules`)

- **Tenant references:** every reference stays in the agency.
- **`cost_layer`:**
  - belongs to a posted incoming line of its own stock group;
  - its origin is the line's transaction type (transfer and unrecorded only on a transfer);
  - is numbered per line;
  - a line's layers never hold more than the line brought in;
  - a transfer layer's source has the same item, variant, lot and expiry, at the location the stock came from;
  - the origin determines which costs and sources a layer has (CHECK).
- **`cost_correction`:**
  - is attributed to its `COST_CORRECT` receipt;
  - is numbered per layer;
  - never corrects a transfer layer;
  - has a reason (CHECK).
- **Both tables:** append-only.

## Quoted supplier prices (CAT-8)

A catalog item's supplier link may carry **quoted prices**: a price per base unit with the date it was quoted. Code: `add_quoted_price` in `cya/inventory/suppliers.py`.
- **Storage:** a new quote is a new `catalog_supplier_quote` entry; earlier ones are kept (append-only, numbered per link).
- **Adding (`CATALOG_QUOTE_ADD`):**
  - needs **financial manage at the agency root**;
  - is audited against the item (`CATALOG_ITEM`) without the price;
  - refuses a price that is missing, negative or has more than 4 places (`INVALID_PRICE`), a date that is not a date (`INVALID_QUOTE_DATE`), and a date after the agency's today (`QUOTE_DATE_IN_FUTURE`).
- **Reading:** needs **financial view at the agency root**. Without it, the catalog item page shows no price and no sign of one.
- **History:** quotes are not catalog events, so the catalog history shows no price.
- **Not here yet:** catalog imports and exports (#605, #604) must apply the same rule when they are built.
- **Prices paid** are the receipt costs above (CST-1).

## Boundaries

- **Cost columns** in reports and exports (IRP-3) come with those features, which must apply the same financial view rule (CST-3).
- **The receiving page** (MOV-1, #587) will enter costs through `post_transaction`.
