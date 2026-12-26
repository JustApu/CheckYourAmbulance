# Issuance policies and entitlements

What people should have, may have and lack ([issue #618](https://github.com/JustApu/CheckYourAmbulance/issues/618), SPEC 10.13 PROP-13, with PROP-6, IAZ-2, IAZ-5 and RPL-3). It covers returnable and individually tracked inventory items. **Nothing is issued, bought or recovered automatically**: every result is a suggestion, and assigning property stays its own command ([property assignments](inventory-assignments.md)).

## Setting it up

Both need *inventory settings* at the agency root.

- An **eligibility group** is a list of recipients. It has nothing to do with security roles. An inactive group has no effect. Who is in a group comes from the recipient directory, so seeing or changing it needs *directory* as well.
- An **issuance template** applies to one group, or to everyone: the agency's own people. An outside person or an organization is covered only through a group. Several may apply to one person. Each line names an item, or one of its variants, and is *required* (they should have it) or *optional* (they may have it), with:
  - a **quantity**: how many each person should or may have;
  - optionally a **replacement interval** in days: after it, an issue no longer counts against the quantity, so they may have a replacement;
  - optionally a **return policy**, which replaces the item's default for the people the template applies to.

A template lists an item once as a whole, or once for each of several variants. Two active templates, or groups, cannot share a name. Every save is a whole new version and the old ones stay; each change of a membership is kept too.

## Return policy

When property is assigned to a recipient, the default terms come from their templates if one gives that item a return policy, and otherwise from the item or its category. If two templates disagree, neither applies. The assignment records the policy that applied. Other terms still need a reason (PROP-6). Assignments to a vehicle, a location or an asset never use a template.

## For one person

Both need *property* at the agency root or any location.

- An **exception** to a template's line, with a reason and an optional last day: *allow more* (a number), *not needed* (a required line), or *replace early* (what they have when it is allowed, not the replacement). It ends after its last day or when someone ends it; both records stay.
- A **size preference** per item: a variant, or a size in words. The suggestion offers that variant, or the only active variant whose id or an attribute equals the size. Only property managers and the person themselves can see it (AC-52). The audit trail says that it changed, not what it is.

A person sets their own sizes at `/inventory/my-sizes/` without a grant, for the items their templates list.

## Pages

| Page | Shows | Needs |
|---|---|---|
| `/inventory/eligibility-groups/` | groups and versions; members with *directory* as well | inventory settings at the root |
| `/inventory/issuance-templates/` | templates, lines and versions | inventory settings at the root |
| `/inventory/entitlements/` | each active person's missing, replaceable, over-limit and waived lines | property somewhere |
| `/inventory/entitlements/<recipient>/` | one person's lines, suggestions, sizes and exceptions | property somewhere |
| `/inventory/my-sizes/` | your own sizes | a linked recipient record |

A refusal of the settings pages is audited as `MANAGE_ISSUANCE_POLICIES`.

**What is counted.** Only property at locations where the viewer may manage property (IAZ-5). Something another location issued reads as missing, and the pages say so without telling whether there is any. A returnable or permanent issue counts until it is returned.

**Suggestions.** For a returnable item the link fills in the assign form on the property page; for an individually tracked item it lists that item's assets. Nothing is saved until the form is sent.

**Replenishment.** `/inventory/replenishment/` shows what active people still need of required items beside the usable stock. It is separate from the threshold suggestions and changes none. It covers the whole agency, so it is shown only with both *property* and *view stock* at the root. Two templates that ask one person for the same thing count once, at the larger need. When no variant is chosen yet, the stock of all variants is shown.

## Data

`eligibility_group`, `eligibility_membership`, `issuance_template`, `issuance_template_line` and `issuance_exception` are append-only: database triggers accept a row only from its own running command and refuse every update and delete. `size_preference` holds the current value, and its person and item never change. See [data model and command contracts](data-model-contracts.md).

Commands: `ELIGIBILITY_GROUP_SET`, `ELIGIBILITY_MEMBER_SET`, `ISSUANCE_TEMPLATE_SET`, `ISSUANCE_EXCEPTION_GRANT`, `ISSUANCE_EXCEPTION_REVOKE` and `SIZE_PREFERENCE_SET`. Each is one transaction, is replayed for the same operation id, and changes nothing when it is refused. There is no job.
