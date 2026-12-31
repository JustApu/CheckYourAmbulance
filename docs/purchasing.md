# Purchasing

The Purchasing module (SPEC 20.0.0 §11a) is built issue by issue under
[issue #620](https://github.com/JustApu/CheckYourAmbulance/issues/620).
[Issue #622](https://github.com/JustApu/CheckYourAmbulance/issues/622) adds the module itself, the
agency's lists, and allocations. Requests (issue #627) and orders (issue #629) will use them.

Code, in `cya/purchasing/`: `lists.py` (the lists and their commands), `allocations.py` (splits and
arithmetic), `references.py` (vehicles, assets and storage locations of other modules), `access.py`
(who may do what), `commands.py` (what every command of the module shares) and `list_pages.py`.
Tables: [data model contracts](data-model-contracts.md). What the module registers:
[modules](modules.md).

## Not yet offered to agencies

Purchasing is a module of its own (TEN-7), but `SUBSCRIBABLE_MODULES` in
`cya/routing/provisioning.py` leaves it out, so neither setup nor the console can switch it on. At
the first subscription the Administrator role gets its starting permissions (PAZ-8), and
[issue #623](https://github.com/JustApu/CheckYourAmbulance/issues/623) records those. Until then
`cya/purchasing/access.py` answers with the starting permissions: the Administrator role has every
group, and no other role has any. Issue #623 also gives Purchasing the shared catalog and suppliers
(PUR-2).

## The agency's lists

Four lists, each optional: categories, cost centers, projects and purchasing locations (PAL-1,
PAL-4). Each needs the **manage settings** group.

| Command | What it does |
|---|---|
| `PURCHASING_LIST_VALUE_CREATE` | Add a value to a list |
| `PURCHASING_LIST_VALUE_CHANGE` | Change its name, the value it is under, or a location's address and storage location |
| `PURCHASING_LIST_VALUE_RETIRE` | Take it out of use |
| `PURCHASING_LIST_VALUE_RESTORE` | Put it back in use |

- Each adds a revision and changes none. The newest one is current, and the page shows all of them
  with who made them.
- The caller sends the revision its page showed. If there is a newer one, nothing changes. A repeat
  of an operation id returns the first result.
- Each locks the agency's row, so two changes, or a change and a use of the lists, never cross.
- The database refuses the same for a raw write: a wrong revision or parent, a sixth level, a value
  beneath itself, a name in use in the same place, and more than 1,000 values in use.
- A value may stand under another of the same list, at most five levels deep. Values in the same
  place have different names, without regard to capitals. A list has at most 1,000 values in use.
- A value is retired only after those under it, and restored only after the one it is under. A
  retired value is restored before it is changed.
- A **purchasing location** is the agency's own place with a delivery address. It always has an
  address. While the agency has Inventory, it may be linked to one storage location that the user
  may view there. A user who may not view it, or an agency that no longer has Inventory, keeps the
  link and is told that there is one, but not which.

## Allocations

An allocation says what a purchase is for. It has 1 to 50 parts, and each part names any of: a
category, a cost center, a project, a purchasing location, a vehicle, an asset and a storage
location. A part may name nothing. Nothing is posted to an account (PAL-5).

`allocations.clean` checks what a user chose and `allocations.store` writes it, inside the command
of the request or order that uses it. No command of this release does. An allocation is written once
with its parts; a change writes a new one.

- **Default and own.** A request or an order has a default, and a line may have its own
  (`for_line`). The default is split by percentage only, because it applies to lines of any amount.
- **Exact.** Percentages add up to 100, and amounts to the line's amount, to the cent. An amount
  split needs a line whose amount is known.
- **Whole.** The parts are written first and the allocation last. The database refuses it unless
  every part is there and they add up, and takes no part afterwards, so half an allocation never
  exists.
- **Rounding.** Each part is rounded half up and the last part takes the difference, so the parts
  always add up to the line. No part takes more than is left. `share_charge` shares shipping, tax and
  a discount among lines the same way: by their amounts, or by their quantities while an amount is
  unknown or all are zero.
- **Names stay.** A part keeps every name as it was when it was written (PAL-3). A retired value
  cannot be chosen, but it stays on a later revision of a record that already named it (`kept`).
- **Other modules.** A vehicle, an asset or a storage location is chosen from the records of a
  module the agency has, among those the user may see there. In Equipment maintenance the groups for
  checking equipment show its assets, and vehicles need **view** (MAZ-1). An asset has its ID before
  its name, as in that module. Without the module, it is written as text. Keys to those records are
  in `cya_module_links`.
