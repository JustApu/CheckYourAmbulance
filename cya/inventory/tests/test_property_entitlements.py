"""Issuance policies and entitlements (SPEC 10.13 PROP-13, PROP-6, IAZ-2, IAZ-5, AC-52(7); issue
#618)."""

import datetime
import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.apps import apps
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import assignment as assignments
from cya.inventory import entitlement_views as pages
from cya.inventory import entitlements, recipients, stock
from cya.inventory import property as assets
from cya.inventory.assignment_views import my_property
from cya.inventory.entitlements import LineSpec
from cya.inventory.models import (
    EligibilityGroup,
    EligibilityMembership,
    IssuanceException,
    IssuanceTemplate,
    IssuanceTemplateLine,
    LedgerTransaction,
    PropertyAssignment,
    Recipient,
    SizePreference,
)
from cya.inventory.property_views import property_list
from cya.inventory.tests.test_property import MONITOR, PropertyCase
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.inventory.tests.test_property_quantities import QuantityCase
from cya.inventory.threshold_views import replenishment
from cya.routing.modules import INVENTORY, test_agency_modules


class EntitlementMixin:
    def make_group(self, name="Synthetic paramedics", actor=None, **kwargs):
        kwargs.setdefault("revision", 0)
        return self.invoke(entitlements.set_group, actor, name=name, **kwargs).body["group_id"]

    def member(self, group_id, member=True, recipient=None, actor=None):
        return self.invoke(
            entitlements.set_member,
            actor,
            group_id=group_id,
            recipient_id=recipient or self.person,
            member=member,
        )

    def entry(self, item_id=None, **kwargs):
        values = {"item_id": item_id or self.item_id, "required": True, "quantity": 1}
        return LineSpec(**{**values, **kwargs})

    def template(self, *lines, name="Synthetic issue", actor=None, **kwargs):
        kwargs.setdefault("revision", 0)
        return self.invoke(
            entitlements.set_template, actor, name=name, lines=list(lines), **kwargs
        ).body["template_id"]

    def except_line(self, template_id, kind, actor=None, **kwargs):
        values = {
            "recipient_id": self.person,
            "item_id": self.item_id,
            "reason": "Synthetic reason",
            **kwargs,
        }
        return self.invoke(
            entitlements.grant_exception, actor, template_id=template_id, kind=kind, **values
        ).body["exception_id"]

    def revoke(self, exception_id, actor=None, reason="Synthetic end"):
        return self.invoke(
            entitlements.revoke_exception, actor, exception_id=exception_id, reason=reason
        )

    def size(self, actor=None, **kwargs):
        values = {"recipient_id": self.person, "item_id": self.item_id, "revision": 0, **kwargs}
        return self.invoke(entitlements.set_size, actor, **values)

    def rows(self, user=None, recipient=None, days=0):
        """The recipient's entitlements as ``user`` sees them, ``days`` from now."""
        person = Recipient.objects.get(pk=recipient or self.person)
        today = stock.agency_today(self.org) + datetime.timedelta(days=days)
        access = assets.Access(user or self.admin)
        with test_agency_modules({INVENTORY}):
            return entitlements.Book(self.org, access, recipient_ids=[person.pk], today=today).of(
                person
            )

    def state(self, **kwargs):
        (row,) = self.rows(**kwargs)
        return (row.status, row.has, row.due, row.allowed, row.suggested)

    def code_of(self, call, *args, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            call(*args, **kwargs)
        return raised.exception.reason_code

    def link(self, user=None):
        """A recipient record for a user's own account."""
        return self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Crew Member", "kind": "PERSON", "external": False},
            user_id=str((user or self.crew).pk),
        ).body["recipient_id"]


