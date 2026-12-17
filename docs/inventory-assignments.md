# Property assignments and return policies

SPEC 10.13 PROP-5 and PROP-6, 10.5 IAZ-2 and IAZ-5; [issue #613](https://github.com/JustApu/CheckYourAmbulance/issues/613), part A: individually tracked assets. Returnable quantities are part B.

Code:
- `cya/inventory/assignment.py`: commands, policy resolution and reads;
- `cya/inventory/assignment_views.py`: the assignment, My property and return policy pages; assigning is on the asset page (`property_views.py`);
- migrations `0037_property_assignments` and `0038_property_assignment_rules` (placeholders, renumbered at the final rebase).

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

## Permanent issue (PROP-6)

- Assigning permanently, or converting a returnable assignment to permanent, records the asset's status (in service or out of service) as the assignment's **prior status** and makes the asset permanently issued. A conversion needs the assigned person to be the asset's custodian (`CUSTODIAN_NOT_ASSIGNEE`).
- Returning a permanent issue, or converting it back to temporary or indefinite, restores exactly that prior status.
- The asset's own status command neither sets nor clears a permanent issue (`PERMANENT_ISSUE_VIA_ASSIGNMENT`).
- A permanently issued asset is not outstanding (INVM-3) and keeps its history.
- A conversion is only between returnable and permanent (`NOT_A_CONVERSION`); changing between temporary and indefinite is an override.

## Default return policies (PROP-6)

Owner decisions of 2026-12-16 and 2026-12-17:
- Catalog management **at the agency root** sets the default return policy of a **category** and of an **item** (`set_default_policy`, `PROPERTY_RETURN_POLICY_SET`). Only returnable or individually tracked inventory items have one (`ITEM_NOT_ASSIGNABLE`).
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
- **An assignment** (`/inventory/assignments/<assignment id>/`): its terms, its history, and forms to return, convert and override. It needs property at the asset's home; another assignment reads as not found (IAZ-5).
- **My property** (`/inventory/my-property/`): the open assignments to the recipient records linked to the signed-in user (`Recipient.user`). It needs no grant and shows nobody else's.
- **Return policies** (`/inventory/return-policies/`): the categories of property items and the items, each with its policy and a form. It needs catalog at the agency root; a refusal is audited as `MANAGE_INVENTORY_RETURN_POLICIES`. It is linked from the Inventory page next to the catalog.

All are readable under view-as and while an agency offboards. Their changes are POSTs, refused there.

## Failure behavior

Every command runs as one audited command under the agency row lock and checks its grants again there. The audit target is `PROPERTY_ASSIGNMENT` or `PROPERTY_RETURN_POLICY`. A replayed operation id returns the first result and writes nothing more.

The database repeats the rules that do not depend on grants:
- an assignment row is written once, only while its assign command is running, for an in- or out-of-service asset at its home, never as a second open assignment of the asset, never to an asset that holds it through attachments and open assignments (a recursive walk that keeps each asset once), and never changed or deleted;
- its events come from the matching command, in sequence, start with `ASSIGNED`, carry the assignment's fixed record, follow the previous terms (a conversion moves between returnable and permanent, an override keeps a returnable assignment returnable), and stop at `RETURNED`;
- an asset event from an assignment command is bound to that command's assignment event: a custody change to or from the assignment's person, and a status change that issues permanently with the asset's status as the prior status or restores exactly that prior status;
- a return policy version comes from its command, is its scope's next revision, and is never changed;
- every reference stays in the agency.

Refusal codes: `ASSET_NOT_FOUND`, `ASSET_CLOSED`, `ASSET_ALREADY_ASSIGNED`, `ASSET_PERMANENTLY_ISSUED`, `STALE_REVISION`, `INVALID_REVISION`, `ASSIGNEE_REQUIRED`, `ASSIGNEE_INVALID`, `ASSIGNEE_ASSET_NOT_FOUND`, `ASSIGNEE_ASSET_CLOSED`, `ASSIGNMENT_CYCLE`, `RECIPIENT_NOT_FOUND`, `RECIPIENT_INACTIVE`, `VEHICLE_REQUIRED`, `VEHICLE_NOT_FOUND`, `VEHICLE_INACTIVE`, `VEHICLE_NOT_OFFERED`, `AMBULANCE_NAME_REQUIRED`, `INVALID_AMBULANCE_NAME`, `LOCATION_INVALID`, `INVALID_KIND`, `KIND_REQUIRED`, `EXPECTED_RETURN_REQUIRED`, `EXPECTED_RETURN_NOT_ALLOWED`, `INVALID_EXPECTED_RETURN`, `EXPECTED_RETURN_IN_PAST`, `OVERRIDE_REASON_REQUIRED`, `PERMANENT_NEEDS_RECIPIENT`, `CUSTODIAN_NOT_ASSIGNEE`, `REASON_REQUIRED`, `INVALID_REASON`, `ASSIGNMENT_NOT_FOUND`, `ASSIGNMENT_RETURNED`, `ASSIGNMENT_PERMANENT`, `NOT_A_CONVERSION`, `NOT_AN_OVERRIDE`, `NO_CHANGE`, `INVALID_SCOPE`, `INVALID_CATEGORY`, `ITEM_NOT_FOUND`, `ITEM_NOT_ASSIGNABLE`, `INVALID_RETURN_POLICY`, `INVALID_RETURN_DAYS`.

## Not here yet

- Returnable quantities: assigning them out of stock, returning, writing off and permanently issuing them (#613 part B, with the reserved `quantity` column).
- Acknowledgment and possession verification: issue #614.
- Recovery on separation: issue #615.
