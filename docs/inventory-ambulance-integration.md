# Inventory and Ambulance checks together

Some features join the two modules. They exist only while an agency has both Inventory and Ambulance checks, and each module works fully without them (SPEC 10.16 INT-1 to INT-4, §3.3a, TEN-7; issue #610).

This document covers issue #610: the module gate, the mapping of inspection items to catalog items (part 1), and the restocking panel on a problem with the linked withdrawal (part 2, INT-3, INT-4).

## Module boundaries (INT-1, §3.3a, TEN-7)

- **The mark.** `cya/routing/modules.py` has a mark `BOTH` (`inventory+vehicle_checks`) next to the module marks. It is not a module of its own: no agency subscribes to it, and provisioning does not offer it (`SUBSCRIBABLE_MODULES`). An agency has it while it has every module in `COMBINED[BOTH]`, Inventory and Ambulance checks.
- **One rule for every layer.** `has_module(modules, mark)` decides whether a set of modules provides a mark, and `module_is_subscribed`, `available` and the live-update socket check all use it. So `BOTH` is enforced wherever a module is:
  - **Routes** in `BOTH_ROUTES` answer 404 without both modules, as an unknown page does. `ModuleMiddleware` refuses them, and `require_module(BOTH)` on the view refuses them as well.
  - **Actions** in `BOTH_ACTIONS` are denied before roles are considered (`policy.permitted`, through the module gate).
  - **Commands** whose prepare names `cya_module = BOTH` are refused by `run_command` and audited as denied.
- **Inventory's access.** A `BOTH` route uses Inventory grants, so it waits for Inventory's one-time access bootstrap, as an Inventory route does.
- **Marked now:**
  - the route `inspection-item-catalog-map`;
  - the action `map_inspection_item_catalog_items` (§3.3, PERM-68);
  - the command `INSPECTION_ITEM_CATALOG_MAP_SET`.

## Mapping an inspection item to catalog items (INT-2)

An inspection item (SPEC 4, the `item` table) may be mapped to one or more equivalent catalog items. Each mapping names a whole catalog item or one of its variants. A mapping only says which stock a later restocking panel may offer. It changes no check, problem, obligation or stock, and nothing is substituted automatically (CAT-3).

- **Who.** The Administrator role (§3.3 row "Map an inspection item to equivalent catalog items"; the role is **[P]** in INT-2, so production use waits for the owner's decision, §25.6) **and** catalog management at the agency root (IAZ-2). Both are checked under the agency lock before anything about the records is revealed.
- **What.** Only consumable stock can be mapped: a catalog item of kind `INVENTORY` tracked as `CONSUMABLE` (`NOT_STOCKED` otherwise). Returnable stock is assigned, not withdrawn (PROP-5), and individually tracked items are property, so neither can restock a vehicle through the linked withdrawal. A new mapping names an active catalog item and, if it names one, an active variant (`ITEM_INACTIVE`, `VARIANT_INACTIVE` otherwise); the database refuses any other. If a mapped item's tracking mode later changes, or the item or the mapped variant is deactivated, the restocking panel and link leave that mapping out; the mapping itself can still be removed. A variant must be a variant of the chosen item.
- **Commands.** `cya.inventory.item_catalog_map`:
  - `map_item(inspection_item_id, catalog_item_id, variant_id=None, expected_revision=None)`;
  - `unmap_item(...)`, with the same arguments.
  - Both are the one command type `INSPECTION_ITEM_CATALOG_MAP_SET`. Each change writes one revision and one audit event, whose target is `INSPECTION_ITEM_CATALOG_MAP` (the new revision).
- **Refusals.**
  - `ITEM_NOT_FOUND`: no such inspection item in the agency. Another agency's item is not found either.
  - `CATALOG_ITEM_NOT_FOUND`, `VARIANT_NOT_FOUND`.
  - `NOT_STOCKED`; `ITEM_INACTIVE`, `VARIANT_INACTIVE` (mapping only: removing a mapping to a since-deactivated target is allowed).
  - `ALREADY_MAPPED`, `NOT_MAPPED`.
  - `STALE`: `expected_revision` is the latest revision the caller saw for that inspection item, catalog item and variant (0 for none); any other value is refused.
  - `INVALID_REVISION`.
- **Reading.**
  - `current_mappings(organization_id, inspection_item_id)` gives the current mappings, for part 2.
  - `history(...)` gives the changes, newest first.
- **The page.** `/administration/item-names/<item>/catalog/` (route `inspection-item-catalog-map`, `cya/inventory/item_catalog_map_views.py`) lists the current mappings, maps to a stocked item or one of its variants, and removes a mapping. It shows the history too. The item's alternate names page links to it only while the agency has both modules and the user may map. A user without the role or catalog management gets 403, and the refusal is audited as `MAP_INSPECTION_ITEM_CATALOG_ITEMS`.

## Data (`inspection_item_catalog_map`)

The table is §18 kind V. It is kept as append-only revisions, as `inventory_grant` is, and is classified A in the audit manifest.

- **Series.** Each inspection item, catalog item and variant key (the variant id, or empty) is one series. Its revisions are numbered from 1, and each names the series' latest revision before it.
- **Effects.** A series starts `MAPPED` and then alternates `MAPPED` and `UNMAPPED`. Its latest revision is current.
- **Database rules** (migration `0047_item_catalog_map_rules`):
  - tenant foreign keys for the inspection item, catalog item, variant, prior revision, command and actor;
  - the variant belongs to the catalog item;
  - the revision and its prior are continuous, and the effects alternate;
  - a `MAPPED` revision names a stocked item;
  - a row is inserted only while `INSPECTION_ITEM_CATALOG_MAP_SET` runs, with that command's response naming the row, its actor and its instant;
  - no update and no delete;
  - the audit target `INSPECTION_ITEM_CATALOG_MAP`.
- **Reversing.** The migration refuses to reverse while mappings, their audit events or their receipts exist.
- **Numbering.** Migrations `0046_item_catalog_map` and `0047_item_catalog_map_rules` follow `0045_property_quantity_rules` (#613); they were `0039`/`0040`, and placeholders `0035`/`0036` before that. The audit target rewrite starts from `0043_property_assignment_rules`, the latest writer of the audit target and its guard.

## Failure behavior of the mapping

- **One module missing.** The page answers 404, the command is refused as a denied action, and the alternate names page shows no link. Mappings already recorded are kept and hidden: they show again when the agency has both modules (TEN-7).
- **The database fails.** The page answers 503 and nothing is changed. A change whose outcome is unknown says so and asks for a reload before trying again.
- **Records change in between.** Catalog items, variants and inspection items are never deleted, so a mapping keeps naming them. An inactive or no longer consumable catalog item stays mapped until an Administrator removes it (the restocking panel leaves a no-longer-consumable one out). The page offers only active consumable items to map to.

## The restocking panel (INT-3)

A problem's page (`/problems/<id>/`, `cya/inspections/workflow_views.py` `deficiency()`) shows a read-only **Restocking** section, built by `cya.inventory.restocking.panel(user, deficiency)`.

- **When.** Only while the agency has both modules, and only for a problem about an inspection item with at least one current mapping. It is shown on every status, closed ones included. A problem without an item, or about an unmapped item, shows none.
- **Which stock.** Each mapping is expanded to concrete targets:
  - a mapping to a variant: that variant;
  - a whole-item mapping of an item without variants: the item;
  - a whole-item mapping of an item with variants: each active variant, on its own row labeled with the variant.
- **Overlapping mappings.** A whole-item mapping of an item with variants and a mapping of one of its variants may both be current (mapping storage allows both). The targets are de-duplicated by catalog item and variant, so each variant, and each of its stock groups, is listed once.
- For each target the panel lists the usable stock groups (LOT-4: not expired, not at a quarantine or other unusable location, quantity above zero), by location, lot and expiry, with a total in the base unit. Only locations where the user may draft a withdrawal are counted: active ordinary locations with both *withdraw* and *view stock* (MOV-5, IAZ-1). Stock elsewhere is neither listed nor hinted at.
- **The suggestion.** When the problem is supported by a quantity check of its own item on its own vehicle, the panel shows the newest such count as "Suggested: N unit (target T, counted O)", where N = target − observed and the unit is the inspection item's own unit (CHK-11). The target is the requirement's expected quantity (not a stock-deviation alternate). There is no suggestion without such a count or when N ≤ 0.
- **The start.** "Start a linked withdrawal" links to `/inventory/withdrawals/new/?deficiency=<id>`. It is shown only when the user may draft somewhere, may view the problem, and the problem's vehicle is active.
- **Nothing changes.** The panel only reads; it changes no problem, obligation, check or stock.

## Linked withdrawals (INT-3, INT-4)

A withdrawal may name the problem it restocks (`inventory_withdrawal.deficiency_id`). See also [Inventory withdrawals](inventory-withdrawals.md).

- **Creating.** `/inventory/withdrawals/new/?deficiency=<id>` shows what the draft will start with. Its button posts `action=link`, which runs `create_withdrawal(header, lines, deficiency_id)`. Nothing is written on GET, and nothing is posted: the result is a draft at revision 1. An unknown problem, one of another agency, one the user may not view, or one whose item has no current mapping answers 404.
- **The command.** `create_withdrawal(..., deficiency_id=...)` accepts the link only on create:
  - `LINK_NOT_OFFERED`: the agency lacks either module;
  - `DEFICIENCY_NOT_FOUND`: no such problem in the agency, the user may not view it (the problem page's own rule, `withdrawals.may_view_problems`: a built-in role in the Problems section), its item has no current mapping, the destination is not `AMBULANCE`, or the vehicle is not the problem's.
  - `update_withdrawal` keeps the link. A header naming `deficiency_id` is refused `INVALID_WITHDRAWAL`, and a linked draft whose header leaves the problem's ambulance is refused `LINKED_DESTINATION_FIXED`. An unlinked draft cannot be linked later.
- **What the draft starts with.** The header is `AMBULANCE` to the problem's vehicle; the editor shows it fixed. One line is created only when the mappings cover exactly one distinct concrete target after de-duplication, a mapping names that target (a variant, or an item without variants), there is a suggestion, and a drafting location with usable stock (the one with the most; ties by name). Its unit follows the inspection item's unit:
  - empty, or equal to the catalog base unit ignoring case: the suggestion in the base unit;
  - equal, ignoring case, to one of the target's packaging units: the suggestion in that unit;
  - anything else: no line.
- Its groups are the usual suggestion (MOV-2). Otherwise the draft starts with **no lines**, and its editor shows an unsaved row per mapping, with the item, an empty quantity and the suggestion beside it. For a whole-item mapping of an item with variants, the row's item choice lists only that item's variants and starts empty. Rows are not duplicated: two mappings of one target give one row, and a variant also covered by its item's whole-item mapping gets no row of its own, since the item's choice offers it. So a whole-item mapping of A plus a mapping of its variant A1 is one target when A1 is A's only active variant (one line, in A1), and several targets otherwise (no lines, one choice row). The user chooses and saves through the ordinary update. An invalid line is never saved, and nothing posts by itself.
- **INT-4.** Posting is unchanged. No withdrawal or panel code path writes a problem, its events, projection or evidence, an obligation or a check (the panel and the starting line only read the problem and its evidence); posting a linked withdrawal leaves the problem as it was, and a later check of the vehicle is still needed.
- **History.** The event snapshot header has eleven keys, with `deficiency_id`, and the audit snapshot records it too.

## Data (`inventory_withdrawal.deficiency_id`)

- Migration `0048_withdrawal_deficiency_link` adds the nullable column and the check `inv_withdrawal_link_vehicle` (a linked row is `AMBULANCE` with a vehicle).
- Migration `0049_withdrawal_deficiency_link_rules`:
  - the tenant foreign key `cya_inv_withdrawal_deficiency_org_fk`;
  - `cya_inv_withdrawal_bi`: a linked row is `AMBULANCE` to its problem's vehicle in the same agency;
  - `cya_inv_withdrawal_bu`: the link never changes, and stays on its problem's vehicle;
  - `cya_inv_withdrawal_evt_bi`: the snapshot has eleven keys and its `deficiency_id` equals the row's.
  - Each trigger is rewritten from its `0031_withdrawal_rules` text by counted replacements; reversing restores that text. The migration refuses to reverse while any withdrawal is linked or any withdrawal event or audit snapshot holds the `deficiency_id` key.
- **Numbering.** `0048` and `0049` follow `0047_item_catalog_map_rules` (they were `0041`/`0042`, and placeholders `0037`/`0038` before that). The insert trigger is rewritten from `0041_document_creator_rules` (#684); 0049's reverse guard also refuses whatever 0047's refuses, so a reverse past 0047 stops before any DDL.

## Failure behavior of the panel and the link

- **One module missing.** No panel, no start link and no "Restocks problem" line on a withdrawal; `?deficiency=` is ignored, the link action is refused, and the command refuses `LINK_NOT_OFFERED`. A link already recorded is kept and hidden (TEN-7). A linked draft stays editable in Inventory: its lines can be changed and it can be posted or discarded, while its link and its problem's vehicle stay fixed even without vehicle checks (`LINKED_DESTINATION_FIXED` for any other destination).
- **A user who may not view problems.** A linked withdrawal shows no "Restocks problem" line, no problem summary and no seeded rows to them (IAZ-5); linking and the start link are refused as `DEFICIENCY_NOT_FOUND` / 404.
- **Inventory fails.** Any error while building the panel is logged, and the problem page still renders with "Stock unavailable" in place of the panel.
- **Records change in between.** Posting revalidates as usual (MOV-6). If the mapping is removed after the draft is created, the draft keeps its link and its lines.
