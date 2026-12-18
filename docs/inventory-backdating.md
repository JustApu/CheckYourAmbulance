# Inventory backdating window

SPEC 10.9 LCR-3 and LCR-4, OQ-99; [issue #597](https://github.com/JustApu/CheckYourAmbulance/issues/597). Code: `cya/inventory/backdating.py`, `cya/inventory/backdating_views.py`, the effective-instant checks in `cya/inventory/ledger.py` and `cya/inventory/corrections.py`, and migrations `0067_backdating_window` and `0068_backdating_window_rules`.

## The window

An agency sets how far before its recorded instant a ledger posting may be effective. The window is a whole number of hours from 0 to 720 (30 days). The SPEC sets only that the window may be zero and that the agency configures it; the unit and the ceiling are this implementation's choice, enforced by the command and by a database check.

Each change appends a revision to `inventory_backdating_window`, written by the audited `INVENTORY_BACKDATING_WINDOW_SET` command. A revision is in force from its own recorded instant: a posting or correction uses the newest revision recorded at or before its own recorded instant, checked when it is recorded, so a host clock that went back never applies a revision before it was set. An agency with no revision in force has a window of 0, so nothing is backdated without the override (OQ-99). Rows are never updated or deleted.

Changing the window needs **inventory settings** at the agency root. The command takes the revision the page read, so a lost update is refused, and replays by operation id. It refuses with:

| Reason | When |
|---|---|
| `INVALID_WINDOW` | The hours are not a whole number from 0 to 720 |
| `INVALID_REVISION` | The revision is not a whole number from 0 |
| `STALE_REVISION` | Someone else changed the window since the page was read |
| `NO_CHANGE` | The hours equal the window in force (0 when none was ever set) |

The audit target is `INVENTORY_BACKDATING_WINDOW`; its snapshots carry `window_hours` and `revision`.

## The rule

A posting is effective at its recorded instant unless an effective instant is given.

- A given instant later than the recorded one is refused (`EFFECTIVE_AT_IN_FUTURE`).
- An instant no earlier than the recorded instant less the window is **within** the window. The posting needs only its own permissions, and no reason. The edge itself is within.
- An earlier instant is **beyond** the window. The posting needs **backdate beyond window** at every location it affects and a reason (LCR-3, IAZ-2); without the reason it is refused with `BACKDATING_REASON_REQUIRED`, and without the permission it is denied. With a window of 0, every instant before the recorded one is beyond it.

The locations a posting affects are its lines' locations and destinations. A two-stage transfer's in-transit location is never one of them; its authority location is. Two-stage transfer legs and property postings are effective now in this part of the work.

The recorded instant exists only once the command's receipt is written, after the posting is built. So the window, the reason and the *backdate beyond window* permission are judged once, in `apply`, against the receipt's recorded instant, under the agency lock. The posting's other permissions are checked when it is built. No build-time clock reading is used for the window: if the clock steps back between build and receipt, the rule at the recorded instant may be looser or stricter than the one the build would have read. The posting's audit snapshot records the window in force at its recorded instant and whether it was beyond it (`backdating`). Corrections follow the same rule.

## Corrections

A correction is posted at the original's effective instant ([ledger corrections](inventory-corrections.md)). It follows the same rule: it needs **adjust** at every location it touches, and **backdate beyond window** there as well only when the original's instant is beyond the window. The command checks the locations the correction actually touches. So the transaction page still offers the form when the user holds the override at some of the transaction's locations, and says to correct only lines there; it withholds the form, with an explanation, when the user holds it at none.

## What backdating cannot do

LCR-4 holds wherever postings are made:

- balances are checked at the effective instant and every later one, so a backdated withdrawal that would leave a later posting short is refused and never floored at zero (LCR-2);
- costs are replayed in effective order ([costs](inventory-costs.md));
- a backdated posting creates or satisfies no inspection or obligation and sends no notification for the past instant;
- thresholds and other alerts read the current state when they are computed ([thresholds](inventory-thresholds.md)).

A count already reconciled whose expected quantity a backdated posting or correction changes is marked for review (CNT-4). Count reconciliation ([issue #599](https://github.com/JustApu/CheckYourAmbulance/issues/599)) derives that mark on read: a line **needs review** when its expected quantity, recomputed from the ledger at its `counted_at`, differs from its latest run's, and it cannot be adjusted until it is reconciled again (see [Reconciliation](inventory-counts.md#reconciliation-cnt-4)). Backdating stores nothing for it.

## Page

`/inventory/backdating/` (`inventory-backdating`) shows the window in force and its history (who changed it, the standard and custom roles they held then, when, to what, and the operation id; custom roles keep the names they had then), and lets a user with inventory settings at the agency root change it. Others are denied. The Inventory home links to it beside the other agency inventory settings.
