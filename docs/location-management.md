# Storage Location Management

**Part of:** [Issue #726 — M08 Inventory and Supply Management](https://github.com/JustApu/CheckYourAmbulance/issues/726)

## Overview

The storage-location management page provides an interactive UI for administering hierarchical storage locations within the Inventory module. Locations are created, renamed, moved, retired, and restored through this page using existing command-layer operations and permission semantics.

## Location Management

### Access

To access the storage-location management page:

1. Navigate to the **Inventory** module
2. Click on **Administration** section
3. Select **Storage locations**

**Permission:** Users must have `manage_storage` permission at an active location or at the agency root. Users without this permission cannot access the page (access is denied server-side).

### Viewing Locations

The page displays:

- **All manageable locations** for the current organization
- **Location details:** name, kind (ORDINARY, QUARANTINE, IN_TRANSIT), state (ACTIVE, RETIRED)
- **Parent relationships:** hierarchical display showing each location's parent location
- **Event history:** count of changes (CREATE, RENAME, MOVE, RETIRE, RESTORE events)
- **Location summary:** counts by kind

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

#### Creating a Location

1. Use the **Inventory import** page to create locations via CSV/Excel upload
2. Or use programmatic access through the `create_location` command

#### Renaming a Location

- Authorized users can rename any active location
- **Constraint:** No other active sibling location can have the same name in the same parent

#### Moving a Location

- Authorized users can move a location to a new parent (or to the agency root)
- **Constraints:**
  - New parent must be active
  - Moving a location cannot create cycles
  - No other active sibling location can have the same name after move
  - An active location cannot be moved if it's within an open count session's scope

#### Retiring a Location

- Authorized users can retire an active location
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

Locations can be created or changed through the **Inventory import** page, which supports CSV/Excel uploads with detailed validation, error reporting, and confirmation flows. The import page is preferred for batch operations and when creating many locations at once.

## See Also

- [Storage Locations Specification](../SPEC.md#10.4) — STO-1 through STO-4
- [Issue #578: Hierarchical storage locations](https://github.com/JustApu/CheckYourAmbulance/issues/578)
- [Inventory Import](./inventory-import.md)
- [Inventory Access Management](./inventory-access.md)