class PolicyCommandTests(EntitlementMixin, AssignmentCase):
    def test_the_migration_is_not_reversed_over_data(self):
        rules = import_module("cya.inventory.migrations.0014_issuance_entitlement_rules")
        editor = SimpleNamespace(connection=connection)
        rules.refuse_reverse_with_rows(apps, editor)
        self.make_group()
        with self.assertRaisesMessage(RuntimeError, "cannot reverse while issuance policies"):
            rules.refuse_reverse_with_rows(apps, editor)

    def test_a_group_keeps_every_version_and_every_change_of_its_members(self):
        group_id = self.make_group(description="First")
        self.make_group("Synthetic medics", group_id=group_id, revision=1)
        self.member(group_id)
        self.member(group_id, False)
        self.member(group_id)
        current = entitlements.groups_of(str(self.org.pk))[group_id]
        self.assertEqual((current.name, current.revision), ("Synthetic medics", 2))
        self.assertEqual(EligibilityGroup.objects.count(), 2)
        self.assertEqual(
            list(
                EligibilityMembership.objects.order_by("sequence").values_list("member", flat=True)
            ),
            [True, False, True],
        )
        self.assertEqual(AuditEvent.objects.filter(target_type="ELIGIBILITY_GROUP").count(), 5)

    def test_group_changes_are_refused(self):
        group_id = self.make_group()
        for values, code in (
            ({"name": " "}, "INVALID_NAME"),
            ({"name": "x" * 201}, "INVALID_NAME"),
            ({"name": 5}, "INVALID_NAME"),
            ({"description": None}, "INVALID_DESCRIPTION"),
            ({"name": "SYNTHETIC PARAMEDICS"}, "NAME_IN_USE"),
            ({"name": "Other", "revision": 1}, "INVALID_REVISION"),
            ({"name": "Other", "revision": True}, "INVALID_REVISION"),
            ({"group_id": group_id, "revision": 1}, "NO_CHANGE"),
            ({"group_id": group_id, "revision": 2}, "STALE_REVISION"),
            ({"group_id": group_id, "revision": 1, "active": "yes"}, "INVALID_ACTIVE_STATE"),
            ({"group_id": str(uuid4()), "revision": 1, "name": "Other"}, "GROUP_NOT_FOUND"),
            ({"group_id": "nonsense", "revision": 1}, "GROUP_NOT_FOUND"),
        ):
            with self.subTest(values=values):
                self.assertEqual(self.code_of(self.make_group, **values), code)
        self.assertEqual(self.code_of(self.member, group_id, False), "NO_CHANGE")
        self.assertEqual(self.code_of(self.member, group_id, "yes"), "INVALID_MEMBER")
        self.assertEqual(
            self.code_of(self.member, group_id, recipient=str(uuid4())), "RECIPIENT_NOT_FOUND"
        )
        self.make_group(group_id=group_id, revision=1, active=False)
        self.assertEqual(self.code_of(self.member, group_id), "GROUP_INACTIVE")
        # An inactive one's name is free again.
        self.make_group()

    def test_a_template_keeps_every_version_with_its_lines(self):
        template_id = self.template(self.entry(quantity=2, replacement_days=30))
        self.template(
            self.entry(quantity=3, return_policy="DAYS", return_days=10),
            template_id=template_id,
            revision=1,
        )
        self.assertEqual(
            list(
                IssuanceTemplateLine.objects.order_by("template__revision").values_list(
                    "quantity", "replacement_days", "return_policy", "return_days"
                )
            ),
            [(2, 30, None, None), (3, None, "DAYS", 10)],
        )
        self.assertEqual(self.rows()[0].allowed, 3)

    def test_template_changes_are_refused(self):
        plain = self.create_item(name="Synthetic gauze", internal_id="SYN-GAUZE-618")
        sized = self.create_item(**{**MONITOR, "internal_id": "SYN-SIZED", "name": "Sized"})
        variant_id = self.add_variant(sized, "SYN-MON-L", {"size": "L"})
        foreign = str(uuid4())
        for lines, code in (
            ([self.entry(foreign)], "ITEM_NOT_FOUND"),
            ([self.entry("nonsense")], "ITEM_NOT_FOUND"),
            ([self.entry(plain)], "ITEM_NOT_ASSIGNABLE"),
            ([self.entry(variant_id=foreign)], "VARIANT_NOT_FOUND"),
            ([self.entry(quantity=0)], "INVALID_QUANTITY"),
            ([self.entry(quantity=True)], "INVALID_QUANTITY"),
            ([self.entry(quantity=10_001)], "INVALID_QUANTITY"),
            ([self.entry(replacement_days=0)], "INVALID_REPLACEMENT"),
            ([self.entry(return_policy="DAYS")], "INVALID_RETURN_POLICY"),
            ([self.entry(return_policy="SOMEDAY")], "INVALID_RETURN_POLICY"),
            ([self.entry(return_policy="INDEFINITE", return_days=3)], "INVALID_RETURN_POLICY"),
            ([self.entry(return_days=3)], "INVALID_RETURN_POLICY"),
            ([self.entry(required=1)], "INVALID_LINE"),
            ([self.entry(), self.entry(required=False)], "ITEM_LISTED_TWICE"),
            ([self.entry(sized), self.entry(sized, variant_id=variant_id)], "ITEM_LISTED_TWICE"),
            ([self.entry()] * 101, "TOO_MANY_LINES"),
        ):
            with self.subTest(code=code, lines=lines[:2]):
                self.assertEqual(self.code_of(self.template, *lines), code)
        self.assertEqual(self.code_of(self.template, group_id=foreign), "GROUP_NOT_FOUND")
        template_id = self.template(self.entry())
        again = {"template_id": template_id, "revision": 1}
        self.assertEqual(self.code_of(self.template, self.entry(), **again), "NO_CHANGE")
        self.assertEqual(self.code_of(self.template, self.entry()), "NAME_IN_USE")
        group_id = self.make_group()
        self.make_group(group_id=group_id, revision=1, active=False)
        self.assertEqual(
            self.code_of(self.template, name="Other", group_id=group_id), "GROUP_INACTIVE"
        )

    def test_setting_up_needs_inventory_settings_at_the_root(self):
        group_id, template_id = self.make_group(), self.template(self.entry())
        self.allow("property", role="CREW")
        for call in (
            lambda: self.make_group("Other", self.crew),
            lambda: self.member(group_id, actor=self.crew),
            lambda: self.template(name="Other", actor=self.crew),
            lambda: self.template(actor=self.crew, template_id=template_id, revision=1),
        ):
            with self.assertRaises(CommandDenied):
                call()
        self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), 4)
        self.assertEqual(EligibilityGroup.objects.count(), 1)

    def test_changing_members_also_needs_the_directory(self):
        group_id = self.make_group()
        self.member(group_id)
        self.allow("inventory_settings", role="CREW")
        for recipient, member in ((self.unit, True), (self.person, False), (str(uuid4()), True)):
            with self.subTest(member=member), self.assertRaises(CommandDenied):
                self.member(group_id, member, recipient=recipient, actor=self.crew)
        self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), 3)
        self.assertEqual(EligibilityMembership.objects.count(), 1)
        # The settings themselves need no directory grant.
        self.make_group("Synthetic medics", self.crew, group_id=group_id, revision=1)
        self.allow("directory", role="CREW")
        self.member(group_id, False, actor=self.crew)
        self.assertEqual(EligibilityMembership.objects.count(), 2)

    def test_a_replay_changes_nothing_more(self):
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first, again = [
                entitlements.set_template(revision=0, name="Once", lines=[self.entry()], **context)
                for _ in range(2)
            ]
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(IssuanceTemplate.objects.count(), 1)
        self.assertEqual(IssuanceTemplateLine.objects.count(), 1)

    def test_two_changes_at_once_leave_one_next_version(self):
        template_id = self.template(self.entry())

        def run(quantity):
            try:
                self.template(self.entry(quantity=quantity), template_id=template_id, revision=1)
                return "done"
            except CommandRefused as error:
                return error.reason_code
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            results = sorted(pool.map(run, (2, 3)))
        self.assertEqual(results, ["STALE_REVISION", "done"])
        self.assertEqual(IssuanceTemplate.objects.count(), 2)

    def test_the_database_refuses_direct_writes(self):
        group_id = self.make_group()
        self.member(group_id)
        template_id = self.template(self.entry())
        self.except_line(template_id, "WAIVED")
        self.size(size="L")
        for model in (
            EligibilityGroup,
            EligibilityMembership,
            IssuanceTemplate,
            IssuanceTemplateLine,
            IssuanceException,
        ):
            with self.subTest(model=model.__name__):
                row = model.objects.first()
                for write in (
                    lambda model=model, row=row: model.objects.filter(pk=row.pk).update(
                        recorded_at=row.recorded_at
                    ),
                    lambda model=model, row=row: model.objects.filter(pk=row.pk)._raw_delete(
                        "default"
                    ),
                    # A copy under the finished command that wrote the first one.
                    lambda model=model, row=row: self.copy(model, row),
                ):
                    with self.assertRaises(DatabaseError), transaction.atomic():
                        write()
        other = self.create_item_id()
        for change in (
            {"item_id": other, "revision": 2},
            {"recipient_id": self.unit, "revision": 2},
            {"size": "M"},
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                SizePreference.objects.update(**change)

    def create_item_id(self):
        return self.create_item(name="Synthetic other", internal_id="SYN-OTHER-618")

    def copy(self, model, row):
        row = model.objects.get(pk=row.pk)
        row.pk = str(uuid4())
        row.save(force_insert=True)


class EntitlementTests(EntitlementMixin, AssignmentCase):
    def test_a_new_person_is_suggested_what_their_templates_list(self):
        group_id = self.make_group()
        self.template(self.entry(quantity=2), name="Medic issue", group_id=group_id)
        self.assertEqual(self.rows(), [])
        self.member(group_id)
        self.assertEqual(self.state(), ("MISSING", 0, 0, 2, 2))
        self.template(self.entry(required=False), name="Everyone")
        self.assertEqual([row.status for row in self.rows()], ["OPTIONAL", "MISSING"])
        # Reading suggests; it never assigns (PROP-13).
        self.assertFalse(PropertyAssignment.objects.exists())

    def test_everyone_is_the_agencys_own_people(self):
        self.template(self.entry())
        self.assertEqual(self.rows(recipient=self.unit), [])
        group_id = self.make_group()
        self.member(group_id, recipient=self.unit)
        self.template(self.entry(), name="Partner issue", group_id=group_id)
        self.assertEqual(len(self.rows(recipient=self.unit)), 1)

    def test_inactive_groups_and_templates_apply_to_nobody(self):
        group_id = self.make_group()
        self.member(group_id)
        template_id = self.template(self.entry(), group_id=group_id)
        self.assertEqual(len(self.rows()), 1)
        self.make_group(group_id=group_id, revision=1, active=False)
        self.assertEqual(self.rows(), [])
        self.make_group(group_id=group_id, revision=2, active=True)
        self.template(
            self.entry(), template_id=template_id, revision=1, group_id=group_id, active=False
        )
        self.assertEqual(self.rows(), [])

    def test_what_they_have_counts_until_it_is_returned(self):
        self.template(self.entry())
        assignment_id = self.assign(kind="INDEFINITE")
        self.assertEqual(self.state(), ("MET", 1, 0, 1, 0))
        # A returned assignment is closed and no longer counts.
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.state(), ("MISSING", 0, 0, 1, 1))

    def test_a_permanent_issue_counts(self):
        self.template(self.entry())
        self.assign(kind="PERMANENT")
        self.assertEqual(self.state(), ("MET", 1, 0, 1, 0))

    def test_an_old_issue_may_be_replaced_and_is_no_longer_over_the_limit(self):
        self.template(self.entry(replacement_days=30))
        self.assign(kind="PERMANENT")
        self.assertEqual(self.state(days=29), ("MET", 1, 0, 1, 0))
        self.assertEqual(self.state(days=30), ("REPLACEMENT_DUE", 1, 1, 1, 1))

    def test_more_than_the_limit_is_reported(self):
        self.template(self.entry())
        self.assign(kind="INDEFINITE")
        self.assign(self.add(values={"asset_tag": "B-1", "serial_number": "B-1"}), kind="PERMANENT")
        self.assertEqual(self.state(), ("OVER", 2, 0, 1, 0))

    def test_each_exception_changes_one_persons_line(self):
        template_id = self.template(self.entry(replacement_days=30))
        other = self.recipient("Synthetic other medic")
        extra = self.except_line(template_id, "EXTRA", quantity=2)
        self.assertEqual(self.state(), ("MISSING", 0, 0, 3, 3))
        self.assertEqual(self.rows()[0].missing, 1)
        self.assertEqual(self.state(recipient=other), ("MISSING", 0, 0, 1, 1))
        self.revoke(extra)
        self.assertEqual(self.state(), ("MISSING", 0, 0, 1, 1))
        waived = self.except_line(template_id, "WAIVED")
        self.assertEqual(self.state(), ("WAIVED", 0, 0, 1, 0))
        self.revoke(waived)
        self.assertEqual(self.code_of(self.revoke, waived), "EXCEPTION_REVOKED")
        self.assertEqual(IssuanceException.objects.count(), 4)

    def test_an_early_replacement_is_of_what_they_had_then(self):
        template_id = self.template(self.entry(replacement_days=30))
        self.assign(kind="PERMANENT")
        self.except_line(template_id, "EARLY")
        self.assertEqual(self.state(), ("REPLACEMENT_DUE", 1, 1, 1, 1))
        self.assign(self.add(values={"asset_tag": "B-1", "serial_number": "B-1"}), kind="PERMANENT")
        self.assertEqual(self.state(), ("MET", 2, 1, 1, 0))

    def test_an_exception_ends_after_its_last_day(self):
        template_id = self.template(self.entry())
        self.except_line(template_id, "WAIVED", ends_on=str(stock.agency_today(self.org)))
        self.assertEqual(self.state()[0], "WAIVED")
        self.assertEqual(self.state(days=1)[0], "MISSING")

    def test_exceptions_are_refused(self):
        template_id = self.template(self.entry())
        optional = self.template(self.entry(required=False), name="Optional")
        yesterday = str(stock.agency_today(self.org) - datetime.timedelta(days=1))
        for kind, values, code in (
            ("FREE", {}, "INVALID_KIND"),
            ("EXTRA", {}, "INVALID_QUANTITY"),
            ("EXTRA", {"quantity": 0}, "INVALID_QUANTITY"),
            ("WAIVED", {"quantity": 1}, "INVALID_QUANTITY"),
            ("WAIVED", {"reason": " "}, "REASON_REQUIRED"),
            ("WAIVED", {"ends_on": "soon"}, "INVALID_ENDS_ON"),
            ("WAIVED", {"ends_on": yesterday}, "INVALID_ENDS_ON"),
            ("EARLY", {}, "NO_REPLACEMENT_INTERVAL"),
            ("WAIVED", {"item_id": str(uuid4())}, "LINE_NOT_FOUND"),
            ("WAIVED", {"recipient_id": str(uuid4())}, "RECIPIENT_NOT_FOUND"),
        ):
            with self.subTest(kind=kind, values=values):
                self.assertEqual(self.code_of(self.except_line, template_id, kind, **values), code)
        self.assertEqual(self.code_of(self.except_line, optional, "WAIVED"), "LINE_OPTIONAL")
        self.assertEqual(
            self.code_of(self.except_line, str(uuid4()), "WAIVED"), "TEMPLATE_NOT_FOUND"
        )
        self.assertEqual(self.code_of(self.revoke, str(uuid4())), "EXCEPTION_NOT_FOUND")
        with self.assertRaises(CommandDenied):
            self.except_line(template_id, "WAIVED", self.crew)
        granted = self.except_line(template_id, "WAIVED")
        with self.assertRaises(CommandDenied):
            self.revoke(granted, self.crew)

    def test_property_at_another_location_is_neither_counted_nor_told(self):
        """IAZ-5: a manager of one station learns nothing about what another issued."""
        self.template(self.entry(quantity=2))
        elsewhere = self.add(
            values={"asset_tag": "B-1", "serial_number": "B-1"}, home=self.other_station
        )
        self.assign(kind="INDEFINITE")
        self.assign(elsewhere, kind="INDEFINITE")
        self.allow("property", self.station, role="CREW")
        self.assertEqual(self.state(), ("MET", 2, 0, 2, 0))
        self.assertEqual(self.state(user=self.crew), ("MISSING", 1, 0, 2, 1))

    def test_the_number_of_queries_does_not_grow_with_the_people(self):
        self.template(self.entry())
        people = [self.person]

        def count():
            with self.assertNumQueriesRecorded() as recorded:
                book = entitlements.Book(self.org, assets.Access(self.admin), recipient_ids=people)
                for person in Recipient.objects.filter(pk__in=people):
                    book.of(person)
            return len(recorded)

        self.assign(kind="INDEFINITE")
        before = count()
        for number in range(3):
            people.append(self.recipient(f"Synthetic person {number}"))
            asset = self.add(values={"asset_tag": f"Q-{number}", "serial_number": f"Q-{number}"})
            self.assign(asset, kind="INDEFINITE", assignee_id=people[-1])
        self.assertEqual(count(), before)

    def assertNumQueriesRecorded(self):
        from django.test.utils import CaptureQueriesContext

        return CaptureQueriesContext(connection)


