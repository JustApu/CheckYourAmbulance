"""The groups for equipment checks, their gate and their policy (SPEC 22.0.0 §2.1d, MAZ-1 to
MAZ-6, AC-58(1), issue #832)."""

import threading
import time
from http import HTTPStatus
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import DatabaseError, connections, transaction
from django.http import Http404, HttpResponse
from django.test import RequestFactory, SimpleTestCase

from cya.accounts.models import Organization
from cya.authorization.commands import change_role
from cya.authorization.custom_roles import assign_custom_role, retire_custom_role
from cya.authorization.persistence import current_custom_role_ids
from cya.authorization.policy import POLICY
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import bootstrap, grants
from cya.maintenance.access import module_groups, user_groups, with_included
from cya.maintenance.bootstrap import bootstrap_maintenance_access, grant_check_groups
from cya.maintenance.check_gate import equipment_checks_open, equipment_checks_page
from cya.maintenance.check_policy import (
    ACTIONS,
    ADMINISTRATOR,
    ADMINISTRATOR_FOR_OTHERS,
    AUTHOR,
    AUTHOR_OR_MANAGE,
    CHECK,
    MANAGE,
    CheckAccess,
    check_access,
)
from cya.maintenance.grants import set_role_groups
from cya.maintenance.models import MaintenanceGrant
from cya.maintenance.tests.test_grants import BOTH, GrantCase
from cya.routing.module_changes import record_starting_grants
from cya.routing.modules import (
    CHECK_SETTINGS,
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    has_module,
    test_agency_modules,
)
from cya.testing.equipment_checks import open_equipment_checks

CHECKS = {"check_equipment", "manage_checks"}
OLDER = {"view", "record_work", "manage_rules", "costs", "contracts", "manage_equipment"}
# The actions that MAZ-6 names itself; every other one is a §3.3 row.
OWN_ACTIONS = {
    "see_equipment_checks",
    "be_assigned_deficiency",
    "set_up_equipment_checks",
    "set_equipment_service_status",
}


def allowed(access, *, author_id="someone-else"):
    return {action for action in ACTIONS if access.may(action, author_id=author_id)}


def actions(*rules):
    return {action for action, rule in ACTIONS.items() if rule in rules}


class IncludedGroupsTests(SimpleTestCase):
    def test_what_each_group_includes(self):
        """MAZ-1: the two new groups do not bring view."""
        self.assertEqual(with_included(()), frozenset())
        self.assertEqual(with_included({"check_equipment"}), {"check_equipment"})
        self.assertEqual(with_included({"manage_checks"}), CHECKS)
        for group in OLDER:
            with self.subTest(group=group):
                self.assertEqual(with_included({group}), {group, "view"})
        self.assertEqual(with_included({"manage_checks", "costs"}), {*CHECKS, "costs", "view"})


class PolicyTests(SimpleTestCase):
    """MAZ-6 without a database: the rules, and that they follow §3.3."""

    def test_each_listed_action_follows_its_row(self):
        """Crew's cell gives check equipment, Supervisor's manage checks, and a row that only an
        Administrator has keeps that role."""
        for action, rule in ACTIONS.items():
            if action in OWN_ACTIONS:
                self.assertNotIn(action, POLICY)
                continue
            crew, supervisor, _supply, _vehicle, administrator = POLICY[action]
            with self.subTest(action=action):
                if crew in ("own_only", "author_only"):
                    expected = AUTHOR_OR_MANAGE if supervisor == "allow" else AUTHOR
                elif crew == "allow":
                    expected = CHECK
                elif supervisor == "allow":
                    expected = MANAGE
                else:
                    self.assertEqual((crew, supervisor), ("deny", "deny"))
                    expected = {
                        "allow": ADMINISTRATOR,
                        "other_only": ADMINISTRATOR_FOR_OTHERS,
                    }[administrator]
                self.assertEqual(rule, expected)

    def test_the_author_of_a_check_or_photo(self):
        checker = CheckAccess("me", frozenset({"check_equipment"}), False)
        manager = CheckAccess("me", with_included({"manage_checks"}), False)
        administrator = CheckAccess("me", with_included({"manage_checks"}), True)
        for access in (checker, manager, administrator):
            self.assertTrue(access.may("correct_check", author_id="me"))
            # Only the author, whatever else the person has (COR-1).
            self.assertFalse(access.may("correct_check", author_id="other"))
            self.assertFalse(access.may("correct_check"))
        self.assertTrue(checker.may("remove_deficiency_photo", author_id="me"))
        self.assertFalse(checker.may("remove_deficiency_photo", author_id="other"))
        self.assertTrue(manager.may("remove_deficiency_photo", author_id="other"))
        self.assertTrue(administrator.may("invalidate_others_check", author_id="other"))
        self.assertFalse(administrator.may("invalidate_others_check", author_id="me"))
        self.assertFalse(administrator.may("invalidate_others_check"))
        self.assertFalse(manager.may("invalidate_others_check", author_id="other"))

    def test_an_administrator_needs_a_group_that_shows_the_record(self):
        for groups, shown in ((set(), False), ({"view"}, True), ({"check_equipment"}, True)):
            access = CheckAccess("me", frozenset(groups), True)
            with self.subTest(groups=groups):
                self.assertEqual(access.may("explicit_deficiency_close"), shown)
                self.assertEqual(access.may("see_equipment_checks"), shown)

    def test_an_unknown_action_is_an_error(self):
        access = CheckAccess("me", with_included({"manage_checks"}), True)
        for action in ("enter_own_paper_record", "", None):
            with self.subTest(action=action), self.assertRaises(ValueError):
                access.may(action)


