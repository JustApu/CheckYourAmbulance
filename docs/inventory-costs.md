# Inventory acquisition costs

SPEC 10.7 CST-1 to CST-4, 10.6 CAT-8 (quoted prices) and IAZ-2; [issue #586](https://github.com/JustApu/CheckYourAmbulance/issues/586).

Code:
- `cya/inventory/costs.py`: layers, valuation and corrections;
- `cya/inventory/ledger.py`: cost entry and layer recording when posting;
- `cya/inventory/cost_views.py`: the stock value page;
- migrations `0017_costs` and `0018_cost_rules`.

## Entering a cost (CST-1)

A receipt or opening-balance line may carry `unit_cost`: the cost of one entered unit (the base unit or the line's packaging unit).
- **Unknown is not zero.** Leaving the cost out records it as unknown. A cost of `0` is a known cost.
- **What is stored:** the cost as entered and the cost per base unit (the entered cost divided by the unit's base quantity, kept to 10 places).
- **Valid values:** zero or more, below 1,000,000,000, with up to 4 decimal places, as text, an integer or a decimal. Anything else is refused with `INVALID_COST`.
- **Other transaction types:** a cost on any other line is refused with `COST_NOT_ALLOWED`. This covers withdrawals, dispositions, transfers and returns.
- **Permission:** entering a cost needs **financial manage** at the line's location (CST-3), in addition to the posting's own permission. A denial is audited.

## Cost layers (CST-2)

Posting stores one **cost layer** for each receipt, opening-balance or return line, in the same transaction. A layer:
- covers the whole line;
- has the cost entered, or unknown;
- for a return, always has an unknown cost, also when the return is linked to its withdrawal ([returns](inventory-returns.md), #593): the withdrawal's layers are not traced back. A cost may be given later with `COST_CORRECT`. A returned layer is the newest of its group, so later withdrawals take it last.

**Opening balances** are "recorded like receipts" (MOV-10), so they take a cost the same way.

**Nothing else is stored.** Which layers each group holds, and which a withdrawal, disposition or transfer took, are derived by replaying the stock's ledger lines in effective order (`held`). The order is effective instant, then recording, then transaction and line.
- Every outgoing line takes its group's oldest layers first.
- A transfer's incoming end receives exactly what its outgoing end took, keeping each layer and its cost (MOV-7).
- A returnable quantity's assignment (`PROPERTY_ASSIGN`, #613) takes layers first in, first out like a withdrawal, but they stay **held by the assignment** instead of leaving the books. A permanent issue moves them, first taken first, from the assignment's outstanding layers to its issued layers (no ledger line, CST-5). A `PROPERTY_RETURN` brings back the assignment's own layers at their cost, outstanding first, like a transfer's incoming end: no new cost layer. `assignment_value` gives the outstanding and issued values; outstanding value is shown only with financial view at the assignment's source location (CST-3).
- A backdated posting (LCR-2) therefore also changes which layers later withdrawals and transfers took, just as it changes the balances. Example: a withdrawal backdated before a transfer takes the oldest layer, and the transfer then carried the next one.

**Stock posted before costs were kept** has no layer. It counts as *unrecorded* stock of unknown cost, in ledger order.

**Not here yet:** returnable assignments (PROP-5) and write-offs arrive with property (#613 onward), and follow the same replay. Individually tracked assets and their outstanding value are in [accountable property](inventory-property.md).

## Corrections (CST-3, LCR-1)

`COST_CORRECT` changes a layer's cost. It:
- needs **financial manage** at that layer's location (where the stock was received) and a reason of up to 2,000 characters;
- is audited against the posting's `LEDGER_TRANSACTION` target;
- may record the cost as unknown again;
- appends a `cost_correction` row. The layer keeps the cost it was entered with, and its current cost is the latest correction, wherever its stock went.

A guided ledger correction (#596) moves quantities rather than costs: when the layers are replayed, a reversal of an incoming line takes back the units that line brought, and a reversal of an outgoing line brings back what it took, newest layer first. See [ledger corrections](inventory-corrections.md).

## Valuation (CST-3, CST-4)

`valuation(user)` values the stock groups at locations where the user has **financial view**; groups elsewhere are absent (IAZ-5).

It reads the ledger lines, layers, current costs and assignments of many groups at once (up to about 500 groups in a read, never splitting a stock identity), then replays each identity with the same code as a single group. Nothing is cached between requests, so a posting or a cost correction shows on the next load (issue #897).

A value gives:
- the known value and the quantity it covers;
- the quantity of unknown cost.

It is **complete** only when no quantity has an unknown cost.

**The page:** `/inventory/value/` shows the total and each group's layers, oldest first. It:
- never shows an incomplete value as complete;
- shows a correction form only where the user has financial manage;
- refuses a user with financial view nowhere, and audits the refusal as `VIEW_INVENTORY_VALUE`;
- is readable under view-as and while offboarding. Corrections are POSTs, which are refused there.

## Database rules (`0018_cost_rules`)

- **Tenant references:** every reference stays in the agency.
- **`cost_layer`:**
  - is the whole of one posted receipt, opening-balance or return line of its own stock group;
  - its origin is that line's transaction type;
  - one per line (unique);
  - a known cost is not negative, and a return has none (CHECK).
- **`cost_correction`:**
  - is attributed to its `COST_CORRECT` receipt;
  - is numbered per layer;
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
- **Receiving** (MOV-1, #587) enters costs on draft receipt lines and records their layers when the receipt is posted, through the same posting core (`prepare_posting`); see [inventory-receiving.md](inventory-receiving.md).
- **Withdrawals** (MOV-6, #590) post through the same core in floor-at-zero mode and record any overdraw as a discrepancy; see [inventory-withdrawals.md](inventory-withdrawals.md).
- **Transfers** (MOV-7, #591) post through the same core as `TRANSFER` transactions, so each group's cost layers follow it to the destination in the ledger's replay; see [inventory-transfers.md](inventory-transfers.md).