class ReturnPolicyTests(EntitlementMixin, AssignmentCase):
    def terms(self, assignment_id):
        row = PropertyAssignment.objects.get(pk=assignment_id)
        return (row.kind, row.return_policy, row.return_policy_days, row.policy_overridden)

    def test_a_template_replaces_the_items_default_policy(self):
        self.policy("ITEM", "INDEFINITE", item_id=self.item_id)
        group_id = self.make_group()
        self.template(self.entry(return_policy="DAYS", return_days=10), group_id=group_id)
        first = self.assign()
        self.assertEqual(self.terms(first), ("INDEFINITE", "INDEFINITE", None, False))
        self.act(assignments.return_assignment, first)
        self.member(group_id)
        second = self.assign()
        self.assertEqual(self.terms(second), ("TEMPORARY", "DAYS", 10, False))
        self.act(assignments.return_assignment, second)
        # Other terms than the template's are an override and need a reason (PROP-6).
        self.assertEqual(self.assign_refused(kind="INDEFINITE"), "OVERRIDE_REASON_REQUIRED")
        third = self.assign(kind="INDEFINITE", override_reason="Synthetic")
        self.assertEqual(self.terms(third), ("INDEFINITE", "DAYS", 10, True))

    def test_templates_that_disagree_leave_the_items_default(self):
        self.policy("ITEM", "INDEFINITE", item_id=self.item_id)
        self.template(self.entry(return_policy="DAYS", return_days=10), name="One")
        self.template(self.entry(return_policy="NEVER_RETURNED"), name="Two")
        self.assertEqual(self.terms(self.assign())[:2], ("INDEFINITE", "INDEFINITE"))

    def test_only_a_recipient_has_a_template(self):
        self.policy("ITEM", "INDEFINITE", item_id=self.item_id)
        self.template(self.entry(return_policy="DAYS", return_days=10))
        assignment_id = self.assign(assignee_kind="LOCATION", assignee_id=self.other_station)
        self.assertEqual(self.terms(assignment_id)[:2], ("INDEFINITE", "INDEFINITE"))