class SharedSettingsGateTests(SimpleTestCase):
    def test_the_shared_check_settings_follow_this_gate(self):
        """EQC-17, §2.1d: the real switch, as ``cya.maintenance.apps`` registers it."""
        for is_open in (False, True):
            with self.subTest(is_open=is_open), open_equipment_checks(is_open):
                self.assertIs(has_module({EQUIPMENT_MAINTENANCE}, CHECK_SETTINGS), is_open)
                self.assertTrue(has_module({VEHICLE_CHECKS}, CHECK_SETTINGS))
                self.assertTrue(has_module({VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE}, CHECK_SETTINGS))
                self.assertFalse(has_module({VEHICLE_MAINTENANCE}, CHECK_SETTINGS))


class ClosedGateTests(GrantCase):
    """§2.1d: until equipment checks are delivered, nothing of them shows."""

    def test_the_groups_do_not_exist(self):
        self.assertFalse(equipment_checks_open())
        self.assertEqual(set(module_groups(EQUIPMENT_MAINTENANCE)), OLDER)
        self.assertFalse(MaintenanceGrant.objects.filter(group__in=CHECKS).exists())
        for group in CHECKS:
            for change in ({"groups": [group]}, {"expected_groups": ["view", group]}):
                values = {"expected_groups": ["view"], "groups": ["costs"], **change}
                with self.subTest(change=change), self.assertRaises(CommandRefused) as caught:
                    set_role_groups(
                        module=EQUIPMENT_MAINTENANCE,
                        role_id="SUPERVISOR",
                        **values,
                        **self.context(),
                    )
                self.assertEqual(caught.exception.reason_code, "INVALID_GRANT")

    def test_nobody_may_do_anything(self):
        for user in (self.admin, self.supervisor, self.crew):
            for author in (None, str(user.pk), "someone-else"):
                self.assertEqual(allowed(check_access(user), author_id=author), set())

    def test_groups_given_while_it_was_open_count_for_nothing(self):
        """Also not for "someone keeps every group" (MAZ-3), nor for a later change."""
        with open_equipment_checks():
            self.set_groups(EQUIPMENT_MAINTENANCE, "SUPERVISOR", "view", "manage_checks")
            self.assertEqual(user_groups(self.supervisor, EQUIPMENT_MAINTENANCE), {"view", *CHECKS})
        self.assertEqual(user_groups(self.supervisor, EQUIPMENT_MAINTENANCE), {"view"})
        self.set_groups(EQUIPMENT_MAINTENANCE, "SUPERVISOR", "costs")
        held = self.groups_of(EQUIPMENT_MAINTENANCE, "ADMINISTRATOR")
        self.assertEqual(held, OLDER)
        with self.assertRaises(CommandRefused) as caught:
            self.set_groups(EQUIPMENT_MAINTENANCE, "ADMINISTRATOR", *held - {"costs"})
        self.assertEqual(caught.exception.reason_code, "LAST_MAINTENANCE_ACCESS")
        with open_equipment_checks():
            self.assertEqual(
                user_groups(self.supervisor, EQUIPMENT_MAINTENANCE), {"view", "costs", *CHECKS}
            )

    def test_a_page_answers_404(self):
        page = equipment_checks_page(lambda request, asset_id: HttpResponse(asset_id))
        request = RequestFactory().get("/")
        with self.assertRaises(Http404):
            page(request, "synthetic")
        with open_equipment_checks():
            self.assertEqual(page(request, "synthetic").status_code, HTTPStatus.OK)


