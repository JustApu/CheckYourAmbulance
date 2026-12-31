"""Maintenance permission groups and their changes (SPEC 19.0.0 MAZ-1 to MAZ-3, AC-58)."""

import threading

from django.db import DatabaseError, connections, transaction

from cya.accounts.models import Organization
from cya.authorization.commands import change_role, change_roles, set_user_active
from cya.authorization.custom_roles import (
    assign_custom_role,
    create_custom_role,
    retire_custom_role,
)
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance.access import current_grants, has_group, module_groups, user_groups
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.grants import SET_COMMAND, set_role_groups
from cya.maintenance.models import MaintenanceGrant
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup

BOTH = frozenset({VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE})


class GrantCase(InventoryAuditCleanup, AgencyCase):
    modules = BOTH

    def setUp(self):
        super().setUp()
        for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
            bootstrap_maintenance_access(str(self.org.pk), module)
        self.enterContext(test_agency_modules(self.modules))
        self.enterContext(test_agency_modules(self.modules, agency_id=str(self.org.pk)))

    def groups_of(self, module, role_id):
        return {
            g
            for g, holders in current_grants(str(self.org.pk), module).items()
            if role_id in holders
        }

    def set_groups(self, module, role_id, *groups, actor=None, context=None, expected=None):
        return set_role_groups(
            module=module,
            role_id=role_id,
            expected_groups=self.groups_of(module, role_id) if expected is None else expected,
            groups=groups,
            **(context or self.context(actor)),
        )

    def custom_role(self, name="Synthetic mechanics"):
        return create_custom_role(name=name, **self.context()).body["custom_role_id"]

    def assert_refused(self, code, command, **values):
        with self.assertRaises(CommandRefused) as caught:
            command(**values, **self.context())
        self.assertEqual(caught.exception.reason_code, code)


class StartingGrantTests(GrantCase):
    def test_the_starting_grants_are_the_specs_table(self):
        """MAZ-2, AC-58(1)."""
        every = {"view", "record_work", "manage_rules", "costs", "contracts"}
        table = {
            VEHICLE_MAINTENANCE: {
                "ADMINISTRATOR": every,
                "VEHICLE_OFFICER": {"view", "record_work", "manage_rules"},
                "SUPERVISOR": {"view"},
                "SUPPLY_OFFICER": set(),
                "CREW": set(),
            },
            EQUIPMENT_MAINTENANCE: {
                "ADMINISTRATOR": every | {"manage_equipment", "check_equipment", "manage_checks"},
                "VEHICLE_OFFICER": {"check_equipment"},
                "SUPERVISOR": {"view", "check_equipment", "manage_checks"},
                "SUPPLY_OFFICER": {"check_equipment"},
                "CREW": {"check_equipment"},
            },
        }
        for module, roles in table.items():
            for role, groups in roles.items():
                with self.subTest(module=module, role=role):
                    self.assertEqual(self.groups_of(module, role), groups)
        self.assertEqual(user_groups(self.admin, VEHICLE_MAINTENANCE), every)
        self.assertEqual(
            user_groups(self.supervisor, EQUIPMENT_MAINTENANCE),
            {"view", "check_equipment", "manage_checks"},
        )
        self.assertEqual(user_groups(self.crew, VEHICLE_MAINTENANCE), frozenset())

    def test_a_replay_writes_nothing_and_undoes_no_change(self):
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR")
        before = MaintenanceGrant.objects.count()
        bootstrap_maintenance_access(str(self.org.pk), VEHICLE_MAINTENANCE)
        self.assertEqual(MaintenanceGrant.objects.count(), before)
        self.assertEqual(user_groups(self.supervisor, VEHICLE_MAINTENANCE), frozenset())


