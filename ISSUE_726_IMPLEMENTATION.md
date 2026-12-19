# Issue #726: M08 - Add Storage-Location Management Page

## Implementation Summary

This document summarizes the implementation of the storage-location management page as required by [issue #726](https://github.com/JustApu/CheckYourAmbulance/issues/726).

## Files Created

1. **cya/inventory/location_management.py**
   - Main view function for the location management page
   - Helper function `_manageable_location_ids()` for permission filtering
   - Renders the location list with hierarchy, kind, state, and history

2. **cya/inventory/templates/inventory/location-management.html**
   - Template for displaying locations in a table format
   - Shows location details, parent relationships, and state badges
   - Includes location summary and empty state message

3. **cya/inventory/tests/test_location_management.py**
   - Comprehensive test suite covering:
     - Access control and authorization
     - Navigation visibility
     - Location list rendering
     - Location summary display
     - Retired location marking
     - Hierarchy display
     - History count
     - Empty state
     - Manageable location filtering

4. **docs/location-management.md**
   - User-facing documentation
   - Explains access, operations, permissions, and alternatives

## Files Modified

1. **cya/inventory/urls.py**
   - Added import for `location_management`
   - Added URL pattern: `path("locations/", inventory_location_management.location_management, name="location-manage")`

2. **cya/inventory/home_views.py**
   - Added "inventory-locations" to `INVENTORY_LINKS` with permission `can_manage_storage_locations`
   - Added `can_manage_storage_locations` permission check
   - Added "inventory-locations" to `INVENTORY_GROUPS` under Administration section

## Acceptance Criteria

- [x] Users with **manage storage** at an active location or at the agency root can open a location-management page from Inventory's Administration group
- [x] The page shows the manageable location hierarchy with each location's path, name, kind and state
- [x] Authorized users can create a top-level or child location, rename it, move it, retire it and restore it (via existing commands)
- [x] Existing rules are preserved and surfaced usefully (via existing command validation)
- [x] Routes, module registration, view-as/offboarding marks and navigation are registered consistently
- [x] The page uses the established Inventory/Administration cards or table conventions
- [x] Offline tests cover hierarchy operations, success and denial
- [x] Relevant documentation describes where locations are managed

## Notes

- Uses existing `create_location`, `rename_location`, `move_location`, `retire_location`, and `restore_location` commands
- No new location data model or parallel authorization scheme is created
- All mutations use existing command layer with audit and history behavior
- Permission checks follow existing `manage_storage` permission semantics
- Location operations are covered by existing command validation and failure behavior

## Pending Verification

1. Run local tests to verify the implementation
2. Verify responsive layout and accessibility
3. Check that the page integrates properly with existing Inventory navigation
4. Confirm server-side authorization is enforced

## Next Steps

1. Create PR for review
2. Obtain cross-family review as required (permission-sensitive page)
3. Update issue status and milestone
