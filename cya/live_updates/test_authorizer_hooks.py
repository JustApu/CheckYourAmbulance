"""Live-update authorization and crew recipients go through module hooks (issue #741).

Core asks LIVE_UPDATE_AUTHORIZERS whether a user may read a vehicle and a session, and
NOTIFICATION_RECIPIENTS for a vehicle's crew. A missing authorizer refuses; it never grants.
"""

import time
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from cya.live_updates import auth
from cya.notifications import recipients
from cya.routing.registries import registered_hooks
from cya.shell.navigation import ALL_ROLES

NOW = int(time.time())


def user_found(found=True):
    """Patch the user lookup in _current_access to return a user (or none)."""
    user = SimpleNamespace(pk="user-1", organization_id="org-1") if found else None
    patcher = mock.patch.object(auth, "User")
    model = patcher.start()
    model.objects.select_related.return_value.filter.return_value.first.return_value = user
    return patcher


class RegisteredTests(SimpleTestCase):
    def test_the_authorizers_and_the_crew_hook_are_registered_and_callable(self):
        authorizers = registered_hooks("LIVE_UPDATE_AUTHORIZERS")
        for name in ("vehicle", "asset", "session_participant"):
            with self.subTest(name=name):
                self.assertTrue(callable(authorizers[name]))
        self.assertTrue(callable(registered_hooks("NOTIFICATION_RECIPIENTS")["VEHICLE_CREW"]))


class FailClosedTests(SimpleTestCase):
    def setUp(self):
        patcher = user_found()
        self.addCleanup(patcher.stop)
        roles = mock.patch.object(auth, "roles_for", return_value=ALL_ROLES)
        roles.start()
        self.addCleanup(roles.stop)

    def test_a_missing_vehicle_authorizer_refuses_the_socket(self):
        with mock.patch.object(auth, "registered_hooks", return_value={}):
            self.assertIsNone(auth._current_access("user-1", "vehicle-1", NOW))

    def test_a_missing_asset_authorizer_refuses_the_socket(self):
        with mock.patch.object(auth, "registered_hooks", return_value={}):
            self.assertIsNone(
                auth._current_access("user-1", "asset-1", NOW, subject_kind="asset")
            )

    def test_a_missing_session_authorizer_refuses_the_participant(self):
        with mock.patch.object(auth, "registered_hooks", return_value={}):
            self.assertIs(auth._session_participant("u", "o", "v", "s"), False)

    def test_an_authorizer_that_cannot_be_loaded_refuses_instead_of_raising(self):
        errors = (
            ImportError("gone"),
            AttributeError("gone"),
            ValueError("duplicate"),
            SyntaxError("invalid syntax"),
            RuntimeError("failed while the module initialized"),
        )
        for error in errors:
            with self.subTest(error=error):
                with (
                    mock.patch.object(auth, "registered_hooks", side_effect=error),
                    self.assertLogs("cya.live_updates.auth", "ERROR"),
                ):
                    self.assertIsNone(auth._current_access("user-1", "vehicle-1", NOW))
                    self.assertIsNone(
                        auth._current_access("user-1", "asset-1", NOW, subject_kind="asset")
                    )
                with (
                    mock.patch.object(auth, "registered_hooks", side_effect=error),
                    self.assertLogs("cya.live_updates.auth", "ERROR"),
                ):
                    self.assertIs(auth._session_participant("u", "o", "v", "s"), False)

    def test_the_vehicle_authorizer_decides_after_the_account_and_roles(self):
        calls = []

        def vehicle(organization_id, vehicle_id):
            calls.append((organization_id, vehicle_id))
            return allowed

        for allowed, expected in ((True, ("user-1", "org-1")), (False, None)):
            with self.subTest(allowed=allowed):
                calls.clear()
                with mock.patch.object(auth, "registered_hooks", return_value={"vehicle": vehicle}):
                    self.assertEqual(
                        auth._current_access("user-1", "vehicle-1", NOW), expected
                    )
                self.assertEqual(calls, [("org-1", "vehicle-1")])

    def test_asset_authorizer_gets_the_current_user_and_asset_scope(self):
        user = SimpleNamespace(pk="user-1", organization_id="org-1")
        with mock.patch.object(auth, "User") as model:
            model.objects.select_related.return_value.filter.return_value.first.return_value = user
            with mock.patch.object(auth, "roles_for", return_value=ALL_ROLES):
                seen = []

                def asset(current_user, organization_id, asset_id):
                    seen.append((current_user, organization_id, asset_id))
                    return True

                with mock.patch.object(auth, "registered_hooks", return_value={"asset": asset}):
                    access = auth._current_access(
                        "user-1", "asset-1", NOW, subject_kind="asset"
                    )
        self.assertEqual(access, ("user-1", "org-1"))
        self.assertEqual(seen, [(user, "org-1", "asset-1")])

    def test_the_session_participant_authorizer_gets_the_same_arguments(self):
        seen = []

        def participant(*args):
            seen.append(args)
            return True

        hooks = {"session_participant": participant}
        with mock.patch.object(auth, "registered_hooks", return_value=hooks):
            self.assertTrue(auth._session_participant("u", "o", "v", "s"))
        self.assertEqual(seen, [("u", "o", "v", "s")])


