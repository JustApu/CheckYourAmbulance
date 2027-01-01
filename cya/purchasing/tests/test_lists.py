"""Categories, cost centers, projects and purchasing locations (SPEC 20.0.0 PAL-1, PAL-3, PAL-4)."""

import threading
from unittest import mock
from uuid import uuid4

from django.db import connections

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.purchasing import lists
from cya.purchasing.lists import ValueText
from cya.purchasing.models import (
    LIST_KINDS,
    MAX_ADDRESS,
    MAX_NAME,
    PurchasingListValue,
    PurchasingListValueVersion,
)
from cya.purchasing.tests.support import ADDRESS, PurchasingCase
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, VEHICLE_CHECKS
from cya.testing.agency_case import other_agency


class ListTests(PurchasingCase):
    def test_every_list_is_optional_and_starts_empty(self):
        self.assertEqual(self.values(), {})

    def test_values_are_nested_and_shown_in_order_with_those_above(self):
        fall = self.add("PROJECT", "  Open   house ")
        food = self.add("PROJECT", "Food", fall)
        self.add("PROJECT", "award night")
        self.add("CATEGORY", "Training")
        self.assertEqual(
            [value.path for value in self.values("PROJECT").values()],
            ["award night", "Open house", "Open house / Food"],
        )
        self.assertEqual([v.kind for v in self.values().values()][0], "CATEGORY")
        self.assertEqual((self.values()[food].depth, self.values()[food].revision), (2, 1))

    def test_a_name_is_used_once_in_a_place_while_it_is_in_use(self):
        first = self.add("COST_CENTER", "Training")
        self.refused("NAME_IN_USE", self.add, "COST_CENTER", "TRAINING")
        self.add("COST_CENTER", "Training", first)
        self.add("CATEGORY", "Training")
        old = self.add("COST_CENTER", "Operations")
        self.retire(old)
        new = self.add("COST_CENTER", "operations")
        self.refused("NAME_IN_USE", self.restore, old)
        self.refused("NAME_IN_USE", self.change, new, name="training")
        # Its own name in another case is only a change of the name.
        self.change(new, name="Operations")

    def test_a_rename_keeps_the_history(self):
        value = self.add("CATEGORY", "Medical")
        self.change(value, name="Medical supplies")
        self.retire(value)
        self.restore(value)
        rows = lists.history(self.organization_id, value)
        self.assertEqual(
            [(row.revision, row.event, row.name, row.active) for row in rows],
            [
                (4, "RESTORED", "Medical supplies", True),
                (3, "RETIRED", "Medical supplies", False),
                (2, "CHANGED", "Medical supplies", True),
                (1, "CREATED", "Medical", True),
            ],
        )
        self.assertEqual({row.actor_user_id for row in rows}, {self.admin.pk})
        event = AuditEvent.objects.get(action=lists.VALUE_CHANGE, outcome="SUCCEEDED")
        self.assertEqual(event.prior_snapshot["values"]["name"], "Medical")
        self.assertEqual(event.new_snapshot["values"]["name"], "Medical supplies")

    def test_nothing_in_use_stands_under_a_retired_value(self):
        top = self.add("PROJECT", "Grant")
        under = self.add("PROJECT", "Year 1", top)
        self.refused("VALUES_BENEATH", self.retire, top)
        self.retire(under)
        self.retire(top)
        self.refused("PARENT_RETIRED", self.restore, under)
        self.refused("PARENT_RETIRED", self.add, "PROJECT", "Year 2", top)
        other = self.add("PROJECT", "Year 3")
        self.refused("PARENT_RETIRED", self.change, other, parent_id=top)
        self.restore(top)
        self.restore(under)

    def test_a_retired_value_is_restored_before_it_is_changed(self):
        value = self.add("CATEGORY", "Fuel")
        self.retire(value)
        self.refused("VALUE_RETIRED", self.change, value, name="Gas")
        self.refused("VALUE_RETIRED", self.retire, value)
        self.restore(value)
        self.refused("NO_CHANGE", self.restore, value)
        self.refused("NO_CHANGE", self.change, value)

    def test_a_value_is_never_beneath_itself_or_in_another_list(self):
        top = self.add("PROJECT", "A")
        middle = self.add("PROJECT", "B", top)
        low = self.add("PROJECT", "C", middle)
        for parent in (top, middle, low):
            self.refused("PARENT_BENEATH", self.change, top, parent_id=parent)
        category = self.add("CATEGORY", "D")
        self.refused("PARENT_NOT_FOUND", self.add, "PROJECT", "E", category)
        self.refused("PARENT_NOT_FOUND", self.add, "PROJECT", "E", str(uuid4()))
        refusal = self.refused("INVALID_VALUE", self.add, "PROJECT", "E", "top")
        self.assertEqual(refusal.field, "parent")

    def test_a_list_has_at_most_five_levels_with_what_is_moved_along(self):
        above = None
        for name in "ABCDE":
            above = self.add("PROJECT", name, above)
        self.refused("TOO_DEEP", self.add, "PROJECT", "F", above)
        other = self.add("PROJECT", "X")
        beneath = self.add("PROJECT", "Y", other)
        fourth = self.values()[above].text.parent_id
        self.refused("TOO_DEEP", self.change, other, parent_id=fourth)
        # A retired value keeps its place, so it counts as well.
        self.retire(beneath)
        self.refused("TOO_DEEP", self.change, other, parent_id=fourth)
        self.change(other, parent_id=self.values()[fourth].text.parent_id)

    def test_a_list_has_a_limit_of_values_in_use(self):
        first = self.add("CATEGORY", "A")
        self.add("CATEGORY", "B")
        with mock.patch.object(lists, "MAX_ACTIVE", 2):
            self.refused("LIST_FULL", self.add, "CATEGORY", "C")
            self.add("PROJECT", "C")
            self.retire(first)
            self.add("CATEGORY", "C")
            self.refused("LIST_FULL", self.restore, first)

    def test_only_a_purchasing_location_has_a_delivery_address_and_always(self):
        """PAL-4."""
        place = self.add("LOCATION", "Station 2", address="  1 Example St \r\n\r\n Springfield ")
        self.assertEqual(self.values()[place].text.address, "1 Example St\nSpringfield")
        for address in ("", " \n ", "x" * (MAX_ADDRESS + 1), "a\x00", None):
            with self.subTest(address=address):
                refusal = self.refused(
                    "INVALID_VALUE", self.add, "LOCATION", "Station 3", address=address
                )
                self.assertEqual(refusal.field, "address")
        self.refused("INVALID_VALUE", self.add, "CATEGORY", "Fuel", address=ADDRESS)
        self.refused("INVALID_VALUE", self.add, "CATEGORY", "Fuel", storage_location_id=place)

    def test_what_is_entered_is_checked(self):
        for name in ("", "  ", "x" * (MAX_NAME + 1), "a\x00b", None, 7):
            with self.subTest(name=name):
                refusal = self.refused("INVALID_VALUE", self.add, "CATEGORY", name)
                self.assertEqual(refusal.field, "name")
        self.refused("INVALID_VALUE", self.add, "SOMETHING", "Fuel")
        self.refused("INVALID_VALUE", self.do, lists.create_value, kind="CATEGORY", text="Fuel")
        value = self.add("CATEGORY", "Fuel")
        for revision in (True, "1", None):
            with self.subTest(revision=revision):
                self.refused(
                    "INVALID_VALUE",
                    self.do,
                    lists.retire_value,
                    value_id=value,
                    expected_revision=revision,
                )

    def test_a_change_made_on_an_old_page_is_refused(self):
        value = self.add("CATEGORY", "Fuel")
        self.change(value, name="Gas")
        self.refused("STALE_VALUE", self.change, value, 1, name="Diesel")
        self.refused("STALE_VALUE", self.retire, value, 1)

    def test_a_repeated_request_adds_one_value(self):
        context = self.context()
        values = {"kind": "CATEGORY", "text": ValueText("Fuel")}
        first = lists.create_value(**values, **context)
        again = lists.create_value(**values, **context)
        self.assertEqual((again.body, again.replayed), (first.body, True))
        self.assertEqual(PurchasingListValue.objects.count(), 1)
        self.assertEqual(PurchasingListValueVersion.objects.count(), 1)

    def test_only_settings_managers_change_a_list_and_refusals_are_audited(self):
        """PAZ-1, PAZ-5; the grants themselves are issue #623's."""
        value = self.add("CATEGORY", "Fuel")
        for user in (self.crew, self.supervisor):
            for command, values in (
                (lists.create_value, {"kind": "CATEGORY", "text": ValueText("Food")}),
                (
                    lists.change_value,
                    {"value_id": value, "expected_revision": 1, "text": ValueText("Gas")},
                ),
                (lists.retire_value, {"value_id": value, "expected_revision": 1}),
                (lists.restore_value, {"value_id": value, "expected_revision": 1}),
            ):
                with self.subTest(user=user.email, command=command.__name__):
                    denied = AuditEvent.objects.filter(outcome="DENIED", actor_user=user)
                    before = denied.count()
                    with self.assertRaises(CommandDenied):
                        self.do(command, actor=user, **values)
                    self.assertEqual(denied.count(), before + 1)
        self.assertEqual(self.values()[value].revision, 1)

    def test_no_command_runs_while_the_agency_lacks_the_module(self):
        """AC-63(2): in every other combination that this test tries, and the data stays."""
        value = self.add("CATEGORY", "Fuel")
        for others in ((INVENTORY,), (VEHICLE_CHECKS, INVENTORY, EQUIPMENT_MAINTENANCE)):
            with self.subTest(modules=others), self.having(*others):
                before = CommandReceipt.objects.count()
                with self.assertRaises((CommandDenied, CommandRefused)):
                    self.do(lists.retire_value, value_id=value, expected_revision=1)
                self.assertEqual(CommandReceipt.objects.count(), before)
        self.assertEqual(self.values()[value].name, "Fuel")

    def test_another_agency_has_lists_of_its_own(self):
        value = self.add("CATEGORY", "Fuel")
        other, user = other_agency()
        self.assertEqual(lists.current_values(str(other.pk)), {})
        self.assertEqual(lists.history(str(other.pk), value), [])
        foreign = {**self.context(user), "organization_id": str(other.pk)}
        from cya.routing.modules import test_agency_modules

        with test_agency_modules(self.modules, agency_id=str(other.pk)):
            for command, values in (
                (lists.retire_value, {"value_id": value, "expected_revision": 1}),
                (
                    lists.change_value,
                    {"value_id": value, "expected_revision": 1, "text": ValueText("Gas")},
                ),
            ):
                self.refused("VALUE_NOT_FOUND", command, **values, **foreign)
            self.refused(
                "PARENT_NOT_FOUND",
                lists.create_value,
                kind="CATEGORY",
                text=ValueText("Diesel", value),
                **foreign,
            )

    def test_of_two_values_added_at_once_with_one_name_one_is_kept(self):
        barrier, codes = threading.Barrier(2), {}

        def run(place):
            try:
                barrier.wait(timeout=20)
                with self.having(*self.modules):
                    self.add("CATEGORY", "Fuel")
            except CommandRefused as refusal:
                codes[place] = refusal.reason_code
            except Exception as error:
                codes[place] = repr(error)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(place,)) for place in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(list(codes.values()), ["NAME_IN_USE"])
        self.assertEqual(len(self.values()), 1)

    def test_every_list_works_the_same(self):
        for kind in LIST_KINDS:
            with self.subTest(kind=kind):
                value = self.add(kind, "One")
                self.change(value, name="Two")
                self.retire(value)
                self.restore(value)
                self.assertEqual(self.values(kind)[value].name, "Two")
