# Inventory and Ambulance checks together

Some features join the two modules. They exist only while an agency has both Inventory and Ambulance checks, and each module works fully without them (SPEC 10.16 INT-1 to INT-4, §3.3a, TEN-7; issue #610).

This document covers part 1 of issue #610: the module gate and the mapping of inspection items to catalog items. Part 2 adds the restocking panel on a problem and the linked withdrawal (INT-3, INT-4).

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
- **What.** Only stocked items can be mapped: a catalog item of kind `INVENTORY` that is not individually tracked (`NOT_STOCKED` otherwise). A variant must be a variant of the chosen item.
- **Commands.** `cya.inventory.item_catalog_map`:
  - `map_item(inspection_item_id, catalog_item_id, variant_id=None, expected_revision=None)`;
  - `unmap_item(...)`, with the same arguments.
  - Both are the one command type `INSPECTION_ITEM_CATALOG_MAP_SET`. Each change writes one revision and one audit event, whose target is `INSPECTION_ITEM_CATALOG_MAP` (the new revision).
- **Refusals.**
  - `ITEM_NOT_FOUND`: no such inspection item in the agency. Another agency's item is not found either.
  - `CATALOG_ITEM_NOT_FOUND`, `VARIANT_NOT_FOUND`.
  - `NOT_STOCKED`.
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
- **Database rules** (migration `0036_item_catalog_map_rules`):
  - tenant foreign keys for the inspection item, catalog item, variant, prior revision, command and actor;
  - the variant belongs to the catalog item;
  - the revision and its prior are continuous, and the effects alternate;
  - a `MAPPED` revision names a stocked item;
  - a row is inserted only while `INSPECTION_ITEM_CATALOG_MAP_SET` runs, with that command's response naming the row, its actor and its instant;
  - no update and no delete;
  - the audit target `INSPECTION_ITEM_CATALOG_MAP`.
- **Reversing.** The migration refuses to reverse while mappings, their audit events or their receipts exist.
- **Numbering.** Migrations `0035` and `0036` are placeholders after `0034_count_rules`. They are renumbered at the final rebase after issues #680 to #688.

## Failure behavior

- **One module missing.** The page answers 404, the command is refused as a denied action, and the alternate names page shows no link. Mappings already recorded are kept and hidden: they show again when the agency has both modules (TEN-7).
- **The database fails.** The page answers 503 and nothing is changed. A change whose outcome is unknown says so and asks for a reload before trying again.
- **Records change in between.** Catalog items, variants and inspection items are never deleted, so a mapping keeps naming them. An inactive or no longer stocked catalog item stays mapped until an Administrator removes it. The page offers only active stocked items to map to.
