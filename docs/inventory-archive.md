# Inventory archive and legal holds

SPEC 10.12 IRP-5 and IRP-6; [issue #606](https://github.com/JustApu/CheckYourAmbulance/issues/606).

Records are kept indefinitely unless the agency sets a rule. Archiving moves and deletes nothing: it takes a finished record off the day-to-day lists. The record's page, reports and exports still show it, and a list with **Show archived** includes it.

Code:
- `cya/inventory/archive.py`: record types, eligibility, commands, the job and the list filter;
- `cya/inventory/archive_views.py` and `templates/inventory/archive.html`: the settings page at `/inventory/archive/`;
- `cya/inventory/management/commands/archive_inventory_records.py`: the daily job;
- migrations `0003_inventory_archive` and `0004_inventory_archive_rules`: `inventory_archive_rule`, `archive_event` and `legal_hold`, all append-only.

## What can be archived

| Record type | Finished when |
|---|---|
| Withdrawals, receipts, dispositions | posted or discarded |
| Transfers | posted, discarded, received or closed |
| Returns | always (a return is posted once) |
| Counts | cancelled, or finished with no CNT-4 work left |
| Discrepancies | resolved or dismissed |
| Property assignments | ended by the last return |
| Property incidents | resolved |
| Property audits | reconciled or cancelled |

Items, suppliers, locations and recipients are not archived; they keep their own deactivate and retire controls. Stock ledger history is never hidden.

A record with **open work** is refused: an open or investigating discrepancy that came from it, or, for a count, a current line not yet reconciled, an expected quantity that a backdated change has moved, or a recount request that no later count has satisfied.

## Rules, holds and restoring

All of these need **inventory settings** at the agency root, are refused under view-as, and are audited.

- A **rule** archives a type's records a number of calendar months (1 to 600) after they finished. An empty rule keeps them. Each change is a new revision.
- A **legal hold** covers one record or a whole record type and needs a reason, as does its release. A held record cannot be archived, by the job or by hand. A hold does not restore a record already archived.
- **Restore** puts a record back in the lists, with a reason. The job does not archive it again; **Archive a record now** does.

The record ID is the last part of the record's page address.

## The job

`cya-archive-inventory-records.timer` runs `for_agencies --all-agencies -- archive_inventory_records` daily, only in agencies with Inventory. Each record is archived by its own audited command under the agency lock, which checks eligibility and holds again. A run archives at most 200 records of each type (`--limit`) and reads at most five times that many candidates, starting at a point that moves every day, so records that stay blocked cannot keep others waiting. The rest wait for another run, so an interrupted or repeated run is safe. Held records and records with known open work are not candidates; a count whose expected quantity has moved or whose recount is outstanding is counted as `skipped`. There is no dry run: a record archived by mistake is restored from the settings page.

## Limits

- Assignments have no list that shows ended ones, so archiving one changes no list today.
- The settings page lists the 200 most recently archived records.
