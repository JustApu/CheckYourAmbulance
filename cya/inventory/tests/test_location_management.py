"""Storage-location management view tests (issue #726)."""

from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from django.test import override_settings, TransactionTestCase
from django.test.client import Client
from django.urls import reverse
from django.utils import timezone

from cya.authorization.models import CustomRole
from cya.authorization.test_support import (
    build_auth_context,
    grant_initial_crew,
    change_role,
    ids,
)
from cya.checklists.tests.support import ChecklistCase
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.location_management import _manageable_location_ids
from cya.inventory.models import StorageLocation, StorageLocationEvent
from cya.routing.modules import INVENTORY, test_agency_modules


class LocationManagementViewTests(ChecklistCase):
    """Test the storage-location management page."""

    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    def client_get(self, user, url):
        """Helper to make a GET request as a user."""
        client = Client()
        client.force_login(user)
        return client.get(url)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_accessible_without_manage_storage_permission(self):
        """A user without manage_storage cannot access the page."""
        response = self.client_get(self.crew, reverse("location-manage"))
        self.assertEqual(response.status_code, 302)  # Redirect to sign in

        # Even an employee with basic access should be redirected
        response = self.client_get(self.crew, reverse("location-manage"))
        self.assertEqual(response.status_code, 302)  # Redirect to dashboard

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_accessible_with_manage_storage_at_root(self):
        """A user with manage_storage at agency root can access the page."""
        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_visible_in_inventory_navigation(self):
        """The location management link appears in Inventory navigation for authorized users."""
        response = self.client_get(self.admin, reverse("inventory-home"))
        self.assertEqual(response.status_code, 200)

        # Check that the location management link is present
        content = response.content.decode("utf-8")
        self.assertIn("Storage locations", content)
        self.assertIn(reverse("location-manage"), content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_renders_location_list(self):
        """The page renders a list of manageable locations."""
        # Create some test locations
        root_loc = StorageLocation.objects.create(
            organization=self.org, name="Root Location", kind="ORDINARY", state="ACTIVE"
        )
        child1 = StorageLocation.objects.create(
            organization=self.org,
            name="Child 1",
            kind="ORDINARY",
            state="ACTIVE",
            parent=root_loc,
        )
        child2 = StorageLocation.objects.create(
            organization=self.org,
            name="Child 2",
            kind="QUARANTINE",
            state="ACTIVE",
            parent=root_loc,
        )

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("Root Location", content)
        self.assertIn("Child 1", content)
        self.assertIn("Child 2", content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_shows_location_summary(self):
        """The page shows a summary of location kinds."""
        # Create locations of different kinds
        StorageLocation.objects.create(
            organization=self.org, name="Root", kind="ORDINARY", state="ACTIVE"
        )
        StorageLocation.objects.create(
            organization=self.org, name="Quarantine", kind="QUARANTINE", state="ACTIVE"
        )
        StorageLocation.objects.create(
            organization=self.org, name="Normal 2", kind="ORDINARY", state="ACTIVE"
        )

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("ORDINARY", content)
        self.assertIn("QUARANTINE", content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_marks_retired_locations(self):
        """The page shows retired locations with a badge."""
        # Create an active and a retired location
        active_loc = StorageLocation.objects.create(
            organization=self.org, name="Active", kind="ORDINARY", state="ACTIVE"
        )
        retired_loc = StorageLocation.objects.create(
            organization=self.org, name="Retired", kind="ORDINARY", state="RETIRED"
        )

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("Active", content)
        self.assertIn("Retired", content)
        self.assertIn("badge-retired", content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_shows_location_hierarchy(self):
        """The page shows parent locations and hierarchy."""
        # Create parent and child
        parent = StorageLocation.objects.create(
            organization=self.org, name="Parent", kind="ORDINARY", state="ACTIVE"
        )
        child = StorageLocation.objects.create(
            organization=self.org,
            name="Child",
            kind="ORDINARY",
            state="ACTIVE",
            parent=parent,
        )

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("Parent", content)
        self.assertIn("Child", content)
        # Agency root should be mentioned
        self.assertIn("(Agency root)", content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_shows_event_count(self):
        """The page shows the number of events for each location."""
        # Create a location
        loc = StorageLocation.objects.create(
            organization=self.org, name="Location", kind="ORDINARY", state="ACTIVE"
        )

        # Add events manually
        StorageLocationEvent.objects.create(
            organization=self.org,
            location=loc,
            command_id=str(None),
            actor_user=self.admin,
            actor_roles_at_time=[],
            event_type="CREATED",
            name=f"{loc.name} CREATED",
            parent_id_at_time=None,
            kind=loc.kind,
            state=loc.state,
            recorded_at=timezone.now(),
        )
        StorageLocationEvent.objects.create(
            organization=self.org,
            location=loc,
            command_id=str(None),
            actor_user=self.admin,
            actor_roles_at_time=[],
            event_type="RENAMED",
            name=f"{loc.name} RENAMED",
            parent_id_at_time=None,
            kind=loc.kind,
            state=loc.state,
            recorded_at=timezone.now(),
        )

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("Location", content)
        self.assertIn("2 changes", content)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_empty_state_message(self):
        """When no locations exist, the page shows an informative message."""
        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("No storage locations found", content)


class ManageableLocationIdsTest(ChecklistCase):
    """Test the _manageable_location_ids helper function."""

    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_returns_empty_for_no_manage_storage(self):
        """Returns an empty set when the user has no manage_storage access."""
        user = self.crew
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=self.org.pk, role_ids=inventory_roles
        )

        manageable = _manageable_location_ids(
            organization_id=self.org.pk,
            role_ids=inventory_roles,
            entries=inventory_entries,
        )
        self.assertEqual(manageable, set())

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_includes_root_when_allowed(self):
        """When allowed at root, includes root and child locations."""
        user = self.admin
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=self.org.pk, role_ids=inventory_roles
        )

        root = StorageLocation.objects.create(
            organization=self.org, name="Root", kind="ORDINARY", state="ACTIVE"
        )
        child = StorageLocation.objects.create(
            organization=self.org,
            name="Child",
            kind="ORDINARY",
            state="ACTIVE",
            parent=root,
        )

        manageable = _manageable_location_ids(
            organization_id=self.org.pk,
            role_ids=inventory_roles,
            entries=inventory_entries,
        )

        self.assertIn(root.id, manageable)
        self.assertIn(child.id, manageable)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_filters_to_manageable_locations(self):
        """Only returns locations where manage_storage is allowed."""
        # Create locations
        root = StorageLocation.objects.create(
            organization=self.org, name="Root", kind="ORDINARY", state="ACTIVE"
        )
        active_child = StorageLocation.objects.create(
            organization=self.org,
            name="Active Child",
            kind="ORDINARY",
            state="ACTIVE",
            parent=root,
        )
        retired_child = StorageLocation.objects.create(
            organization=self.org,
            name="Retired Child",
            kind="ORDINARY",
            state="RETIRED",
            parent=root,
        )

        user = self.admin
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=self.org.pk, role_ids=inventory_roles
        )

        manageable = _manageable_location_ids(
            organization_id=self.org.pk,
            role_ids=inventory_roles,
            entries=inventory_entries,
        )

        # Should include root and active children, not retired
        self.assertIn(root.id, manageable)
        self.assertIn(active_child.id, manageable)
        self.assertNotIn(retired_child.id, manageable)