class OpenGateCase(GrantCase):
    def setUp(self):
        self.enterContext(open_equipment_checks())
        super().setUp()

    def role_user(self, role):
        """The crew member with this built-in role; Crew itself is what everyone here has."""
        if role != "CREW":
            change_role(target_id=str(self.crew.pk), role=role, action="GRANT", **self.context())
        return self.crew

    def custom_holder(self, *groups):
        """A crew member who has these groups through a custom role, and none through Crew."""
        role = self.custom_role()
        if groups:
            self.set_groups(EQUIPMENT_MAINTENANCE, role, *groups)
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
        assign_custom_role(
            custom_role_id=role, user_id=str(self.crew.pk), assigned=True, **self.context()
        )
        return self.crew


class OpenGateGrantTests(OpenGateCase):
    def test_the_starting_grants_are_the_specs_table(self):
        """MAZ-2, AC-58(1)."""
        table = {
            "ADMINISTRATOR": OLDER | CHECKS,
            "SUPERVISOR": {"view", *CHECKS},
            "VEHICLE_OFFICER": {"check_equipment"},
            "SUPPLY_OFFICER": {"check_equipment"},
            "CREW": {"check_equipment"},
        }
        for role, groups in table.items():
            with self.subTest(role=role):
                self.assertEqual(self.groups_of(EQUIPMENT_MAINTENANCE, role), groups)
                self.assertFalse(self.groups_of(VEHICLE_MAINTENANCE, role) & CHECKS)

    def test_a_replay_gives_nothing_twice(self):
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
        before = MaintenanceGrant.objects.count()
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        self.assertEqual(MaintenanceGrant.objects.count(), before)
        self.assertEqual(user_groups(self.crew, EQUIPMENT_MAINTENANCE), frozenset())

    def test_a_save_keeps_what_the_groups_include(self):
        role = self.custom_role()
        saved = self.set_groups(EQUIPMENT_MAINTENANCE, role, "manage_checks")
        self.assertEqual(saved.body["groups"], sorted(CHECKS))
        saved = self.set_groups(EQUIPMENT_MAINTENANCE, role, "check_equipment")
        self.assertEqual(saved.body["groups"], ["check_equipment"])
        saved = self.set_groups(EQUIPMENT_MAINTENANCE, role, "check_equipment", "record_work")
        self.assertEqual(saved.body["groups"], ["check_equipment", "record_work", "view"])

    def test_vehicle_maintenance_has_neither_group(self):
        self.assertFalse(set(module_groups(VEHICLE_MAINTENANCE)) & CHECKS)
        for group in CHECKS:
            with self.subTest(group=group):
                with self.assertRaises(CommandRefused) as caught:
                    self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", group)
                self.assertEqual(caught.exception.reason_code, "INVALID_GRANT")
                row = MaintenanceGrant.objects.filter(module=VEHICLE_MAINTENANCE).first()
                row.pk, row.group, row.built_in_role, row.revision = None, group, "CREW", 1
                with self.assertRaises(DatabaseError), transaction.atomic():
                    row.save(force_insert=True)

    def test_only_an_administrator_gives_them(self):
        for actor in (self.supervisor, self.crew):
            with self.subTest(actor=actor.pk), self.assertRaises(CommandDenied):
                self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "manage_checks", actor=actor)
            self.assertTrue(AuditEvent.objects.filter(actor_user=actor, outcome="DENIED").exists())

    def test_the_last_person_with_every_group_keeps_these_too(self):
        """MAZ-3"""
        held = self.groups_of(EQUIPMENT_MAINTENANCE, "ADMINISTRATOR")
        for group in CHECKS:
            with self.subTest(group=group), self.assertRaises(CommandRefused) as caught:
                # Without check equipment, manage checks goes too.
                kept = held - ({group} if group == "manage_checks" else CHECKS)
                self.set_groups(EQUIPMENT_MAINTENANCE, "ADMINISTRATOR", *kept)
            self.assertEqual(caught.exception.reason_code, "LAST_MAINTENANCE_ACCESS")

    def test_two_changes_at_once_never_leave_nobody(self):
        """The organization lock makes the second change see the first (MAZ-3)."""
        everything = module_groups(EQUIPMENT_MAINTENANCE)
        self.set_groups(EQUIPMENT_MAINTENANCE, "SUPERVISOR", *everything)
        barrier, outcomes = threading.Barrier(2), []

        def take(role):
            try:
                with (
                    test_agency_modules(BOTH),
                    test_agency_modules(BOTH, agency_id=str(self.org.pk)),
                ):
                    barrier.wait(10)
                    self.set_groups(
                        EQUIPMENT_MAINTENANCE,
                        role,
                        *set(everything) - {"manage_checks"},
                        expected=everything,
                    )
                outcomes.append("SAVED")
            except CommandRefused as refusal:
                outcomes.append(refusal.reason_code)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=take, args=(r,)) for r in ("ADMINISTRATOR", "SUPERVISOR")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(outcomes), ["LAST_MAINTENANCE_ACCESS", "SAVED"])