class RefusalBeforeTheHookTests(SimpleTestCase):
    def test_no_authorizer_is_asked_for_an_unknown_user_or_one_without_a_role(self):
        asked = mock.Mock(side_effect=AssertionError("asked"))
        hooks = {"vehicle": asked}
        with mock.patch.object(auth, "registered_hooks", return_value=hooks):
            patcher = user_found(found=False)
            try:
                self.assertIsNone(auth._current_access("user-1", "vehicle-1", NOW))
            finally:
                patcher.stop()
            patcher = user_found()
            try:
                with mock.patch.object(auth, "roles_for", return_value=frozenset()):
                    self.assertIsNone(auth._current_access("user-1", "vehicle-1", NOW))
            finally:
                patcher.stop()
        asked.assert_not_called()


class CrewRecipientsTests(SimpleTestCase):
    def test_no_vehicle_means_no_crew_and_no_hook_call(self):
        asked = mock.Mock(side_effect=AssertionError("asked"))
        with mock.patch.object(recipients, "registered_hooks", asked):
            self.assertEqual(recipients._crew(SimpleNamespace(), None), [])
            self.assertEqual(recipients._crew(SimpleNamespace(), ""), [])
        asked.assert_not_called()

    def test_the_crew_comes_from_the_registered_hook_for_the_receipt(self):
        receipt = SimpleNamespace(organization_id="org-1", recorded_at="when")
        seen = []

        def vehicle_crew(given, vehicle_id):
            seen.append((given, vehicle_id))
            return ["a", "b"]

        hooks = {"VEHICLE_CREW": vehicle_crew}
        with mock.patch.object(recipients, "registered_hooks", return_value=hooks):
            self.assertEqual(recipients._crew(receipt, "vehicle-1"), ["a", "b"])
        self.assertEqual(seen, [(receipt, "vehicle-1")])


class LoadedAuthorizerTests(SimpleTestCase):
    def test_an_error_raised_by_a_loaded_authorizer_still_propagates(self):
        # Only loading is fail-closed here; a loaded authorizer's own failure is not swallowed.
        def broken(*args):
            raise RuntimeError("authorizer failed")

        patcher = user_found()
        self.addCleanup(patcher.stop)
        with (
            mock.patch.object(auth, "roles_for", return_value=ALL_ROLES),
            mock.patch.object(auth, "registered_hooks", return_value={"vehicle": broken}),
            self.assertRaises(RuntimeError),
        ):
            auth._current_access("user-1", "vehicle-1", NOW)
