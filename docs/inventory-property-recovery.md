# Personnel separation and property recovery

SPEC 10.13 PROP-9, with PROP-5, PROP-6 and 10.5 IAZ-2 and IAZ-5; [issue #615](https://github.com/JustApu/CheckYourAmbulance/issues/615). Assignments themselves are in [property assignments](inventory-assignments.md).

Code:
- `cya/inventory/recovery.py`: the checklist, its commands and the two hooks;
- `cya/inventory/recovery_views.py`: the list and a recovery's page;
- migrations: the `property_recovery` pair (tables, then database rules).

## What a recovery is

A recovery is the checklist of the returnable property a recipient still has when they leave. It starts in one of two ways:

- **By itself**, when a recipient with something outstanding is made inactive (`RECIPIENT_SET_ACTIVE`), in the same transaction. Whoever does that needs only the recipient directory permission they already needed. Nothing outstanding means no recovery.
- **By staff** (`PROPERTY_RECOVERY_START`), for someone who is leaving, with an optional date, or for an inactive recipient who has none open.

A recipient has at most one open. One that was open for someone leaving goes on when they are made inactive.

Making a *user account* inactive does not start one: only the recipient record says who holds property.

## Lines

A line is one assignment, an asset or a returnable quantity, with its own append-only steps in `property_recovery_item`. Each step keeps what is outstanding after it (an asset counts as 1):

| Step | Written by | Meaning |
|---|---|---|
| `LISTED` | The start, or an assign or convert command while it is open | Something must come back. Property that is outstanding again needs a new decision. |
| `RECOVERED` | The return command | Returned, in whole or in part |
| `REMOVED` | The convert command | Permanently issued, so no longer to be returned (PROP-6) |
| `EXCEPTION` | `record_exception` | What was decided about property that is not coming back now, and why |

Permanently issued property is never listed. Property is returned on the assignment's page, as always; the line follows in the same transaction, so the checklist cannot disagree with the assignment.

An exception is *still owed*, *lost*, *agreed that they keep it* or *other*, with a reason. It may be recorded again when the decision changes, and the earlier ones stay. **It is only a record.** It does not return, permanently issue, retire or write off anything and posts nothing to the ledger: those stay their own commands, with their own permissions. Property is never released or written off by a recovery.

## Ending

- `finish_recovery` needs every line settled: nothing outstanding, or an exception (`LINES_OUTSTANDING`).
- `cancel_recovery` is for someone who is staying after all, with a reason. An inactive recipient's recovery cannot be cancelled (`RECIPIENT_INACTIVE`).

An ended recovery never changes. Property returned later is an ordinary return; it is in the assignment's history, not the old checklist.

## Who may do what

Every action needs *property* at the asset's home or the quantity's source location (IAZ-2):

| Action | Needs *property* for |
|---|---|
| See a line, record an exception | That line |
| See a recovery, start one | At least one line, or one outstanding assignment |
| Finish or cancel | Every line; otherwise it is denied and audited |

A recovery with no line the viewer may manage reads as not found. The pages always say that they show only the viewer's own locations, and do not say whether there is more (IAZ-5).

## Database rules

Both tables are append-only, and each row is written only by its own running command. The database also checks that:

- a recipient has one open recovery, which ends once;
- the cause agrees with whether the recipient is active;
- a line belongs to the recovery's recipient, and the recovery is open;
- what a line says is outstanding is what the assignment's latest event says, and each step moves it the right way;
- a recovery is finished only when every line is settled.

The migrations can be reversed only while both tables are empty.
