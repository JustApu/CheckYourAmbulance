# Property audits

SPEC 10.13 PROP-10, PROP-11 and PROP-12, 10.5 IAZ-2 and IAZ-5, DSC-1, AC-52 (6); [issue #616](https://github.com/JustApu/CheckYourAmbulance/issues/616).

Code:
- `cya/inventory/property_audits.py`: the commands and the read side;
- `cya/inventory/property_audit_views.py` and `templates/inventory/property_audit*.html`: the pages;
- migrations `0065_property_audits` and `0066_property_audit_rules`.

A property audit checks the agency's [accountable property](inventory-property.md) against what people find. It records findings and opens [discrepancies](inventory-discrepancies.md) for the differences. It never reassigns, moves, returns or writes anything off (PROP-11): those changes go through the property's own pages, [assignments](inventory-assignments.md) and [incidents](inventory-incidents.md), and the audit's finding is then reconciled with a link to them.

Audits are kept apart from the rest of inventory:
- **Possession verification** (PROP-8, #614): a finding is never a recipient's confirmation, and an audit writes no assignment event.
- **Stock counts** ([counts](inventory-counts.md)): property is not countable stock.
- **Reminders** (#602): due and overdue are worked out when a page is read; nothing is sent here.

## Scope

Every audit and schedule has a **home location**: one location, or the whole agency. It covers the property whose home location is there or beneath it. At most one **narrowing** may be added:

| Narrowing | Covers |
| --- | --- |
| Category | Items in exactly that category |
| Physical location | Assets recorded at that location or beneath it, and quantities issued to it |
| Vehicle | Property on an open assignment to that vehicle, or to that vehicle name when the agency has no vehicle checks |
| Custodian | Assets held by that recipient, and quantities issued to them |
| Responsible party | Assets that recipient is responsible for |

Anything else is refused as `INVALID_SCOPE`.

## Permissions (IAZ-2, IAZ-5)

| Action | Needs |
| --- | --- |
| See an audit or schedule; open, finish or cancel an audit; set or stop a schedule | *property* at the scope's home location (at the agency root for the whole agency) |
| Record a finding | the above, and *property* at the finding's property's home location (`ASSET_NOT_VISIBLE` for an asset otherwise) |
| Reconcile a finding | *property* at the scope's home location and *adjust* at the finding's home location, as working its discrepancy needs |

Running an audit and settling what it finds are separate permissions on purpose (owner decision 2026-12-17). An agency that wants one role to do both grants that role *property* and *adjust* at the same locations, for example through a custom role (IAZ-3); an agency that wants a second person to settle findings grants *adjust* only to that role.

On an audit's page, each expected entry and finding is shown only where the viewer has *property* at its home location. An audit the viewer may not see is not found.

## Opening and what is expected

Opening an audit (`PROPERTY_AUDIT_OPEN`) takes a scope or a schedule. It captures the expected list once:
- each in-scope asset that is in service or out of service, with its recorded location, custodian, responsible party and open assignment;
- each open temporary or indefinite quantity assignment, with its outstanding quantity.

Permanently issued, retired and written-off property is not expected. A scope of more than 2,000 entries is refused (`AUDIT_SCOPE_TOO_LARGE`). The scope is applied in the database and each read stops one past the limit, so a large agency is refused without reading all of its property.

## Findings

Findings are recorded by any number of auditors together (`PROPERTY_AUDIT_RECORD`, up to 100 at a time); each finding keeps its auditor. An asset is found by its tag, barcode or serial number (in that order), or by id. A quantity assignment is chosen from the expected list or, when it is not on it, entered by its assignment ID; its finding gives the quantity found. A quantity assignment not on the list is *unexpected* only if it is still open, temporary or indefinite, with some outstanding (`ASSIGNMENT_NOT_OPEN` otherwise), and needs *property* at its home location as an expected one does. A finding may add where the property was found, who had it, whether it was damaged, a note, and, for an asset only, its condition.

A recorded condition is the asset's own `CONDITION_CHANGED` event of the same command (PROP-12), and changes the asset's current condition. The finding keeps that event. Recording the asset's current condition again writes no event.

A finding is never edited: a later one **replaces** it (`replaces_finding_id`), once. Recording a second finding for the same property without replacing is refused (`DUPLICATE_FINDING`).

The kind is worked out from the finding, first match wins:

| Kind | When |
| --- | --- |
| Unexpected | The property is not on the expected list |
| Damaged | Marked damaged |
| Wrong place or holder | Found at another location, with another recipient, or on another vehicle than recorded |
| Quantity short / over | Fewer or more than outstanding |
| Found as recorded | Otherwise |
| Missing | Written when the audit is finished, for each expected entry with no finding |

## Finishing, cancelling and reconciling

**Finishing** (`PROPERTY_AUDIT_FINISH`) writes the missing findings, then opens one `PROPERTY_FINDING` discrepancy for each current finding other than *found as recorded*, at its property's home location (DSC-1). The discrepancy's quantity is the shortfall or excess, the outstanding quantity of a missing assignment, or the counted quantity of an unexpected one. The audit becomes *finished, to reconcile*, or *reconciled* when nothing needs attention.

**Cancelling** (`PROPERTY_AUDIT_CANCEL`) needs a reason. The findings are kept and no discrepancy is opened.

**Reconciling** a finding (`PROPERTY_AUDIT_RECONCILE_FINDING`) records one outcome, once:
- *the record was right*;
- *records corrected*, linking the asset event, assignment event or incident of the same property that corrected them (`LINK_NOT_OF_ASSET` otherwise);
- *no action*, with a reason.

When every finding that needs attention is reconciled, the audit is *reconciled*. The discrepancies themselves are worked on the discrepancy pages, which show the discrepancy's own facts to anyone who may view it. The audit finding behind it (the audit, the finding's kind, its asset tag or assignment, and the counted and expected quantities) is an audit record, so it is shown, with a link to the audit, only to a viewer with property both at the finding's subject home and at the audit's scope home, as on the audit page (IAZ-2, IAZ-5). A property finding is reconciled here, never by linking a stock correction to its discrepancy (`NOT_LINKABLE`); the page offers no correction link for it.

## Schedules

A schedule (`PROPERTY_AUDIT_SCHEDULE_SET`) gives a scope a recurring audit: every 1 to 365 days, weeks or months, from a first due date. There is one schedule per scope; the database keys it by a stored hash of the scope (`scope_key`, unique per agency). Setting it again with its revision changes it; setting a stopped schedule's scope again restarts it. `PROPERTY_AUDIT_SCHEDULE_STOP` stops it; its audits are kept.

An audit opened from a schedule records the date it was due. The next due date is the first due date, then one interval after the last due date an audit satisfied (a month after the 31st ends on the month's last day). A schedule is *due* on that date and *overdue* after it; the audit list and the Inventory home page show the due ones.

## Database rules

`0066_property_audit_rules` makes these rules hold for direct writes too:
- an audit is inserted only by its open command, changes status only by finish, cancel and reconcile, keeps its scope, schedule, due date, title and opening, and is never deleted;
- expected entries are inserted only while the opening runs and match their asset or assignment;
- a finding is inserted only by a running record or finish command (missing findings only by finish) on an open audit, at its property's home location, naming its expected entry when there is one; it replaces only a current finding of the same property, and a recorded condition is that command's own asset event;
- a resolution is inserted only by its command, for a current finding that needs attention on a finished audit, linking only records of the same property;
- a `PROPERTY_FINDING` discrepancy is opened only by its audit's finish, at the finding's home location, and keeps its finding; no `CORRECTION_LINKED` event is ever written for it (`cya_inv_disc_evt_bi`);
- audit and schedule events, expected entries, findings and resolutions are append-only;
- reversing the migration is refused while any audit record exists.