class ExistingAgencyTests(GrantCase):
    """MAZ-2: an agency that had Equipment maintenance before equipment checks opened."""

    COMMAND = "grant_equipment_check_groups"
    TABLE = {
        "ADMINISTRATOR": CHECKS,
        "SUPERVISOR": CHECKS,
        "VEHICLE_OFFICER": {"check_equipment"},
        "SUPPLY_OFFICER": {"check_equipment"},
        "CREW": {"check_equipment"},
    }

    def give(self):
        return grant_check_groups(str(self.org.pk))

    def checks_of(self, role):
        return self.groups_of(EQUIPMENT_MAINTENANCE, role) & CHECKS

    def test_the_same_roles_get_them_once(self):
        others = {role: self.groups_of(EQUIPMENT_MAINTENANCE, role) for role in self.TABLE}
        with open_equipment_checks():
            self.assertFalse(any(self.checks_of(role) for role in self.TABLE))
            result = self.give()
            self.assertEqual(result.body["grants_created"], 7)
            for role, groups in self.TABLE.items():
                with self.subTest(role=role):
                    self.assertEqual(
                        self.groups_of(EQUIPMENT_MAINTENANCE, role), others[role] | groups
                    )
            self.assertFalse(self.groups_of(VEHICLE_MAINTENANCE, "SUPERVISOR") & CHECKS)
        event = AuditEvent.objects.filter(
            service_identity="maintenance.access.bootstrap",
            job_key='["equipment-checks-opened","equipment_maintenance"]',
        ).get()
        self.assertIn(["CREW", "check_equipment"], event.new_snapshot["values"]["grants"])

    def test_a_repeat_changes_nothing_that_an_administrator_changed(self):
        with open_equipment_checks():
            self.give()
            self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
            self.set_groups(EQUIPMENT_MAINTENANCE, "VEHICLE_OFFICER", "manage_checks")
            before = MaintenanceGrant.objects.count()
            self.assertTrue(self.give().replayed)
            self.assertEqual(MaintenanceGrant.objects.count(), before)
            self.assertEqual(self.checks_of("CREW"), set())
            self.assertEqual(self.checks_of("VEHICLE_OFFICER"), CHECKS)

    def test_what_an_administrator_set_before_it_ran_stays(self):
        with open_equipment_checks():
            self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "check_equipment")
            self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
            self.give()
            self.assertEqual(self.checks_of("CREW"), set())
            self.assertEqual(self.checks_of("SUPPLY_OFFICER"), {"check_equipment"})

    def test_a_role_with_every_other_group_gets_both(self):
        """Also without a grant of view, which the others include; not one that lacks a group."""
        full, almost, retired = (self.custom_role(f"Synthetic {n}") for n in range(3))
        every_other = module_groups(EQUIPMENT_MAINTENANCE)
        self.set_groups(EQUIPMENT_MAINTENANCE, full, *every_other)
        self.set_groups(EQUIPMENT_MAINTENANCE, almost, *set(every_other) - {"contracts"})
        self.set_groups(EQUIPMENT_MAINTENANCE, retired, *every_other)
        self.set_groups(EQUIPMENT_MAINTENANCE, "SUPPLY_OFFICER", *every_other)
        retire_custom_role(role_id=retired, **self.context())
        with open_equipment_checks():
            self.assertEqual(self.give().body["grants_created"], 10)
            self.assertEqual(self.checks_of(full), CHECKS)
            self.assertEqual(self.checks_of("SUPPLY_OFFICER"), CHECKS)
            self.assertEqual(self.checks_of(almost), set())
            self.assertEqual(self.checks_of(retired), set())

    def test_nothing_is_recorded_while_equipment_checks_are_closed(self):
        """A receipt would keep the agency from getting them once they open."""
        receipts = CommandReceipt.objects.count()
        self.assertIsNone(self.give())
        with self.assertRaises(CommandError):
            call_command(self.COMMAND)
        self.assertEqual(CommandReceipt.objects.count(), receipts)
        with open_equipment_checks():
            self.assertEqual(self.give().body["grants_created"], 7)

    def test_the_command_of_the_release(self):
        with open_equipment_checks():
            for expected in ("grants=7\n", "grants=7; replayed the earlier run\n"):
                out = StringIO()
                call_command(self.COMMAND, stdout=out)
                self.assertEqual(out.getvalue(), f"{self.org.pk}: {expected}")

    def test_the_command_leaves_an_agency_without_the_module_alone(self):
        receipts = CommandReceipt.objects.count()
        out = StringIO()
        with open_equipment_checks(), test_agency_modules({VEHICLE_MAINTENANCE}):
            call_command(self.COMMAND, stdout=out)
        self.assertIn("no Equipment maintenance", out.getvalue())
        self.assertEqual(CommandReceipt.objects.count(), receipts)

    def test_an_agency_that_comes_back_gets_them(self):
        """Its first grants are from before, and a new subscription only replays them."""
        organization_id = str(self.org.pk)
        record_starting_grants(EQUIPMENT_MAINTENANCE, organization_id)
        with open_equipment_checks():
            self.assertEqual(self.checks_of("SUPERVISOR"), set())
            record_starting_grants(EQUIPMENT_MAINTENANCE, organization_id)
            self.assertEqual(self.checks_of("SUPERVISOR"), CHECKS)

    def test_twice_at_once_gives_them_once(self):
        barrier, given = threading.Barrier(2), []

        def give():
            try:
                barrier.wait(10)
                given.append(self.give().replayed)
            finally:
                connections.close_all()

        with open_equipment_checks():
            threads = [threading.Thread(target=give) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
            self.assertEqual(sorted(given), [False, True])
            self.assertEqual(self.checks_of("CREW"), {"check_equipment"})

    def race(self, first, second, reads):
        """``second`` starts while ``first`` is inside the lock; ``reads`` is what it calls there."""
        inside, waiting, done = threading.Event(), threading.Event(), {}
        real = getattr(*reads)

        def held(*args):
            inside.set()
            waiting.wait(10)
            time.sleep(0.5)  # long enough for the other one to reach the lock
            self.assertFalse(done)
            return real(*args)

        def run(call):
            try:
                if call is second:
                    inside.wait(10)
                    waiting.set()
                with (
                    test_agency_modules(BOTH),
                    test_agency_modules(BOTH, agency_id=str(self.org.pk)),
                ):
                    call()
                done[call] = "DONE"
            except CommandRefused as refusal:
                done[call] = refusal.reason_code
            finally:
                connections.close_all()

        with mock.patch.object(*reads, side_effect=held):
            threads = [threading.Thread(target=run, args=(call,)) for call in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        return done[first], done[second]

    def test_an_administrators_change_at_once_is_kept_or_asked_again(self):
        """Whoever has the lock of the agency second sees what the first one did."""
        expected = self.groups_of(EQUIPMENT_MAINTENANCE, "CREW")

        def save():
            self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "manage_checks", expected=expected)

        with open_equipment_checks():
            answers = self.race(save, self.give, (grants, "_latest"))
            self.assertEqual(answers, ("DONE", "DONE"))
            self.assertEqual(self.checks_of("CREW"), CHECKS)
            self.assertEqual(self.checks_of("SUPPLY_OFFICER"), {"check_equipment"})

    def test_an_administrators_change_after_it_is_refused_as_stale(self):
        expected = self.groups_of(EQUIPMENT_MAINTENANCE, "CREW")

        def save():
            self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "manage_checks", expected=expected)

        with open_equipment_checks():
            answers = self.race(self.give, save, (bootstrap, "starting_grants"))
            self.assertEqual(answers, ("DONE", "STALE_GROUPS"))
            self.assertEqual(self.checks_of("CREW"), {"check_equipment"})