class GrantCommandTests(GrantCase):
    def test_a_custom_role_gets_its_groups_and_view_in_that_module_only(self):
        """AC-58(3)."""
        role = self.custom_role()
        assign_custom_role(
            custom_role_id=role, user_id=str(self.crew.pk), assigned=True, **self.context()
        )
        self.set_groups(EQUIPMENT_MAINTENANCE, role, "record_work")
        self.assertEqual(
            user_groups(self.crew, EQUIPMENT_MAINTENANCE),
            {"view", "record_work", "check_equipment"},  # the last from the role Crew
        )
        self.assertEqual(user_groups(self.crew, VEHICLE_MAINTENANCE), frozenset())
        self.set_groups(EQUIPMENT_MAINTENANCE, role)
        self.assertFalse(has_group(self.crew, EQUIPMENT_MAINTENANCE, "view"))

    def test_one_save_is_one_audited_change_and_its_revisions_are_kept(self):
        first = self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "costs", "contracts")
        self.assertEqual(first.body["groups"], ["contracts", "costs", "view"])
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "contracts")
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "contracts", "costs")
        rows = MaintenanceGrant.objects.filter(
            module=VEHICLE_MAINTENANCE, built_in_role="SUPERVISOR", group="costs"
        )
        self.assertEqual(
            list(rows.order_by("revision").values_list("revision", "effect")),
            [(1, "ALLOW"), (2, "NONE"), (3, "ALLOW")],
        )
        self.assertEqual(CommandReceipt.objects.filter(command_type=SET_COMMAND).count(), 3)
        audit = AuditEvent.objects.filter(action=SET_COMMAND, outcome="SUCCEEDED")
        self.assertEqual(audit.count(), 3)
        row = rows.first()
        for change in (lambda: rows.filter(pk=row.pk).update(effect="NONE"), row.delete):
            with self.assertRaises(DatabaseError), transaction.atomic():
                change()

    def test_the_same_operation_is_recorded_once(self):
        context, expected = self.context(), {"view"}
        first, again = (
            self.set_groups(
                VEHICLE_MAINTENANCE, "SUPERVISOR", "costs", context=context, expected=expected
            )
            for _ in range(2)
        )
        self.assertEqual((again.replayed, again.body), (True, first.body))
        self.assertEqual(CommandReceipt.objects.filter(command_type=SET_COMMAND).count(), 1)

    def test_a_selection_made_on_an_old_page_is_refused(self):
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "costs")
        with self.assertRaises(CommandRefused) as caught:
            self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "contracts", expected={"view"})
        self.assertEqual(caught.exception.reason_code, "STALE_GROUPS")
        self.assertEqual(self.groups_of(VEHICLE_MAINTENANCE, "SUPERVISOR"), {"view", "costs"})

    def test_only_an_administrator_changes_grants(self):
        for actor in (self.supervisor, self.crew):
            with self.subTest(actor=actor.pk), self.assertRaises(CommandDenied):
                self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", "costs", actor=actor)
            self.assertTrue(AuditEvent.objects.filter(actor_user=actor, outcome="DENIED").exists())
        self.assertEqual(self.groups_of(VEHICLE_MAINTENANCE, "SUPERVISOR"), {"view"})

    def test_invalid_and_foreign_input_is_refused(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        cases = (
            ("INVALID_GRANT", {"module": "inventory"}),
            ("INVALID_GRANT", {"groups": ["manage_equipment"]}),
            ("INVALID_GRANT", {"groups": ["costs", "costs"]}),
            ("INVALID_GRANT", {"expected_groups": ["everything"]}),
            ("NO_CHANGE", {"groups": ["view"]}),
            ("CUSTOM_ROLE_NOT_FOUND", {"role_id": str(other.pk), "expected_groups": []}),
        )
        for code, change in cases:
            values = {
                "module": VEHICLE_MAINTENANCE,
                "role_id": "SUPERVISOR",
                "expected_groups": ["view"],
                "groups": ["costs"],
                **change,
            }
            with self.subTest(change=change):
                self.assert_refused(code, set_role_groups, **values)
        with self.assertRaises(ValueError):
            self.set_groups(VEHICLE_MAINTENANCE, "OWNER", "costs")

    def test_a_module_the_agency_lacks_gives_nothing_and_refuses_changes(self):
        """AC-57(3), MNT-11."""
        only = {VEHICLE_MAINTENANCE}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            self.assertEqual(user_groups(self.admin, EQUIPMENT_MAINTENANCE), frozenset())
            with self.assertRaises(CommandDenied):
                self.set_groups(EQUIPMENT_MAINTENANCE, "SUPERVISOR", "costs")
        # Its grants are kept for when it returns.
        self.assertTrue(has_group(self.admin, EQUIPMENT_MAINTENANCE, "costs"))


class LastFullHolderTests(GrantCase):
    """MAZ-3, AC-58(4): some active user keeps every group of each module."""

    CODE = "LAST_MAINTENANCE_ACCESS"

    def test_taking_a_group_from_the_last_full_holder_is_refused(self):
        for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
            held = self.groups_of(module, "ADMINISTRATOR")
            with self.subTest(module=module):
                self.assert_refused(
                    self.CODE,
                    set_role_groups,
                    module=module,
                    role_id="ADMINISTRATOR",
                    expected_groups=held,
                    groups=held - {"costs"},
                )

    def leave_administrators_without_costs(self):
        held = self.groups_of(VEHICLE_MAINTENANCE, "ADMINISTRATOR")
        self.set_groups(VEHICLE_MAINTENANCE, "ADMINISTRATOR", *held - {"costs"})

    def give_administrators_everything(self):
        self.set_groups(VEHICLE_MAINTENANCE, "ADMINISTRATOR", *module_groups(VEHICLE_MAINTENANCE))

    def custom_holder(self):
        """The crew member holds everything through a custom role; Administrators no longer do."""
        role = self.custom_role()
        self.set_groups(VEHICLE_MAINTENANCE, role, *module_groups(VEHICLE_MAINTENANCE))
        assign_custom_role(
            custom_role_id=role, user_id=str(self.crew.pk), assigned=True, **self.context()
        )
        self.leave_administrators_without_costs()
        return role

    def test_the_last_holders_custom_role_stays(self):
        role = self.custom_holder()
        self.assert_refused(self.CODE, retire_custom_role, role_id=role)
        self.assert_refused(
            self.CODE,
            assign_custom_role,
            custom_role_id=role,
            user_id=str(self.crew.pk),
            assigned=False,
        )
        self.give_administrators_everything()
        retire_custom_role(role_id=role, **self.context())

    def test_the_last_holder_stays_active(self):
        self.custom_holder()
        target = {"target_id": str(self.crew.pk), "active": False}
        self.assert_refused(self.CODE, set_user_active, **target)
        self.give_administrators_everything()
        set_user_active(**target, **self.context())

    def test_the_last_holders_built_in_role_stays(self):
        """Only the supervisor's role gives everything, so it cannot be taken from them."""
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", *module_groups(VEHICLE_MAINTENANCE))
        self.leave_administrators_without_costs()
        target = str(self.supervisor.pk)
        self.assert_refused(
            self.CODE, change_role, target_id=target, role="SUPERVISOR", action="REVOKE"
        )
        self.assert_refused(
            self.CODE,
            change_roles,
            target_id=target,
            expected_roles=["CREW", "SUPERVISOR"],
            selected_roles=["CREW"],
        )
        self.give_administrators_everything()
        change_role(target_id=target, role="SUPERVISOR", action="REVOKE", **self.context())

    def test_two_changes_at_once_never_leave_nobody(self):
        """The organization lock makes the second change see the first (MAZ-3)."""
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", *module_groups(VEHICLE_MAINTENANCE))
        barrier, outcomes = threading.Barrier(2), []

        def take(role):
            try:
                with (
                    test_agency_modules(BOTH),
                    test_agency_modules(BOTH, agency_id=str(self.org.pk)),
                ):
                    held = module_groups(VEHICLE_MAINTENANCE)
                    barrier.wait(10)
                    set_role_groups(
                        module=VEHICLE_MAINTENANCE,
                        role_id=role,
                        expected_groups=held,
                        groups=set(held) - {"costs"},
                        **self.context(),
                    )
                outcomes.append("SAVED")
            except CommandRefused as refusal:
                outcomes.append(refusal.reason_code)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=take, args=(role,)) for role in ("ADMINISTRATOR", "SUPERVISOR")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(outcomes), [self.CODE, "SAVED"])