class SizeTests(EntitlementMixin, PropertyCase):
    def setUp(self):
        super().setUp()
        self.large = self.add_variant(self.item_id, "SYN-MON-L", {"size": "Large"})
        self.small = self.add_variant(self.item_id, "SYN-MON-S", {"size": "Small"})
        self.own = self.link()

    def test_the_preferred_variant_is_offered(self):
        self.template(self.entry())
        self.assertIsNone(self.rows()[0].variant)
        self.size(variant_id=self.large)
        self.assertEqual(self.rows()[0].variant.pk, self.large)
        self.size(revision=1, size=" small ")
        self.assertEqual(self.rows()[0].variant.pk, self.small)
        self.size(revision=2, size="Tall")
        self.assertIsNone(self.rows()[0].variant)
        self.size(revision=3)
        self.assertEqual(SizePreference.objects.get().revision, 4)

    def test_a_size_that_fits_two_variants_offers_neither(self):
        self.add_variant(self.item_id, "SYN-MON-L2", {"size": "Large", "color": "Red"})
        self.template(self.entry())
        self.size(size="large")
        self.assertIsNone(self.rows()[0].variant)

    def test_only_a_property_manager_and_the_person_may_set_it(self):
        self.size(self.crew, recipient_id=self.own, size="L")
        for recipient in (self.person, str(uuid4())):
            with self.assertRaises(CommandDenied):
                self.size(self.crew, recipient_id=recipient, size="L")
        self.allow("property", self.station, role="CREW")
        self.size(self.crew, size="L")
        self.assertEqual(
            self.code_of(self.size, self.crew, recipient_id=str(uuid4()), size="L"),
            "RECIPIENT_NOT_FOUND",
        )

    def test_the_audit_trail_does_not_say_the_size(self):
        self.size(size="Synthetic-secret-size")
        self.size(revision=1, variant_id=self.large)
        written = json.dumps(
            [
                *AuditEvent.objects.values_list("prior_snapshot", "new_snapshot"),
                *CommandReceipt.objects.filter(command_type=entitlements.SIZE_SET).values_list(
                    "response_body"
                ),
            ],
            default=str,
        )
        self.assertNotIn("Synthetic-secret-size", written)
        audited = AuditEvent.objects.filter(target_type="SIZE_PREFERENCE")
        self.assertEqual(audited.count(), 2)
        self.assertNotIn(self.large, json.dumps(list(audited.values_list("new_snapshot"))))

    def test_sizes_are_refused(self):
        other = self.create_item(
            name="Synthetic vest", internal_id="SYN-V", **{"tracking_mode": "INDIVIDUAL"}
        )
        foreign = self.add_variant(other, "SYN-V-1", {"size": "M"})
        for values, code in (
            ({"size": "x" * 101}, "INVALID_SIZE"),
            ({"size": None}, "INVALID_SIZE"),
            ({"size": "L", "variant_id": self.large}, "INVALID_SIZE"),
            ({"variant_id": foreign}, "VARIANT_NOT_FOUND"),
            ({"item_id": str(uuid4()), "size": "L"}, "ITEM_NOT_FOUND"),
            ({"revision": 1, "size": "L"}, "STALE_REVISION"),
            ({"revision": -1, "size": "L"}, "INVALID_REVISION"),
            ({}, "NO_CHANGE"),
        ):
            with self.subTest(values=values):
                self.assertEqual(self.code_of(self.size, **values), code)


