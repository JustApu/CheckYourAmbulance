# Accountable property

SPEC 10.13 PROP-1 to PROP-3, 10.3 INVM-3, 10.7 CST-3 to CST-5, 10.4 STO-2 and 10.5 IAZ-2; [issue #611](https://github.com/JustApu/CheckYourAmbulance/issues/611). Shared asset identity and places follow SPEC 19.0.0 §11.7 and [issue #811](https://github.com/JustApu/CheckYourAmbulance/issues/811).

Code:
- `cya/inventory/property.py`: commands, the outstanding count and value, and access;
- `cya/inventory/property_views.py`: the property list and asset pages;
- migrations `0024_property` and `0025_property_rules`.

## Tracking modes (PROP-1, INVM-3)

A catalog inventory item is **consumable**, **returnable quantity** or **individually tracked** (its `tracking_mode`).
- **Consumable and returnable quantity** items are ledger stock. Assigning returnable quantities to recipients arrives with issue #613 part B.
- **Individually tracked** items are never ledger stock: the ledger refuses them with `ITEM_IS_ASSET`. Each unit is an **asset**.

**The mode is fixed** once the item, or one of its variants, has posted transactions or an asset (`catalog.has_posted_transactions`). An item with assets also cannot gain variants, because its units would then be held by a parent (CAT-2).

## The asset (PROP-2, PROP-3)

An asset records:
- an **asset id** (`asset_tag`): required and unique in the agency;
- its catalog **item** and, when the item has variants, its **variant**; neither changes later;
- an optional **serial number**, **make** and **model**;
- an optional **barcode**, unique among the agency's assets. It cannot be an active catalog barcode (in any GTIN form) or have the form of a printed label (CAT-9). A catalog barcode cannot be added that an asset already has;
- an optional **acquisition cost** (unknown when empty) and **acquisition date** (not in the future);
- a **condition**: one of the agency's condition values, or not recorded ([conditions and incidents](inventory-incidents.md), issue #617);
- a **status**;
- its **history**: one event per change, with the asset as the change left it.

The asset's identity is one shared record (PROP-3): Equipment maintenance attaches to this row and its place history, not to a copy. An equipment-only asset may have no catalog item or home location. Inventory's property lists and commands include only rows with both an item and home location. A user with *property manage* may add an equipment-only asset to Inventory by choosing those two associations and its condition. That association creates an `ADDED_TO_INVENTORY` event and leaves its identity, current place and place history unchanged.

When Inventory is off, Equipment maintenance may edit the identity and physical place of any asset, including one retired or written off by Inventory. Those commands leave status, custodian, responsible party, assignment and Inventory home unchanged. While Inventory is enabled, an asset in Inventory remains managed there, and a closed equipment-only asset cannot be edited or moved through Equipment maintenance. A retired equipment-only asset may still be restored through Equipment maintenance; a written-off asset cannot be restored there.

**Three things are separate** (PROP-2). Each has its own command and history event, and changing one leaves the others as they are:
- **where it is**: a storage location, vehicle, named place or not known (`PROPERTY_ASSET_MOVE`), recorded in the shared append-only place history. A vehicle place must be active when chosen. Inventory commands keep managing a record that is in Inventory;
- **its custodian**: the recipient who has it, or no one (`PROPERTY_ASSET_CUSTODY`);
- **its responsible party**: the recipient accountable for it, or no one (`PROPERTY_ASSET_RESPONSIBILITY`).

A newly chosen custodian or responsible party must be an active recipient. A recipient made inactive later keeps what they have (PROP-4).

**Home location.** Every Inventory asset belongs to one active storage location (not the in-transit place). The home location scopes the property grant wherever the asset is (IAZ-2), and the financial grants for its cost (CST-3). An equipment-only asset has no home location and is not visible to Inventory. `PROPERTY_ASSET_REHOME` changes an Inventory asset's home and needs property at both locations. A location that is the home of an asset, or holds an asset that is not retired or written off, cannot be retired (`LOCATION_HAS_PROPERTY`, STO-2).

**Attachment** (PROP-3). `PROPERTY_ASSET_ATTACH` attaches an asset to another asset, moves an attached asset to another parent, or detaches it. Attaching and moving are both recorded as `ATTACHED`. It needs property at both assets' home locations. A chain that would make an asset part of itself is refused with `ASSET_CYCLE`; the database refuses it again (`cya_property_asset_bu`). The chain includes open [assignments](inventory-assignments.md) to an asset (#613): an asset cannot be attached to an asset that holds it through any mix of attachments and such assignments. An asset cannot be attached to a retired or written-off asset (`PARENT_CLOSED`).

## Status and outstanding property (INVM-3, CST-5)

| Status | Outstanding | Set by |
|---|---|---|
| In service | Yes | `PROPERTY_ASSET_STATUS`; `EQUIPMENT_ASSET_STATUS` while the agency has no Inventory |
| Out of service | Yes | `PROPERTY_ASSET_STATUS`; `EQUIPMENT_ASSET_STATUS` while the agency has no Inventory |
| Permanently issued | No | A permanent [assignment](inventory-assignments.md) to a person (PROP-6, issue #613) |
| Retired | No | Resolving a [property incident](inventory-incidents.md) (PROP-12, issue #617) |
| Written off | No | Resolving a [property incident](inventory-incidents.md) (PROP-12, issue #617) |

- **Equipment maintenance** follows this status for the asset's scheduled checks and changes it only for an asset that is not in Inventory, or while the agency has no Inventory ([an asset in or out of service](maintenance.md#an-asset-in-or-out-of-service), issue #841). For an asset in Inventory, *property* at its home location is enough; *manage checks* is neither needed nor enough (SPEC EQC-14).
- **Outstanding** assets are counted as accountable and valued. Permanently issued, retired and written-off assets are not, though they keep their records and history.
- **Issuing permanently** is an [assignment](inventory-assignments.md) (issue #613). The status command neither sets nor clears it (`PERMANENT_ISSUE_VIA_ASSIGNMENT`); the assignment records the asset's status before the issue and restores it when the asset is returned or the assignment converted back. A permanently issued asset keeps a custodian: clearing it is refused (`CUSTODIAN_REQUIRED`). An asset issued permanently with the status command before #613 has no assignment and stays permanently issued (test data only).
- **Retiring and writing off** are refused here (`STATUS_NOT_AVAILABLE`); they are outcomes of [property incidents](inventory-incidents.md), and the database refuses them from the status command too.
- **A retired or written-off asset** changes no further, except its home location and cost (`ASSET_CLOSED`).

Assignments (issue #613) change custody and permanent issue through the asset's own history: a custody change or status change written by an assignment command is bound to that command's assignment event. The direct custody and responsibility commands stay as they are.

## Permissions and costs (IAZ-2, CST-3, CST-4)

- **Every command** needs **property** at the asset's home location. Re-homing needs it at both homes, and attaching at both assets' homes. A denial is audited.
- **Re-homing** may not give the user cost access to the asset that they lack at its current home: when they hold financial view or financial manage at the new home but not at the current one, it is refused (`REHOME_WOULD_SHOW_COST`).
- **Entering a cost** when adding an asset, and **correcting** it (`PROPERTY_ASSET_COST_CORRECT`), need **financial manage** at the home location. A correction needs a reason (LCR-1).
- **Reading a cost** needs **financial view** at the home location. Property alone shows no cost: the pages hide it, and neither the audit snapshot nor the event snapshot records it. The cost is kept in the event's own column, shown only with financial view; so is the reason given for a cost correction.
- **The outstanding value** counts only the assets whose cost the user may view. Unknown costs are not counted as zero: the value says how many assets have one, and is not shown as complete (CST-4).

## Pages

- **Property** (`/inventory/property/`): needs property somewhere; a user without it is refused, audited as `VIEW_INVENTORY_PROPERTY`. It lists the assets whose home location grants the user property (retired and written-off ones only when asked), searches them, shows the outstanding count and value, and adds an asset.
- **Find property** (`/inventory/property/search/`): who has an asset or item, and what someone has or had ([reports and search](inventory-reports.md#property-reports-and-search), PROP-14, issue #619).
- **An asset** (`/inventory/property/<asset id>/`): its record, attached assets, its open assignment with forms to assign, return and convert it ([assignments](inventory-assignments.md)), the forms for each change, and its history. An asset whose home location does not grant the user property reads as not found.

Both pages are readable under view-as and while an agency offboards. Their changes are POSTs, refused there.

## How the pages lead to each other

The Property workspace holds the routine pages. Eligibility groups, issuance templates, return and confirmation policies and conditions are under Administration (issues #789 and #795).

- **A person:** their directory record, what they have, what they should have and an open recovery are separate pages with separate permissions (IAZ-2). `cya/inventory/person_links.py` offers each from the others, and only those the viewer can open. A link to a page that would answer "not found" is never shown, because it would hint at property the viewer may not see (IAZ-5).
- **Find property:** each result links to its assignment, and to what its holder has while the assignment is open.
- **An assignment:** links to its asset, to what the holder has, and to a problem report while it is open.
- **The property page:** *Add an asset* and *Assign a quantity* are closed until used. The form opens again after an error, and when an entitlement fills it in.

## Failure behavior

Every change runs as one audited command under the agency row lock. It:
- checks the grants under the agency lock;
- refuses a stale revision (`STALE_REVISION`) and a change that changes nothing (`NO_CHANGE`);
- writes the event and then the asset in one transaction, or nothing.

A replayed operation id returns the first result and writes nothing more.

The database repeats the rules that do not depend on grants:
- every reference stays in the agency;
- the item is individually tracked, the variant belongs to the item, and the barcode is not the exact code of a catalog barcode;
- the asset tag and barcode are unique, and an attachment never forms a cycle;
- id, agency, item and variant never change, and the revision rises by one per change;
- an event records the asset as its command leaves it (its columns, and a snapshot of exactly its identity and descriptive fields with the revision), changes only what its kind of change changes (an attachment attaches, and a detachment detaches, as its command names), follows the previous event in sequence and an event the asset already took, and is never changed or deleted;
- an event comes from the matching command on the same asset, and a command writes at most one event of each kind (an assignment command may write a custody change and a status change of its asset, each bound to its assignment event; see [assignments](inventory-assignments.md));
- every change writes its event first, recording the asset as the change leaves it at the next revision, and the asset row may then change only to its latest event. A new asset needs the receipt of its create command. So a direct insert or update without its event is refused;
- assets are never deleted.

Refusal codes: `INVALID_ASSET`, `INVALID_ASSET_<FIELD>`, `INVALID_COST`, `INVALID_REASON`, `INVALID_REVISION`, `REASON_REQUIRED`, `ASSET_TAG_EXISTS`, `BARCODE_ASSIGNED`, `BARCODE_RESERVED`, `ITEM_NOT_FOUND`, `ITEM_NOT_INDIVIDUAL`, `ITEM_INACTIVE`, `VARIANT_NOT_FOUND`, `VARIANT_INACTIVE`, `VARIANT_REQUIRED`, `HOME_LOCATION_INVALID`, `LOCATION_INVALID`, `ACQUIRED_IN_FUTURE`, `RECIPIENT_NOT_FOUND`, `RECIPIENT_INACTIVE`, `CUSTODIAN_REQUIRED`, `ASSET_NOT_FOUND`, `ASSET_CLOSED`, `PARENT_CLOSED`, `ASSET_CYCLE`, `STATUS_NOT_AVAILABLE`, `PERMANENT_ISSUE_VIA_ASSIGNMENT`, `REHOME_WOULD_SHOW_COST`, `STALE_REVISION`, `NO_CHANGE`.

## Not here yet

- Assigning and returning returnable quantities (PROP-5): issue #613 part B. Assets are assigned in [assignments](inventory-assignments.md).
- Acknowledgment and possession verification: issue #614.
- Photos and documents on incidents: issue #617 part B.
- Issuance policies and entitlements: issue #618.
- Scanning an asset's barcode to open the asset: a later issue.

## Audits

Property is checked against what is found by [property audits](inventory-property-audits.md) (PROP-10, PROP-11, issue #616). The asset page lists its audit findings.
