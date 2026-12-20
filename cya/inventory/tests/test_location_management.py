"""Storage-location management view tests (issue #726)."""

import time
from types import SimpleNamespace
from unittest.mock import patch

from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.test.client import Client
from django.urls import reverse

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.accounts.models import Organization
from cya.checklists.tests.support import ChecklistCase
from cya.core.models import AuditEvent
from cya.inventory.access import current_entries, current_role_ids
from cya.inventory.commands import create_location, rename_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.location_management import _manageable_location_ids
from cya.inventory.models import StorageLocation
from cya.routing.modules import INVENTORY, test_agency_modules


class LocationManagementViewTests(ChecklistCase):
    """Test the storage-location management page."""

    def setUp(self):
        super().setUp()
        self.enterContext(test_agency_modules({INVENTORY}))
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    def client_get(self, user, url):
        """Helper to make a GET request as a user."""
        client = Client()
        session = client.session
        session[SESSION_USER_KEY] = str(user.pk)
        session[SESSION_AUTH_TIME_KEY] = int(time.time())
        session.save()
        client.cookies["cya_session"] = session.session_key
        return client.get(url)

    def client_post(self, user, url, data):
        """Make a POST as a project-authenticated user."""
        client = Client()
        session = client.session
        session[SESSION_USER_KEY] = str(user.pk)
        session[SESSION_AUTH_TIME_KEY] = int(time.time())
        session.save()
        client.cookies["cya_session"] = session.session_key
        return client.post(url, data)

    def grant_storage(self, role, location_id, effect):
        with test_agency_modules({INVENTORY}):
            return set_inventory_grant(
                built_in_role=role,
                permission="manage_storage",
                location_id=location_id,
                effect=effect,
                **self.context(self.admin),
            )

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_denies_page_without_manage_storage_permission(self):
        """A user without manage_storage cannot access the page."""
        response = self.client_get(self.crew, reverse("location-manage"))
        self.assertEqual(response.status_code, 403)
        denied_post = self.client_post(
            self.crew,
            reverse("location-manage"),
            {"action": "create", "name": "Must not be created", "kind": "ORDINARY"},
        )
        self.assertEqual(denied_post.status_code, 403)
        self.assertFalse(StorageLocation.objects.filter(name="Must not be created").exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_STORAGE_LOCATIONS",
                outcome="DENIED",
                actor_user=self.crew,
            ).exists()
        )

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_allows_page_with_manage_storage_at_root(self):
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

        response = self.client_get(self.crew, reverse("inventory-home"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("location-manage"))

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_unsubscribed_inventory_route_returns_not_found(self):
        with test_agency_modules(set()):
            response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 404)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_renders_location_list(self):
        """The page renders a list of manageable locations."""
        # Create some test locations
        root_loc = StorageLocation.objects.create(
            organization=self.org, name="Root Location", kind="ORDINARY", state="ACTIVE"
        )
        StorageLocation.objects.create(
            organization=self.org,
            name="Child 1",
            kind="ORDINARY",
            state="ACTIVE",
            parent=root_loc,
        )
        StorageLocation.objects.create(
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
        StorageLocation.objects.create(
            organization=self.org, name="Active", kind="ORDINARY", state="ACTIVE"
        )
        StorageLocation.objects.create(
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
        StorageLocation.objects.create(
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
    def test_scoped_manager_sees_only_granted_subtree_and_no_parent_name(self):
        parent = StorageLocation.objects.create(
            organization=self.org, name="Private parent name", kind="ORDINARY", state="ACTIVE"
        )
        child = StorageLocation.objects.create(
            organization=self.org,
            name="Scoped cabinet",
            kind="ORDINARY",
            state="ACTIVE",
            parent=parent,
        )
        StorageLocation.objects.create(
            organization=self.org,
            name="Scoped shelf",
            kind="ORDINARY",
            state="ACTIVE",
            parent=child,
        )
        StorageLocation.objects.create(
            organization=self.org, name="Unmanaged location", kind="ORDINARY", state="ACTIVE"
        )
        self.grant_storage("SUPERVISOR", child.pk, "ALLOW")

        response = self.client_get(self.supervisor, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Scoped cabinet")
        self.assertContains(response, "Scoped shelf")
        self.assertContains(response, "Parent outside your management scope")
        self.assertNotContains(response, "Private parent name")
        self.assertNotContains(response, "Unmanaged location")
        denied_change = self.client_post(
            self.supervisor,
            reverse("location-manage"),
            {"action": "retire", "location_id": str(parent.pk)},
        )
        self.assertEqual(denied_change.status_code, 403)
        parent.refresh_from_db()
        self.assertEqual(parent.state, "ACTIVE")

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_scoped_manager_must_choose_parent_without_permission_denial_audit(self):
        location = StorageLocation.objects.create(
            organization=self.org, name="Scoped action root", kind="ORDINARY", state="ACTIVE"
        )
        self.grant_storage("SUPERVISOR", location.pk, "ALLOW")
        before = AuditEvent.objects.filter(
            action="MANAGE_STORAGE_LOCATIONS", outcome="DENIED", actor_user=self.supervisor
        ).count()

        response = self.client_post(
            self.supervisor,
            reverse("location-manage"),
            {"action": "create", "name": "Missing parent", "kind": "ORDINARY"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Choose an active parent location", status_code=400)
        self.assertFalse(StorageLocation.objects.filter(name="Missing parent").exists())
        self.assertEqual(
            AuditEvent.objects.filter(
                action="MANAGE_STORAGE_LOCATIONS", outcome="DENIED", actor_user=self.supervisor
            ).count(),
            before,
        )

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_denied_location_is_not_shown_even_with_root_access(self):
        hidden = StorageLocation.objects.create(
            organization=self.org, name="Denied subtree", kind="ORDINARY", state="ACTIVE"
        )
        self.grant_storage("ADMINISTRATOR", hidden.pk, "DENY")

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Denied subtree")

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_other_organization_locations_are_never_shown(self):
        other = Organization.objects.create(name="Other Synthetic Agency", station_zone="UTC")
        StorageLocation.objects.create(
            organization=other,
            name="Other agency confidential location",
            kind="ORDINARY",
            state="ACTIVE",
        )
        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Other agency confidential location")

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_shows_event_count(self):
        """The page shows the number of events for each location."""
        # Use the audited commands so event rows have valid command receipts.
        loc = create_location(name="Location", **self.context(self.admin)).body["location_id"]
        rename_location(location_id=loc, name="Renamed Location", **self.context(self.admin))

        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertRegex(
            content,
            r"(?s)<tr[^>]*>\s*<td>Renamed Location.*?2 changes\s*</td>\s*</tr>",
        )

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_location_actions_use_audited_commands_and_preserve_history(self):
        url = reverse("location-manage")
        created = self.client_post(
            self.admin,
            url,
            {"action": "create", "name": "Created through page", "kind": "QUARANTINE"},
        )
        self.assertEqual(created.status_code, 302)
        location = StorageLocation.objects.get(name="Created through page")
        self.assertEqual(location.kind, "QUARANTINE")
        self.assertEqual(
            self.client_post(
                self.admin,
                url,
                {"action": "create", "name": "Destination through page", "kind": "ORDINARY"},
            ).status_code,
            302,
        )
        destination = StorageLocation.objects.get(name="Destination through page")

        renamed = self.client_post(
            self.admin,
            url,
            {
                "action": "rename",
                "location_id": str(location.pk),
                "name": "Renamed through page",
            },
        )
        self.assertEqual(renamed.status_code, 302)
        self.assertEqual(
            self.client_post(
                self.admin,
                url,
                {
                    "action": "move",
                    "location_id": str(location.pk),
                    "parent_id": str(destination.pk),
                },
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client_post(
                self.admin,
                url,
                {"action": "retire", "location_id": str(location.pk)},
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client_post(
                self.admin,
                url,
                {"action": "restore", "location_id": str(location.pk)},
            ).status_code,
            302,
        )
        location.refresh_from_db()
        self.assertEqual(location.state, "ACTIVE")
        self.assertEqual(location.events.count(), 5)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_location_actions_report_duplicate_names_cycles_and_retire_guards(self):
        root = StorageLocation.objects.create(
            organization=self.org, name="Root for actions", kind="ORDINARY", state="ACTIVE"
        )
        child = StorageLocation.objects.create(
            organization=self.org,
            name="Child for actions",
            kind="ORDINARY",
            state="ACTIVE",
            parent=root,
        )
        url = reverse("location-manage")
        duplicate = self.client_post(
            self.admin,
            url,
            {"action": "create", "name": "Root for actions", "kind": "ORDINARY"},
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertContains(duplicate, "already exists", status_code=409)

        cycle = self.client_post(
            self.admin,
            url,
            {"action": "move", "location_id": str(root.pk), "parent_id": str(child.pk)},
        )
        self.assertEqual(cycle.status_code, 409)
        self.assertContains(cycle, "beneath itself", status_code=409)

        blocked_retire = self.client_post(
            self.admin, url, {"action": "retire", "location_id": str(root.pk)}
        )
        self.assertEqual(blocked_retire.status_code, 409)
        self.assertContains(blocked_retire, "active child", status_code=409)

        malformed = self.client_post(
            self.admin,
            url,
            {"action": "create", "name": "", "kind": "ORDINARY"},
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertContains(malformed, "non-empty location name", status_code=400)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_database_error_during_post_is_retryable_not_a_permission_denial(self):
        before = AuditEvent.objects.filter(
            action="MANAGE_STORAGE_LOCATIONS", outcome="DENIED", actor_user=self.admin
        ).count()
        with patch(
            "cya.inventory.location_management.commands.create_location",
            side_effect=DatabaseError,
        ):
            response = self.client_post(
                self.admin,
                reverse("location-manage"),
                {"action": "create", "name": "Will retry", "kind": "ORDINARY"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "Please retry", status_code=503)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="MANAGE_STORAGE_LOCATIONS", outcome="DENIED", actor_user=self.admin
            ).count(),
            before,
        )
        self.assertFalse(StorageLocation.objects.filter(name="Will retry").exists())

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_location_mutation_is_refused_during_view_as(self):
        from cya.inventory import location_management
        from cya.view_as.context import ViewAsRefused

        request = RequestFactory().post(
            reverse("location-manage"),
            {"action": "create", "name": "No write", "kind": "ORDINARY"},
        )
        request.cya_user = self.admin
        with (
            patch("cya.view_as.context.current_frame", return_value=SimpleNamespace()),
            patch(
                "cya.view_as.context.refuse",
                side_effect=ViewAsRefused("STORAGE_LOCATION_MANAGE"),
            ),
            patch("cya.inventory.location_management.commands.create_location") as create,
            self.assertRaises(ViewAsRefused),
        ):
            location_management._run_location_action(request, self.admin)
        create.assert_not_called()

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_offboarding_post_is_refused_before_location_write(self):
        from uuid import uuid4

        from cya.inventory.location_management import location_management
        from cya.view_as.context import OffboardingContext, bind
        from cya.view_as.middleware import read_only_response

        location_id = StorageLocation.objects.create(
            organization=self.org, name="Offboarding visible shelf", kind="ORDINARY", state="ACTIVE"
        ).pk
        request = RequestFactory().post(
            reverse("location-manage"),
            {"action": "create", "name": "Must stay read only", "kind": "ORDINARY"},
        )
        request.cya_user = self.admin
        context = OffboardingContext(
            user_id=str(self.admin.pk),
            agency_id=str(self.org.pk),
            offboarding_id=str(uuid4()),
        )
        with bind(context, request=request) as frame:
            response = read_only_response(
                request,
                frame,
                location_management,
                readable=lambda _route_name: True,
                allow_downloads=True,
                refused_text="This agency is read-only.",
                unavailable_text="Read-only audit unavailable.",
                audit=False,
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(StorageLocation.objects.filter(name="Must stay read only").exists())
        self.assertTrue(StorageLocation.objects.filter(pk=location_id).exists())

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_action_lists_are_capped_and_accessible_search_is_present(self):
        for index in range(105):
            StorageLocation.objects.create(
                organization=self.org,
                name=f"Many scoped locations {index:03d}",
                kind="ORDINARY",
                state="ACTIVE",
            )
        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertEqual(content.count('name="location_id"'), 1)
        self.assertIn("Many scoped locations 099", content)
        self.assertNotIn("Many scoped locations 100", content)
        self.assertContains(response, "Action lists show up to 100 matches each")
        self.assertContains(response, 'aria-label="Manageable storage locations table"')
        self.assertContains(response, 'id="location-search"')
        self.assertContains(response, 'id="action-target-search"')
        self.assertContains(response, 'id="action-parent-search"')
        self.assertContains(response, 'for="location-action"')
        self.assertContains(response, 'for="location-target"')
        css = render_to_string("shell/shell.css")
        self.assertIn("width: min(100%, 40rem)", css)
        self.assertIn(".table-scroll { max-width: 100%; overflow-x: auto", css)
        self.assertIn(":focus-visible { outline: 3px solid", css)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_empty_state_message(self):
        """When no locations exist, the page shows an informative message."""
        response = self.client_get(self.admin, reverse("location-manage"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        self.assertIn("No storage locations are in your management scope", content)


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
        inventory_entries = current_entries(organization_id=self.org.pk, role_ids=inventory_roles)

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
        inventory_entries = current_entries(organization_id=self.org.pk, role_ids=inventory_roles)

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
        inventory_entries = current_entries(organization_id=self.org.pk, role_ids=inventory_roles)

        manageable = _manageable_location_ids(
            organization_id=self.org.pk,
            role_ids=inventory_roles,
            entries=inventory_entries,
        )

        # Should include root and active children, not retired
        self.assertIn(root.id, manageable)
        self.assertIn(active_child.id, manageable)
        self.assertNotIn(retired_child.id, manageable)

        manageable_with_retired = _manageable_location_ids(
            organization_id=self.org.pk,
            role_ids=inventory_roles,
            entries=inventory_entries,
            include_retired=True,
        )
        self.assertIn(retired_child.id, manageable_with_retired)

    @override_settings(NUKE_EVERYTHING_ON_SETUP=False)
    def test_location_tree_query_count_is_constant_as_location_count_grows(self):
        user = self.admin
        roles = current_role_ids(user)
        entries = current_entries(organization_id=self.org.pk, role_ids=roles)
        for index in range(5):
            StorageLocation.objects.create(
                organization=self.org,
                name=f"Query location {index:02d}",
                kind="ORDINARY",
                state="ACTIVE",
            )

        with self.assertNumQueries(1):
            five = _manageable_location_ids(
                organization_id=self.org.pk, role_ids=roles, entries=entries
            )
        for index in range(5, 50):
            StorageLocation.objects.create(
                organization=self.org,
                name=f"Query location {index:02d}",
                kind="ORDINARY",
                state="ACTIVE",
            )
        with self.assertNumQueries(1):
            fifty = _manageable_location_ids(
                organization_id=self.org.pk, role_ids=roles, entries=entries
            )
        self.assertEqual(len(five), 5)
        self.assertEqual(len(fifty), 50)
