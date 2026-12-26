# Property assignments and return policies

SPEC 10.13 PROP-5 and PROP-6, 10.5 IAZ-2 and IAZ-5, 10.7 CST-2, CST-3 and CST-5; [issue #613](https://github.com/JustApu/CheckYourAmbulance/issues/613): part A, individually tracked assets; part B, returnable quantities.

Code:
- `cya/inventory/assignment.py`: commands, policy resolution and reads;
- `cya/inventory/assignment_views.py`: the assignment, My property, recipient property and return policy pages; assigning an asset is on the asset page, and a quantity on the property page (`property_views.py`);
- `cya/inventory/costs.py`: the layers a quantity assignment holds (`assignment_walk`, `assignment_layers`, `assignment_value`);
- migrations `0042_property_assignments`, `0043_property_assignment_rules`, `0044_property_quantity_assignments` and `0045_property_quantity_rules` (after main's `0041_document_creator_rules`, #684; the audit-target and ledger rewrites start from `0040_disposition_rules`, #594).

## Assignments (PROP-5)

An asset is assigned to exactly one of:
- a **person or organization** in the recipient directory (an active recipient), who becomes the asset's custodian;
- a **vehicle**: one of the agency's active vehicles when it has Ambulance checks, otherwise an ambulance name typed in (as for withdrawals, MOV-4);
- a **storage location** (an active one);
- **another asset**, not the asset itself and not retired or written off. The assignment may not make the asset part of itself (PROP-3, `ASSIGNMENT_CYCLE`): from the target asset, the assets that hold it, through attachments (PROP-3) and open assignments to an asset, in any mix, must not reach the assigned asset. A returned assignment no longer counts. The walk visits each asset once and is bounded by the agency's asset count; the database repeats it. Attaching an asset (PROP-3) follows the same rule: attaching it to an asset that holds it through attachments and open assignments is refused with `ASSET_CYCLE`, by the command and by `cya_property_asset_bu`.

An assignment is **temporary** (with an expected return date, not in the past), **indefinite** (returnable with no due date) or a **permanent issue** (only to a person). An asset has at most one open assignment; a second is refused (`ASSET_ALREADY_ASSIGNED`).

An assignment never changes where the asset is or who is accountable for it (PROP-2). It changes only:
- the **custodian**: assigning to a person makes them the custodian; a return clears the custodian only while that person still has the asset;
- the **status**, for a permanent issue (below).

| Command | Event | Needs |
|---|---|---|
| `assign` (`PROPERTY_ASSIGNMENT_ASSIGN`) | `ASSIGNED` | property at the asset's home, and at the other asset's home when assigning to an asset; the asset's revision |
| `return_assignment` (`PROPERTY_ASSIGNMENT_RETURN`) | `RETURNED` | property at the asset's home; the assignment's revision |
| `convert_assignment` (`PROPERTY_ASSIGNMENT_CONVERT`) | `CONVERTED` | the same, and a reason |
| `override_policy` (`PROPERTY_ASSIGNMENT_OVERRIDE`) | `POLICY_OVERRIDDEN` | the same, and a reason |

The assignment's revision is the sequence of its latest event. A returned assignment changes no further. A retired or written-off asset's assignment can still be returned; the asset then does not change.

## Returnable quantities (PROP-5, PROP-6, CST-2, CST-5)

An inventory item tracked as **returnable** is assigned by quantity: an item (and its variant, when it has variants), a quantity in base units and a **source location** (`assign` with `item_id`, `variant_id`, `quantity`, `location_id`; no asset and no revision). Any other item is refused with `ITEM_NOT_RETURNABLE`. An inactive item or variant is not assigned (`CATALOG_ITEM_INACTIVE`, CAT-1); a quantity assigned before it was deactivated can still be returned. The assignees, kinds, default policies and overrides are the asset's, and a permanent issue is again only to a person.

**Stock out.** Assigning takes usable stock only (LOT-4: not expired, not quarantined, not in transit) at the source, first expiring first, then first received first (MOV-2), and posts it out in one `PROPERTY_ASSIGN` ledger transaction whose every line names the assignment (`ledger_line.property_assignment_id`). There are no manual picks. When the source has too little stock the refusal is `INSUFFICIENT_STOCK`; when it has enough but not enough of it is usable, `STOCK_NOT_USABLE`; more groups than one transaction holds (`ledger.MAX_LINES`), `TOO_MANY_STOCK_GROUPS`. The read happens under the agency lock, so two assignments racing for the same stock cannot both take it (LED-4).

**What is outstanding.** Each event of a quantity records two numbers after it: the **outstanding** quantity (still to come back) and the **permanently issued** quantity. Assigned − returned − permanently issued is outstanding. The assignment's kind and expected return date are the terms of its outstanding part; once nothing is outstanding the kind is `PERMANENT`.

**Cost (CST-2).** The assignment keeps the cost layers it took: they leave the source's valuation and stay accountable to the assignment. Its **outstanding value** is the cost of the layers it still holds less what came back or was issued permanently. A permanent issue moves layers, first taken first, from outstanding to issued: the **issued value** no longer counts as outstanding (CST-5), and stays readable. Values are shown only with financial view at the source location (CST-3).

**Return.** `return_assignment` with `quantity` (default: all of it) and `location_id` (default: the source) brings stock back in one `PROPERTY_RETURN` transaction, partly or wholly, to the source or to any other location. The user needs property at both ends: the source and the location it comes back to. It brings back the **same layers at their cost**, like a transfer's incoming side: no new cost layer is created. Outstanding stock comes back first, then permanently issued stock (a voluntary return after a permanent issue is accepted). More than outstanding plus issued is `RETURN_EXCEEDS_OUTSTANDING`. Expired stock comes back only into a quarantine location (LOT-3). The assignment ends when nothing is outstanding or issued.

**Permanent issue.** `convert_assignment` with kind `PERMANENT` and `quantity` (default: all outstanding) issues that much permanently: a posted, audited document with no stock movement. `NOTHING_OUTSTANDING` when nothing is outstanding; `CONVERSION_EXCEEDS_QUANTITY` above it. Converting back (a returnable kind, `quantity` defaulting to all issued) makes issued stock outstanding again under the terms given; `NOT_A_CONVERSION` when nothing is issued. `override_policy` changes the terms of what is outstanding (`NOTHING_OUTSTANDING` when nothing is).

| Command | Needs |
|---|---|
| `assign` (quantity) | property at the source location, and at the other asset's home when assigning to an asset |
| `return_assignment` (quantity) | property at both the source location and the location it comes back to (the source by default); the assignment's revision |
| `convert_assignment`, `override_policy` (quantity) | property at the source location; the assignment's revision; a reason |

Write-off of a quantity is issue #617; it would end outstanding stock the same way a permanent issue does, as its own event.

## Permanent issue (PROP-6)

- Assigning permanently, or converting a returnable assignment to permanent, records the asset's status (in service or out of service) as the assignment's **prior status** and makes the asset permanently issued. A conversion needs the assigned person to be the asset's custodian (`CUSTODIAN_NOT_ASSIGNEE`).
- Returning a permanent issue, or converting it back to temporary or indefinite, restores exactly that prior status.
- The asset's own status command neither sets nor clears a permanent issue (`PERMANENT_ISSUE_VIA_ASSIGNMENT`).
- A permanently issued asset is not outstanding (INVM-3) and keeps its history.
- A conversion is only between returnable and permanent (`NOT_A_CONVERSION`); changing between temporary and indefinite is an override.

## Default return policies (PROP-6)

Owner decisions of 2026-12-16 and 2026-12-17:
- Catalog management **at the agency root** sets the default return policy of a **category** and of an **item** (`set_default_policy`, `PROPERTY_RETURN_POLICY_SET`). Only returnable or individually tracked inventory items have one (`ITEM_NOT_ASSIGNABLE`).
- For a recipient, an issuance template that gives the item a return policy replaces that default (PROP-13, issue #618; [issuance policies](inventory-property-entitlements.md#return-policy)).
- A category is matched on its **exact text** (case included). Renaming a category leaves its policy behind, and the policy page still lists it.
- An **item's policy wins** over its category's. Setting an item's policy to *no default* falls back to its category's.
- A policy is:
  - **a number of days** (1 to 3,650): the assignment is temporary, due that many days after the assignment's date in the agency's time zone;
  - **indefinite**: returnable with no due date;
  - **never returned**: assigning under it is a permanent issue (so to a person).
- Each change is a new version, with the scope's revision (`STALE_REVISION` when it moved on).

When assigning, leaving the kind empty takes the policy's terms; with no policy the kind is required (`KIND_REQUIRED`). Other terms than the policy's are an **override**: it is a property decision, recorded on the assignment with a reason (`OVERRIDE_REASON_REQUIRED`). An override later (`override_policy`) changes a returnable assignment's kind or expected return date, also with a reason. The assignment records the policy in force when it was made.

## Pages

- **The asset page** (`/inventory/property/<asset id>/`) shows the open assignment and forms to assign, return and convert it.
- **The property page** (`/inventory/property/`) lists the open quantity assignments taken from locations where the user has property, with their outstanding value where the user has financial view at the source, and a form to assign a quantity.
- **An assignment** (`/inventory/assignments/<assignment id>/`): its terms, its history, and forms to return, convert and override. It needs property at the asset's home, or at a quantity's source; another assignment reads as not found (IAZ-5). For a quantity it shows what is outstanding and permanently issued, their values with financial view at the source (CST-3), a return form with quantity and location (offered only to a viewer with property at the source, since the page needs it, and listing only locations where the viewer has property), and permanent issue forms. A person assignee links to what they have.
- **My property** (`/inventory/my-property/`): the open assignments, assets and quantities, to the recipient records linked to the signed-in user (`Recipient.user`). It needs no grant, shows nobody else's and shows no value. It also asks the user to [acknowledge or verify](inventory-property-confirmations.md) their property (issue #614).
- **What a recipient has** (`/inventory/recipients/<recipient id>/property/`): the open assignments to one recipient, assets and quantities, each with the asset ID or quantity, item, kind, expected return and a link to the assignment, and, with financial view, its outstanding value (an asset's acquisition cost, none once permanently issued; a quantity's outstanding layers) and their total. Only assignments whose asset's home or quantity's source grants the viewer property are listed (IAZ-5). A viewer who may see none of the recipient's open assignments (property nowhere, property only at other locations, or nothing open) gets "not found", so the page never reveals a recipient's name or existence; a recipient id that does not exist reads the same. The recipient page links here for a user with property somewhere.
- **Property recovery** (`/inventory/property-recoveries/`, issue #615): the checklist of what someone who is leaving must return, started from what a recipient has or by making them inactive ([property recovery](inventory-property-recovery.md)). A return or conversion here updates it.
- **Return policies** (`/inventory/return-policies/`): the categories of property items and the items, each with its policy and a form. It needs catalog at the agency root; a refusal is audited as `MANAGE_INVENTORY_RETURN_POLICIES`. It is linked from the Inventory page next to the catalog.

All are readable under view-as and while an agency offboards. Their changes are POSTs, refused there.

## Failure behavior

Every command runs as one audited command under the agency row lock and checks its grants again there. The audit target is `PROPERTY_ASSIGNMENT` or `PROPERTY_RETURN_POLICY`. A replayed operation id returns the first result and writes nothing more.

The database repeats the rules that do not depend on grants:
- an assignment row is written once, only while its assign command is running, for an in- or out-of-service asset at its home, never as a second open assignment of the asset, never to an asset that holds it through attachments and open assignments (a recursive walk that keeps each asset once), and never changed or deleted;
- its events come from the matching command, in sequence, start with `ASSIGNED`, carry the assignment's fixed record, follow the previous terms (a conversion moves between returnable and permanent, an override keeps a returnable assignment returnable), and stop at `RETURNED` (for a quantity, at the return of the last of it);
- a quantity assignment names a returnable inventory item (and a variant of it); its events carry the outstanding and issued quantities, which follow the previous event: `ASSIGNED` and `RETURNED` match the base quantity their command's `PROPERTY_ASSIGN` or `PROPERTY_RETURN` lines moved for the assignment, a return takes outstanding first, a `CONVERTED` event moves stock between outstanding and issued with no ledger transaction (to a person only), and an asset's events carry neither;
- a `PROPERTY_ASSIGN` or `PROPERTY_RETURN` transaction comes only from its assignment command (never `LEDGER_POST`), its lines name exactly one assignment, the one its command's response names, a quantity of the line's item and variant, and an assignment line leaves the assignment's source; no other transaction's line names an assignment;
- an asset event from an assignment command is bound to that command's assignment event: a custody change to or from the assignment's person, and a status change that issues permanently with the asset's status as the prior status or restores exactly that prior status;
- a return policy version comes from its command, is its scope's next revision, and is never changed;
- every reference stays in the agency.

Refusal codes: `ASSET_NOT_FOUND`, `ASSET_CLOSED`, `ASSET_ALREADY_ASSIGNED`, `ASSET_PERMANENTLY_ISSUED`, `STALE_REVISION`, `INVALID_REVISION`, `ASSIGNEE_REQUIRED`, `ASSIGNEE_INVALID`, `ASSIGNEE_ASSET_NOT_FOUND`, `ASSIGNEE_ASSET_CLOSED`, `ASSIGNMENT_CYCLE`, `RECIPIENT_NOT_FOUND`, `RECIPIENT_INACTIVE`, `VEHICLE_REQUIRED`, `VEHICLE_NOT_FOUND`, `VEHICLE_INACTIVE`, `VEHICLE_NOT_OFFERED`, `AMBULANCE_NAME_REQUIRED`, `INVALID_AMBULANCE_NAME`, `LOCATION_INVALID`, `INVALID_KIND`, `KIND_REQUIRED`, `EXPECTED_RETURN_REQUIRED`, `EXPECTED_RETURN_NOT_ALLOWED`, `INVALID_EXPECTED_RETURN`, `EXPECTED_RETURN_IN_PAST`, `OVERRIDE_REASON_REQUIRED`, `PERMANENT_NEEDS_RECIPIENT`, `CUSTODIAN_NOT_ASSIGNEE`, `REASON_REQUIRED`, `INVALID_REASON`, `ASSIGNMENT_NOT_FOUND`, `ASSIGNMENT_RETURNED`, `ASSIGNMENT_PERMANENT`, `NOT_A_CONVERSION`, `NOT_AN_OVERRIDE`, `NO_CHANGE`, `INVALID_SCOPE`, `INVALID_CATEGORY`, `ITEM_NOT_FOUND`, `ITEM_NOT_ASSIGNABLE`, `INVALID_RETURN_POLICY`, `INVALID_RETURN_DAYS`; for quantities also `INVALID_SUBJECT` (asset and quantity fields mixed), `INVALID_QUANTITY`, `CATALOG_ITEM_NOT_FOUND`, `CATALOG_VARIANT_NOT_FOUND`, `LOCATION_NOT_FOUND`, `ITEM_NOT_RETURNABLE`, `INSUFFICIENT_STOCK`, `STOCK_NOT_USABLE`, `TOO_MANY_STOCK_GROUPS`, `RETURN_EXCEEDS_OUTSTANDING`, `NOTHING_OUTSTANDING`, `CONVERSION_EXCEEDS_QUANTITY`, and the ledger's own refusals of the posting (an inactive item or location, a quarantined source, expired stock into an ordinary location).

## Not here yet

- Writing off an assigned quantity: issue #617.
- Recovery on separation: issue #615.