class OpenGatePolicyTests(OpenGateCase):
    CHECKER = actions(CHECK, AUTHOR, AUTHOR_OR_MANAGE) | {"see_equipment_checks"}
    MANAGER = CHECKER | actions(MANAGE)

    def assert_may(self, user, own, others):
        access = check_access(user)
        self.assertEqual(allowed(access, author_id=str(user.pk)), own)
        self.assertEqual(allowed(access), others)

    def test_every_built_in_role_with_its_starting_grants(self):
        by_role = {
            "CREW": (self.CHECKER, self.CHECKER - actions(AUTHOR, AUTHOR_OR_MANAGE)),
            "SUPPLY_OFFICER": (self.CHECKER, self.CHECKER - actions(AUTHOR, AUTHOR_OR_MANAGE)),
            "VEHICLE_OFFICER": (self.CHECKER, self.CHECKER - actions(AUTHOR, AUTHOR_OR_MANAGE)),
            "SUPERVISOR": (self.MANAGER, self.MANAGER - actions(AUTHOR)),
            "ADMINISTRATOR": (
                self.MANAGER | actions(ADMINISTRATOR),
                set(ACTIONS) - actions(AUTHOR),
            ),
        }
        self.assert_may(self.crew, *by_role.pop("CREW"))
        for role, (own, others) in by_role.items():
            user = self.role_user(role)
            with self.subTest(role=role):
                self.assert_may(user, own, others)
            change_role(target_id=str(user.pk), role=role, action="REVOKE", **self.context())

    def test_a_custom_role_with_each_group_alone(self):
        user = self.custom_holder()
        self.assert_may(user, set(), set())
        role = next(iter(self.custom_roles_of(user)))
        for group in module_groups(EQUIPMENT_MAINTENANCE):
            self.set_groups(EQUIPMENT_MAINTENANCE, role, group)
            with self.subTest(group=group):
                if group == "check_equipment":
                    own = self.CHECKER
                    others = own - actions(AUTHOR, AUTHOR_OR_MANAGE)
                elif group == "manage_checks":
                    own, others = self.MANAGER, self.MANAGER - actions(AUTHOR)
                else:
                    own = others = {"see_equipment_checks"}
                self.assert_may(user, own, others)

    @staticmethod
    def custom_roles_of(user):
        return current_custom_role_ids(user)

    def test_check_equipment_does_not_bring_view(self):
        """MAZ-1"""
        self.assertEqual(user_groups(self.crew, EQUIPMENT_MAINTENANCE), {"check_equipment"})
        self.assertEqual(user_groups(self.crew, VEHICLE_MAINTENANCE), frozenset())

    def test_an_administrator_without_any_group_may_do_nothing(self):
        """The Administrator role alone shows no check or problem."""
        self.set_groups(EQUIPMENT_MAINTENANCE, "SUPERVISOR", *module_groups(EQUIPMENT_MAINTENANCE))
        self.set_groups(EQUIPMENT_MAINTENANCE, "ADMINISTRATOR")
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
        self.assert_may(self.admin, set(), set())

    def test_no_module_no_agency_and_no_active_person_give_nothing(self):
        only = {VEHICLE_MAINTENANCE}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            self.assert_may(self.admin, set(), set())
        self.crew.active = False
        self.assert_may(self.crew, set(), set())
        Organization.objects.filter(pk=self.org.pk).update(active=False)
        self.admin.refresh_from_db()
        self.assert_may(self.admin, set(), set())