class DemandTests(EntitlementMixin, QuantityCase):
    def template_line(self, **kwargs):
        return LineSpec(**{"item_id": self.item_id, "required": True, "quantity": 5, **kwargs})

    def demand(self, user=None):
        with test_agency_modules({INVENTORY}):
            return [
                (row.item.pk, row.needed, row.usable, row.short)
                for row in entitlements.anticipated_demand(user or self.admin)
            ]

    def test_what_people_lack_is_compared_with_usable_stock(self):
        self.assertEqual(self.demand(), [])
        self.template(self.template_line(quantity=20), name="One")
        self.template(self.template_line(quantity=25), name="Two")
        # Two templates that ask for the same thing ask for it once.
        self.assertEqual(self.demand(), [(self.item_id, 25, 22, 3)])
        posted = LedgerTransaction.objects.count()
        self.assign_quantity(8)
        self.assertEqual(self.demand(), [(self.item_id, 17, 14, 3)])
        # Only the assignment posted anything: nothing is issued or bought by itself.
        self.assertEqual(LedgerTransaction.objects.count(), posted + 1)

    def test_optional_and_waived_items_are_no_demand(self):
        self.template(self.template_line(required=False), name="One")
        template_id = self.template(self.template_line(), name="Two")
        self.except_line(template_id, "WAIVED")
        self.assertEqual(self.demand(), [])

    def test_demand_needs_property_and_stock_of_the_whole_agency(self):
        self.template(self.template_line())
        self.assertFalse(entitlements.may_see_demand(self.crew))
        self.assertEqual(self.demand(self.crew), [])

    def test_a_quantity_counts_what_is_outstanding_and_kept(self):
        self.template(self.template_line(quantity=8))
        assignment_id = self.assign_quantity(8)["assignment_id"]
        self.issue(assignment_id, quantity=3)
        self.give_back(assignment_id, quantity=2)
        self.assertEqual(self.state(), ("MISSING", 6, 0, 8, 2))

    def test_the_replenishment_page_shows_it_only_with_both_permissions(self):
        self.template(self.template_line(quantity=30))
        request = RequestFactory().get("/inventory/replenishment/")
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            self.assertContains(replenishment(request), "Needed for people")
            with mock.patch.object(entitlements, "may_see_demand", return_value=False):
                self.assertNotContains(replenishment(request), "Needed for people")

    def test_a_suggestion_fills_in_the_assign_form(self):
        self.template(self.template_line(quantity=4))
        (row,) = self.rows()
        person = Recipient.objects.get(pk=self.person)
        link = pages._describe(row, person, stock.agency_today(self.org)).link
        request = RequestFactory().get(link)
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            page = property_list(request)
        self.assertContains(page, f'<option value="{self.item_id}" selected>')
        self.assertContains(page, f'<option value="{self.person}" selected>')
        self.assertContains(page, 'min="1" step="1" required value="4"')


