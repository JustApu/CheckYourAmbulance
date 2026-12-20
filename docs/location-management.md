# Storage Location Management

**Part of:** [Issue #726 — M08 Inventory and Supply Management](https://github.com/JustApu/CheckYourAmbulance/issues/726)

## Overview

The Storage locations page provides an interactive UI for routine administration of Inventory storage locations. It lists the locations in the signed-in user's management scope and uses the existing audited location commands for changes.

## Location Management

### Access

To access the storage-location management page:

1. Navigate to the **Inventory** module
2. Click on **Administration** section
3. Select **Storage locations**

**Permission:** Users must have `manage_storage` permission at an active location or at the agency root. Users without this permission do not see the navigation card, and direct requests are denied server-side. Each change is checked again by the existing command-layer permission rules. Changes are refused while viewing as another user.

### Viewing Locations

The page displays:

- **Manageable locations** for the current organization, with 50 rows per page and search by name or path
- **Location details:** path, name, kind (ORDINARY, QUARANTINE, IN_TRANSIT), and state (ACTIVE, RETIRED)
- **Parent relationships:** names appear only when the parent is also in the user's management scope
- **Event history:** count of changes (CREATE, RENAME, MOVE, RETIRE, RESTORE events)
- **Location summary:** counts by kind

The action form lists up to 100 matching locations per selector. Use the independent target and parent searches by name or path to find locations in different branches. Rows are ordered by hierarchy path, then name.

### Location Types

- **ORDINARY:** Standard storage locations (e.g., cabinets, shelves)
- **QUARANTINE:** Locations for expired, defective, or otherwise quarantined items
- **IN_TRANSIT:** Locations used for two-stage transfer movements (dispatch, receipt, transit shortfall)

### Location States

- **ACTIVE:** Location is active and can be used for storage
- **RETIRED:** Location has been retired and cannot be modified

### Location Hierarchy

- Locations can be nested arbitrarily deep
- Each location has exactly one parent, except for root locations (children of None)
- Moving a location changes its parent
- Cycles are prevented by command validation
- No location can be a descendant of itself

### Location Operations

Use the Location action form to create, rename, move, retire, or restore a location. Search by name or path first when the desired location is not in the action list; target and parent searches are independent. Creating and moving can target the agency root only when the user has root-level `manage_storage`; otherwise choose an active manageable parent. A refusal is shown on the page and does not partially apply the requested change.

#### Creating a Location

1. Use the Location action form for routine creation.
2. Use the **Inventory import** page to create or update many locations through CSV/Excel upload.
3. Programmatic callers use the existing `create_location` command.

#### Renaming a Location

- Authorized users can rename active locations in their management scope
- **Constraint:** No other active sibling location can have the same name in the same parent

#### Moving a Location

- Authorized users can move a location in their management scope to an allowed active parent (or to the agency root when permitted)
- **Constraints:**
  - New parent must be active
  - Moving a location cannot create cycles
  - No other active sibling location can have the same name after move
  - An active location cannot be moved if it's within an open count session's scope

#### Retiring a Location

- Authorized users can retire an active location in their management scope
- **Constraints:**
  - Location must be empty (no stock balances)
  - Location cannot be the home location of any property
  - Location cannot be within an open count session's scope
  - Location cannot have active children
  - Only previously-retired locations can be restored

#### Restoring a Location

- Only previously-retired locations can be restored
- **Constraints:**
  - New parent (if any) must be active
  - No other active sibling location can have the same name
  - Location cannot be moved into an open count session's scope

## Permissions

- **manage_storage:** Required to open the location management page and perform mutations
- Location-specific grants override agency-root grants when in conflict
- The `manage_storage` permission is granted per location through the Inventory access administration page

## Import Alternative

The **Inventory import** page supports CSV/Excel uploads with detailed validation, error reporting, and confirmation flows. Use it for batch operations and when creating or updating many locations at once.

## See Also

- [Storage Locations Specification](../SPEC.md) — Section 10.4
- [Issue #578: Hierarchical storage locations](https://github.com/JustApu/CheckYourAmbulance/issues/578)
- [Inventory Imports](./inventory-imports.md)
