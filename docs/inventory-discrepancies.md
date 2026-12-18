# Inventory discrepancies

SPEC 10.10 DSC-1 and DSC-2, and IAZ-2; [issue #589](https://github.com/JustApu/CheckYourAmbulance/issues/589).

Code:
- `cya/inventory/discrepancies.py`: rules and commands;
- `cya/inventory/discrepancy_views.py`: pages;
- migrations `0019_discrepancies` and `0020_discrepancy_rules`.

## What a discrepancy is

A discrepancy records a difference in stock to be looked into. Each kind comes from one source:

| Kind | Source | Opened by |
|---|---|---|
| `OVERDRAW` | More taken than the record held (MOV-6) | withdrawals, #590 |
| `TRANSFER_SHORT` | A short or failed transfer receipt (MOV-8) | two-stage transfers, #592 |
| `COUNT_DIFFERENCE` | A count difference (CNT-4) | counts, #598 and #599 |
| `REVERSAL_IMPOSSIBLE` | A reversal that could not be made (LCR-2) | corrections, #596 |
| `PROPERTY_FINDING` | A property finding (PROP-11) | [property audits](inventory-property-audits.md): finishing an audit opens one per finding that needs attention, at its home location (#616) |

**A discrepancy is not a deficiency (DSC-2).**
- It has no deadline, no due date and no escalation, and the pages show none.
- It never opens, changes or closes a problem (deficiency, section 8), and no problem changes it.

## Opening

`open_discrepancy(receipt, current, kind=…, location=…, summary=…, …)` is called by the command that finds the difference, inside that command's own transaction. So the difference and its discrepancy are recorded together, or not at all. The discrepancy's first event (`OPENED`) is attributed to that command's receipt. When the discrepancy names a source transaction, that transaction's command must be the one opening it; the database refuses any other.

A discrepancy names:
- its kind and location;
- optionally the item or variant, lot and expiration date it concerns;
- the size of the difference in base units, when it has one (always positive);
- a short summary;
- its source: a ledger transaction, or for `COUNT_DIFFERENCE` the count line whose reconciliation found it (`source_count_line`, #599); at most one.

These facts never change. There is no command to open a discrepancy by hand: every discrepancy has a source.

A caller passing a value that is not valid gets a `ValueError`, and nothing is recorded. Examples are an unknown kind, a quantity that is not positive, a missing or overlong summary, or a record from another agency.

## Working on a discrepancy

Each change is an audited command. Each one:
- needs **adjust** at the discrepancy's location (IAZ-2), and a denial is audited;
- holds the agency lock and checks the discrepancy's revision, so of two concurrent changes, one is refused with `STALE_REVISION`;
- appends an event that records the state after it.

| Command | What it does |
|---|---|
| `INVENTORY_DISCREPANCY_SET_STATUS` | Moves the status among *open*, *investigating*, *resolved* and *dismissed*. Dismissing needs a reason (`DISMISSAL_REASON_REQUIRED`), which becomes the dismissal reason. A reason may be given with any change. A resolved or dismissed discrepancy may be reopened when the closing turns out to be wrong; reopening clears the dismissal reason, and the history keeps it. |
| `INVENTORY_DISCREPANCY_ASSIGN` | Assigns the discrepancy to an active user of the agency, or to nobody. Assignment is optional. |
| `INVENTORY_DISCREPANCY_NOTE` | Adds a note of up to 2,000 characters. Notes are never edited. |
| `INVENTORY_DISCREPANCY_LINK_CORRECTION` | Links a posted ledger transaction that corrects the difference. The link records the relationship only, and changes no balance and no status. Only a transaction that corrects another (LCR-1, `corrects`; #596) or a count adjustment (#599) may be linked (`NOT_A_CORRECTION`), and the database checks it too. Count adjustments are linked by the adjustment itself. Issues that add other correcting postings, such as found transit stock (#592), extend this. A correction is linked once, and is never the source itself. A `PROPERTY_FINDING` discrepancy takes no correction (`NOT_LINKABLE`; it is reconciled through its audit, #616), and the database refuses that link too. |

## Viewing

- **The list:** `/inventory/discrepancies/` lists discrepancies at locations where the user has *view stock*. It shows open and investigating ones by default, with filters for closed and for all. A user with view stock nowhere is refused, and the refusal is audited as `VIEW_INVENTORY_DISCREPANCIES`.
- **Each discrepancy:** `/inventory/discrepancies/<id>/` shows its facts and history. One at a location the user may not view is not found (IAZ-5).
- **Forms:** the change forms appear only to a user with adjust there.
- **Auditing:** reading is not audited.
- **View-as and offboarding:** both pages are readable as the target user, and while the agency is offboarding. Changes are POSTs, which are refused there.

## Database rules (`0020_discrepancy_rules`)

- **Tenant references:** every reference stays in the agency. A variant belongs to its item.
- **Opening state:** a discrepancy opens *open*, unassigned and at revision 1.
- **Fixed facts:** these never change: agency, kind, location, item, variant, lot, expiry, quantity, summary, source and opening time.
- **Count sources (`0064_count_reconciliation_rules`, #599):** a discrepancy names a count line exactly when it is a `COUNT_DIFFERENCE`, never with a source transaction too; it is opened only by the running `INVENTORY_COUNT_RECONCILE` of that line's finished count, with the line's stock group, at the command's instant. `INVENTORY_COUNT_LINE_ADJUST` may write `CORRECTION_LINKED` only for its own `COUNT_ADJUSTMENT` of the discrepancy's line.
- **Revisions:** each update moves the revision by one.
- **Dismissal:** a dismissed discrepancy has a reason, and only a dismissed one has one (a CHECK).
- **Deletion:** discrepancies are never deleted.
- **Events:**
  - Each event is attributed to its command's receipt: `OPENED` to the source command (the source transaction's own command, when there is one), the others to their own command types.
  - Events are numbered from 1, and only the first is `OPENED`.
  - Each event records the header's status and assignee at that moment.
  - Events are append-only.
- **Audit target:** `INVENTORY_DISCREPANCY`.

## Module boundaries

All of this belongs to Inventory (TEN-7). Other issues add the sources (#590, #592, #596, #598, #599, #616), the dashboard widget (IRP-2, #603), notifications (IRP-1, #602) and reports (IRP-3, #604).