class EntitlementPageTests(EntitlementMixin, AssignmentCase):
    def call(self, view, user=None, data=None, query=None, operation=None, **kwargs):
        factory = RequestFactory()
        if data is None:
            request = factory.get("/inventory/synthetic/", query or {})
        else:
            request = factory.post(
                "/inventory/synthetic/", {"operation_id": operation or str(uuid4()), **data}
            )
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_group_is_run_from_its_pages(self):
        self.assertContains(self.call(pages.group_list), "No group yet")
        made = self.call(pages.group_list, data={"name": "Synthetic crew"})
        self.assertEqual(made.status_code, 302)
        group_id = entitlements.groups_of(str(self.org.pk)).popitem()[0]
        self.assertIn(group_id, made["Location"])
        again = self.call(pages.group_list, data={"name": "synthetic crew"})
        self.assertContains(again, "already has this name", status_code=409)

        def post(**data):
            return self.call(pages.group_detail, data=data, group_id=group_id)

        self.assertEqual(post(action="add", recipient_id=self.person).status_code, 302)
        page = self.call(pages.group_detail, group_id=group_id)
        self.assertContains(page, "Remove Synthetic Medic")
        self.assertContains(self.call(pages.group_list), "1 active member")
        self.assertEqual(post(action="remove", recipient_id=self.person).status_code, 302)
        self.assertEqual(post(action="save", revision="1", name="New").status_code, 302)
        self.assertFalse(entitlements.groups_of(str(self.org.pk))[group_id].active)
        for bad in ({"action": "add", "recipient_id": "x"}, {"action": "save"}, {}):
            self.assertEqual(post(**bad).status_code, 400)
        for missing in (str(uuid4()), "nonsense"):
            with self.assertRaises(Http404):
                self.call(pages.group_detail, group_id=missing)

    def test_a_template_is_run_from_its_pages(self):
        group_id = self.make_group()
        made = self.call(pages.template_list, data={"name": "Issue", "group_id": group_id})
        self.assertEqual(made.status_code, 302)
        template_id = entitlements.templates_of(str(self.org.pk)).popitem()[0]
        self.assertContains(self.call(pages.template_list), "Synthetic paramedics")

        def post(operation=None, **data):
            return self.call(
                pages.template_detail, data=data, operation=operation, template_id=template_id
            )

        line = {"required": "1", "quantity": "2", "replacement_days": "", "return_policy": ""}
        add = {"action": "add_line", "revision": "1", "item": self.item_id, **line}
        operation = str(uuid4())
        self.assertEqual(post(operation, **add).status_code, 302)
        # The same form sent twice asks for the same version, so it is a replay.
        self.assertEqual(post(operation, **add).status_code, 302)
        self.assertEqual(IssuanceTemplate.objects.count(), 2)
        self.assertContains(post(**add), "Someone else changed this", status_code=409)
        change = {**line, "quantity": "3", "return_policy": "DAYS", "return_days": "9"}
        self.assertEqual(
            post(action="change_line", revision="2", line_number="1", **change).status_code, 302
        )
        page = self.call(pages.template_detail, template_id=template_id)
        self.assertContains(page, 'value="9"')
        self.assertContains(page, "Version 3")
        for bad in (
            {"action": "change_line", "revision": "3", "line_number": "2", **line},
            {"action": "remove_line", "revision": "3", "line_number": "0"},
            {"action": "unknown", "revision": "3"},
            {"action": "add_line", "revision": "3", "item": "x", **line},
            {"revision": "x"},
        ):
            self.assertEqual(post(**bad).status_code, 400)
        wrong = {**line, "quantity": "many"}
        self.assertContains(
            post(action="change_line", revision="3", line_number="1", **wrong),
            "Enter a quantity",
            status_code=409,
        )
        self.assertEqual(
            post(action="save", revision="3", name="Issue", active="1").status_code, 302
        )
        self.assertIsNone(entitlements.templates_of(str(self.org.pk))[template_id].group_id)
        self.assertEqual(post(action="remove_line", revision="4", line_number="1").status_code, 302)
        self.assertFalse(entitlements.templates_of(str(self.org.pk))[template_id].lines.exists())

    def test_a_persons_page_suggests_and_records_exceptions_and_sizes(self):
        template_id = self.template(self.entry(quantity=2, return_policy="DAYS", return_days=5))
        due = stock.agency_today(self.org) + datetime.timedelta(days=5)
        page = self.call(pages.recipient_entitlements, recipient_id=self.person)
        self.assertContains(page, "Issue 2 of")
        self.assertContains(page, f"due {due.isoformat()}")

        def post(**data):
            return self.call(pages.recipient_entitlements, data=data, recipient_id=self.person)

        key = f"{template_id}:{self.item_id}:"
        grant = {"action": "grant", "line": key, "reason": "Synthetic reason"}
        self.assertEqual(post(**grant, kind="EXTRA", quantity="1").status_code, 302)
        self.assertEqual(self.rows()[0].allowed, 3)
        exception_id = str(IssuanceException.objects.get().pk)
        self.assertContains(
            post(**grant, kind="EXTRA", quantity=""), "Enter a quantity", status_code=409
        )
        self.assertEqual(
            post(action="revoke", exception_id=exception_id, reason="Done").status_code, 302
        )
        page = self.call(pages.recipient_entitlements, recipient_id=self.person)
        self.assertContains(page, "Ended by")
        self.assertEqual(
            post(action="size", item_id=self.item_id, revision="0", size="XL").status_code, 302
        )
        self.assertContains(
            self.call(pages.recipient_entitlements, recipient_id=self.person), 'value="XL"'
        )
        for bad in ({}, {"action": "grant", "line": "x"}, {"action": "size", "item_id": "x"}):
            self.assertEqual(post(**bad).status_code, 400)
        for missing in (str(uuid4()), "nonsense"):
            with self.assertRaises(Http404):
                self.call(pages.recipient_entitlements, recipient_id=missing)

    def test_the_list_reports_who_lacks_what(self):
        page = self.call(pages.entitlement_list)
        self.assertContains(page, "No issuance template is active yet")
        self.template(self.entry())
        page = self.call(pages.entitlement_list, query={"q": "medic", "offset": "x"})
        self.assertContains(page, "Synthetic Medic")
        self.assertNotContains(page, "Synthetic Unit")
        self.assertContains(page, "<td>No</td>")
        self.assign(kind="INDEFINITE")
        page = self.call(pages.entitlement_list, query={"q": "medic"})
        self.assertContains(page, "<td>Yes</td>")

    def test_a_person_sees_and_sets_only_their_own_sizes(self):
        self.assertContains(self.call(pages.my_sizes, self.crew), "not linked")
        self.assertEqual(self.call(pages.my_sizes, self.crew, data={}).status_code, 403)
        own = self.link()
        self.size(size="Someone-elses")
        self.assertContains(self.call(pages.my_sizes, self.crew), "Nothing you may be issued")
        self.template(self.entry())
        data = {"item_id": self.item_id, "revision": "0", "size": "Mine"}
        saved = self.call(pages.my_sizes, self.crew, data={**data, "recipient_id": self.person})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(SizePreference.objects.get(recipient_id=own).size, "Mine")
        page = self.call(pages.my_sizes, self.crew)
        self.assertContains(page, 'value="Mine"')
        self.assertNotContains(page, "Someone-elses")
        self.assertContains(self.call(my_property, self.crew), "Your sizes")

    def test_a_group_page_names_people_only_with_the_directory(self):
        group_id = self.make_group()
        self.member(group_id)
        self.allow("inventory_settings", role="CREW")
        page = self.call(pages.group_detail, self.crew, group_id=group_id)
        self.assertContains(page, "needs access to the recipient directory")
        for hidden in (
            "Synthetic Medic",
            "Synthetic Unit",
            self.person,
            self.unit,
            "Person to add",
        ):
            self.assertNotContains(page, hidden)
        add = {"action": "add", "recipient_id": self.unit}
        refused = self.call(pages.group_detail, self.crew, data=add, group_id=group_id)
        self.assertEqual(refused.status_code, 403)
        save = {"action": "save", "revision": "1", "name": "Synthetic medics", "active": "1"}
        saved = self.call(pages.group_detail, self.crew, data=save, group_id=group_id)
        self.assertEqual(saved.status_code, 302)
        self.allow("directory", role="CREW")
        page = self.call(pages.group_detail, self.crew, group_id=group_id)
        self.assertContains(page, "Remove Synthetic Medic")
        self.assertContains(page, "Synthetic Unit")

    def test_each_page_needs_its_permission(self):
        group_id, template_id = self.make_group(), self.template(self.entry())
        for view, kwargs in (
            (pages.group_list, {}),
            (pages.group_detail, {"group_id": group_id}),
            (pages.template_list, {}),
            (pages.template_detail, {"template_id": template_id}),
            (pages.entitlement_list, {}),
            (pages.recipient_entitlements, {"recipient_id": self.person}),
        ):
            with self.subTest(view=view.__name__):
                self.assertEqual(self.call(view, self.crew, **kwargs).status_code, 403)
                if view is not pages.entitlement_list:  # it takes no form
                    refused = self.call(view, self.crew, data={}, **kwargs)
                    self.assertEqual(refused.status_code, 403)

    def test_an_outage_reads_as_unavailable(self):
        group_id, template_id = self.make_group(), self.template(self.entry())
        self.link()
        for view, broken, kwargs in (
            (pages.group_list, "groups_of", {}),
            (pages.group_detail, "memberships", {"group_id": group_id}),
            (pages.template_list, "templates_of", {}),
            (pages.template_detail, "groups_of", {"template_id": template_id}),
            (pages.entitlement_list, "Book", {}),
            (pages.recipient_entitlements, "entitlements_of", {"recipient_id": self.person}),
            (pages.my_sizes, "items_for", {"user": self.crew}),
        ):
            with (
                self.subTest(view=view.__name__),
                mock.patch.object(entitlements, broken, side_effect=DatabaseError),
            ):
                self.assertEqual(self.call(view, **kwargs).status_code, 503)
