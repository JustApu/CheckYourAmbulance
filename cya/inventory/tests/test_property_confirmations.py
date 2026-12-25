"""Property acknowledgment and possession verification (SPEC 10.13 PROP-7, PROP-8, IAZ-2, IAZ-5,
INVM-5, OQ-99; issue #614)."""

import datetime
import io
from unittest import mock
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.db import DatabaseError, transaction
from django.test import RequestFactory
from django.utils import timezone

from cya.core.audit_commands import CommandDenied, CommandRefused, RetryLater
from cya.core.models import AuditEvent
from cya.inventory import assignment as assignments
from cya.inventory import confirmations, ledger, notices, recipients, stock
from cya.inventory.assignment_views import assignment_detail, my_property
from cya.inventory.confirmation_views import confirmation_policies
from cya.inventory.confirmations import ACKNOWLEDGMENT, POSSESSION, run_confirmations
from cya.inventory.models import (
    CatalogItem,
    PossessionVerification,
    PropertyAcknowledgment,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyConfirmationPolicy,
)
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_notifications import NoticeMixin, inventory_on
from cya.inventory.tests.test_property import MONITOR
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.notifications.models import NotificationOutbox
from cya.routing.modules import INVENTORY, test_agency_modules

REQUESTED = "inventory.property_confirmation_requested"
REMINDER = "inventory.property_confirmation_reminder"
MISSED = "inventory.property_confirmation_missed"


class ConfirmationCase(NoticeMixin, AssignmentCase):
    def setUp(self):
        super().setUp()
        self.mine = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Crew Member", "kind": "PERSON", "external": False},
            user_id=str(self.crew.pk),
        ).body["recipient_id"]

    def set_policy(self, need=ACKNOWLEDGMENT, policy="REQUIRED", actor=None, **values):
        if "category" not in values:
            values.setdefault("item_id", self.item_id)
        if policy == "REQUIRED":
            values.setdefault("respond_days", 7)
            values.setdefault("reminder_days", 3)
            if need == POSSESSION:
                values.setdefault("interval_unit", "DAYS")
                values.setdefault("interval_count", 30)
        policies = confirmations.Policies(str(self.org.pk), need)
        latest = (
            policies.category(values["category"])
            if "category" in values
            else policies.item(values["item_id"])
        )
        values.setdefault("revision", latest.revision if latest else 0)
        scope = "CATEGORY" if "category" in values else "ITEM"
        return self.invoke(
            confirmations.set_policy, actor, need=need, scope=scope, policy=policy, **values
        ).body["policy_id"]

    def policy_refused(self, **values):
        with self.assertRaises(CommandRefused) as raised:
            self.set_policy(**values)
        return raised.exception.reason_code

    def give(self, recipient=None, asset_id=None, kind="INDEFINITE", **kwargs):
        return self.assign(asset_id, assignee_id=recipient or self.mine, kind=kind, **kwargs)

    def state(self, assignment_id, need=ACKNOWLEDGMENT):
        return confirmations.state_of(PropertyAssignment.objects.get(pk=assignment_id), need)

    def steps(self, assignment_id, need=ACKNOWLEDGMENT):
        return [row.event_type for row in self.state(assignment_id, need).rows]

    def confirm(self, assignment_id, actor, need=ACKNOWLEDGMENT, **kwargs):
        kwargs.setdefault("request_id", str(self.state(assignment_id, need).request.pk))
        return self.invoke(
            confirmations.confirm, actor, assignment_id=assignment_id, need=need, **kwargs
        )

    def confirm_refused(self, *args, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.confirm(*args, **kwargs)
        return raised.exception.reason_code

    def choose(self, assignment_id, required, actor=None, **kwargs):
        kwargs.setdefault("revision", self.state(assignment_id).sequence)
        kwargs.setdefault("reason", "Synthetic reason")
        if required:
            kwargs.setdefault("respond_days", 7)
            kwargs.setdefault("reminder_days", 3)
        return self.invoke(
            confirmations.set_acknowledgment,
            actor,
            assignment_id=assignment_id,
            required=required,
            **kwargs,
        )

    def choose_refused(self, *args, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.choose(*args, **kwargs)
        return raised.exception.reason_code

    def agency_day(self, days=0):
        return stock.agency_today(self.org) + datetime.timedelta(days=days)

    def run_pass(self, days=0, **kwargs):
        """One pass of the job, ``days`` from now."""
        with inventory_on(self.org):
            return run_confirmations(
                str(self.org.pk), now=timezone.now() + datetime.timedelta(days=days), **kwargs
            )

    def call(self, view, user, path, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def sent(self, event, user):
        return NotificationOutbox.objects.filter(
            organization=self.org, event_type=event, channel="IN_APP", recipient_user=user
        ).count()


class PolicyTests(ConfirmationCase):
    def test_policies_are_versioned_and_need_inventory_settings_at_the_root(self):
        self.set_policy()
        self.set_policy(respond_days=10)
        self.set_policy(policy="NONE")
        rows = PropertyConfirmationPolicy.objects.order_by("revision")
        self.assertEqual(
            [(r.revision, r.policy, r.respond_days) for r in rows],
            [(1, "REQUIRED", 7), (2, "REQUIRED", 10), (3, "NONE", None)],
        )
        audit = AuditEvent.objects.filter(action="PROPERTY_CONFIRMATION_POLICY_SET").first()
        self.assertEqual(audit.target_type, "PROPERTY_CONFIRMATION_POLICY")
        self.allow("property", None)
        self.allow("catalog", None)
        with self.assertRaises(CommandDenied):
            self.set_policy(actor=self.supervisor)
        self.allow("inventory_settings", None)
        self.set_policy(actor=self.supervisor)

    def test_refusals(self):
        gloves = self.create_item(**{**GLOVES, "internal_id": "GLV-614"})
        cases = {
            "INVALID_NEED": {"need": "SOMETHING"},
            "INVALID_RESPOND_DAYS": {"respond_days": 0},
            "INVALID_REMINDER_DAYS": {"reminder_days": True},
            "INVALID_INTERVAL": {"interval_unit": "DAYS", "interval_count": 3},
            "INVALID_POLICY": {"policy": "NONE", "respond_days": 7},
            "INVALID_CATEGORY": {"category": " "},
            "ITEM_NOT_FOUND": {"item_id": str(uuid4())},
            "ITEM_NOT_ASSIGNABLE": {"item_id": gloves},
            "STALE_REVISION": {"revision": 4},
            "NO_CHANGE": {"policy": "NONE", "item_id": self.item_id},
        }
        for code, values in cases.items():
            with self.subTest(code=code):
                self.assertEqual(self.policy_refused(**values), code)
        for values in (
            {"interval_unit": "YEARS"},
            {"interval_count": 0},
            {"interval_count": 366},
        ):
            with self.subTest(values=values):
                self.assertEqual(self.policy_refused(need=POSSESSION, **values), "INVALID_INTERVAL")
        self.assertEqual(
            self.policy_refused(need=POSSESSION, interval_count=7, respond_days=7),
            "DEADLINE_AFTER_NEXT",
        )
        self.assertFalse(PropertyConfirmationPolicy.objects.exists())

    def test_an_items_policy_wins_and_removing_it_uncovers_the_categorys(self):
        category = "Synthetic radios"
        item_id = self.create_item(**{**MONITOR, "internal_id": "RAD-614", "category": category})
        item = CatalogItem.objects.get(pk=item_id)
        self.set_policy(category=category, respond_days=20)
        self.set_policy(item_id=item_id, respond_days=5)
        policies = confirmations.Policies(str(self.org.pk), ACKNOWLEDGMENT)
        self.assertEqual(policies.for_item(item).policy.respond_days, 5)
        self.set_policy(item_id=item_id, policy="NONE")
        policies = confirmations.Policies(str(self.org.pk), ACKNOWLEDGMENT)
        self.assertEqual(policies.for_item(item).policy.respond_days, 20)


class AcknowledgmentTests(ConfirmationCase):
    def test_a_policy_asks_for_acknowledgment_when_property_is_assigned(self):
        before = self.give()
        self.assertEqual(self.steps(before), [])
        policy_id = self.set_policy()
        # A policy does not reach back to earlier assignments.
        self.assertEqual(self.steps(before), [])
        self.act(assignments.return_assignment, before)
        assignment_id = self.give()
        state = self.state(assignment_id)
        self.assertEqual((state.open, str(state.request.policy_id)), (True, policy_id))
        self.assertEqual(
            (state.request.occurred_on, state.request.due_on, state.request.reminder_days),
            (self.agency_day(), self.agency_day(7), 3),
        )
        # Property waiting for acknowledgment is still assigned (PROP-7).
        self.assertEqual(self.history(assignment_id), ["ASSIGNED"])
        self.assertEqual(str(self.row(self.asset_id).custodian_id), self.mine)
        # The holder is asked, without a grant; no staff notice, because they can answer.
        rows = self.notices(REQUESTED)
        self.assertEqual(set(rows), {str(self.crew.pk)})
        row = rows[str(self.crew.pk)]
        self.assertEqual(row.deep_link, "/inventory/my-property/")
        self.assertEqual(
            row.payload,
            {
                "assignment_id": assignment_id,
                "need": ACKNOWLEDGMENT,
                "due_on": self.agency_day(7).isoformat(),
            },
        )
        self.assertTrue(notices.still_visible(row, self.crew))
        self.assertFalse(notices.still_visible(row, self.supervisor))

    def test_only_an_assignment_to_a_recipient_is_acknowledged(self):
        self.set_policy()
        assignment_id = self.assign(
            assignee_kind="LOCATION", assignee_id=self.other_station, kind="INDEFINITE"
        )
        self.assertEqual(self.steps(assignment_id), [])
        self.assertEqual(self.choose_refused(assignment_id, True), "NOT_A_RECIPIENT")

    def test_a_linked_user_confirms_their_own_and_nobody_else_does(self):
        self.set_policy()
        assignment_id = self.give()
        self.allow("property", self.station)
        with self.assertRaises(CommandDenied):
            self.confirm(assignment_id, self.make_user("synthetic-other"))
        self.assertEqual(
            self.confirm_refused(
                assignment_id,
                self.supervisor,
                confirmed_on=self.agency_day().isoformat(),
                evidence="Signed form",
            ),
            "THEIR_ACCOUNT_CONFIRMS",
        )
        self.assertEqual(
            self.confirm_refused(assignment_id, self.crew, evidence="mine"),
            "EVIDENCE_NOT_ALLOWED",
        )
        self.assertEqual(
            self.confirm_refused(assignment_id, self.crew, request_id=str(uuid4())),
            "REQUEST_NOT_FOUND",
        )
        self.confirm(assignment_id, self.crew)
        state = self.state(assignment_id)
        self.assertEqual(
            (state.confirmed.actor_user_id, state.confirmed.occurred_on, state.confirmed.evidence),
            (self.crew.pk, self.agency_day(), ""),
        )
        self.assertEqual(self.confirm_refused(assignment_id, self.crew), "ALREADY_CONFIRMED")
        audit = AuditEvent.objects.get(action="PROPERTY_CONFIRMATION_RECORD", outcome="SUCCEEDED")
        self.assertEqual(
            (audit.target_type, str(audit.target_id)), ("PROPERTY_ASSIGNMENT", assignment_id)
        )

    def test_staff_record_a_confirmation_for_someone_without_an_account(self):
        self.set_policy()
        assignment_id = self.give(self.person)
        self.allow("property", self.other_station)
        today = self.agency_day().isoformat()
        good = {"confirmed_on": today, "evidence": "Signed form 12, station binder"}
        with self.assertRaises(CommandDenied):
            self.confirm(assignment_id, self.supervisor, **good)
        self.allow("property", self.station)
        cases = {
            "EVIDENCE_REQUIRED": {**good, "evidence": " "},
            "INVALID_CONFIRMED_ON": {**good, "confirmed_on": None},
        }
        for code, values in cases.items():
            with self.subTest(code=code):
                self.assertEqual(
                    self.confirm_refused(assignment_id, self.supervisor, **values), code
                )
        for day in (self.agency_day(1), self.agency_day(-1), "not a date"):
            with self.subTest(day=day):
                self.assertEqual(
                    self.confirm_refused(
                        assignment_id, self.supervisor, **{**good, "confirmed_on": str(day)}
                    ),
                    "INVALID_CONFIRMED_ON",
                )
        self.confirm(assignment_id, self.supervisor, **good)
        confirmed = self.state(assignment_id).confirmed
        self.assertEqual(
            (confirmed.actor_user_id, confirmed.evidence), (self.supervisor.pk, good["evidence"])
        )

    def test_staff_are_told_of_a_request_only_when_the_holder_cannot_answer(self):
        self.allow("property", self.station)
        self.set_policy()
        self.give(self.person)
        self.assertEqual(set(self.notices(REQUESTED)), {str(self.supervisor.pk)})

    def test_one_assignment_can_be_required_or_exempted_with_a_reason(self):
        assignment_id = self.give()
        self.assertEqual(self.choose_refused(assignment_id, True, reason=" "), "REASON_REQUIRED")
        self.assertEqual(
            self.choose_refused(assignment_id, True, respond_days=0), "INVALID_RESPOND_DAYS"
        )
        with self.assertRaises(CommandDenied):
            self.choose(assignment_id, True, actor=self.supervisor)
        self.choose(assignment_id, True)
        self.assertEqual(self.choose_refused(assignment_id, True), "NO_CHANGE")
        self.assertEqual(self.choose_refused(assignment_id, False, revision=0), "STALE_REVISION")
        self.choose(assignment_id, False)
        self.assertTrue(self.state(assignment_id).exempt)
        self.assertEqual(self.choose_refused(assignment_id, False), "NO_CHANGE")
        self.assertEqual(self.confirm_refused(assignment_id, self.crew), "REQUEST_CLOSED")
        self.choose(assignment_id, True)
        self.confirm(assignment_id, self.crew)
        self.assertEqual(self.choose_refused(assignment_id, False), "ALREADY_CONFIRMED")
        self.assertEqual(
            self.steps(assignment_id), ["REQUESTED", "EXEMPTED", "REQUESTED", "CONFIRMED"]
        )

    def test_returning_the_property_closes_its_request(self):
        self.set_policy()
        assignment_id = self.give()
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.steps(assignment_id), ["REQUESTED", "CLOSED"])
        self.assertEqual(self.confirm_refused(assignment_id, self.crew), "ASSIGNMENT_RETURNED")
        self.assertEqual(self.run_pass(30).missed, 0)

    def test_a_permanent_issue_still_needs_its_acknowledgment(self):
        self.set_policy()
        self.set_policy(POSSESSION)
        assignment_id = self.give(kind="PERMANENT", override_reason="Issued to keep")
        self.assertEqual(self.steps(assignment_id), ["REQUESTED"])
        report = self.run_pass(40)
        self.assertEqual((report.requested, report.missed), (0, 1))
        self.assertEqual(self.steps(assignment_id, POSSESSION), [])

    def test_a_missed_deadline_and_the_late_confirmation_are_both_kept(self):
        self.allow("property", self.station)
        self.set_policy()
        assignment_id = self.give()
        self.assertEqual(self.run_pass(2).reminded, 0)
        self.assertEqual(self.run_pass(3).reminded, 1)
        self.assertEqual(self.run_pass(3).reminded, 0)
        self.assertEqual((self.run_pass(7).missed, self.run_pass(8).missed), (0, 1))
        self.assertEqual(self.run_pass(8).missed, 0)
        self.assertEqual((self.sent(MISSED, self.crew), self.sent(MISSED, self.supervisor)), (1, 1))
        self.assertEqual(
            (self.sent(REMINDER, self.crew), self.sent(REMINDER, self.supervisor)), (2, 0)
        )
        self.confirm(assignment_id, self.crew)
        self.assertEqual(
            self.steps(assignment_id),
            ["REQUESTED", "REMINDED", "REMINDED", "MISSED", "CONFIRMED"],
        )
        self.assertEqual(self.run_pass(30), confirmations.ConfirmationReport())

    def test_an_inactive_holder_keeps_the_request_and_nobody_confirms_for_them(self):
        self.allow("property", self.station)
        self.set_policy()
        assignment_id = self.give()
        self.crew.active = False
        self.crew.save(update_fields=["active"])
        self.assertEqual(self.run_pass(8).missed, 1)
        self.assertEqual(self.sent(MISSED, self.crew), 0)
        self.assertEqual(self.sent(MISSED, self.supervisor), 1)
        self.assertEqual(
            self.confirm_refused(
                assignment_id,
                self.supervisor,
                confirmed_on=self.agency_day().isoformat(),
                evidence="Signed form",
            ),
            "THEIR_ACCOUNT_CONFIRMS",
        )
        self.assertTrue(self.state(assignment_id).open)

    def test_the_database_refuses_forged_changed_or_out_of_order_steps(self):
        self.set_policy()
        assignment_id = self.give()
        request = self.state(assignment_id).request
        for change in (
            lambda: PropertyAcknowledgment.objects.filter(pk=request.pk).update(
                due_on="2030-01-01"
            ),
            lambda: PropertyAcknowledgment.objects.filter(pk=request.pk).delete(),
            lambda: PropertyConfirmationPolicy.objects.update(respond_days=1),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                change()
        # A row that reuses a finished command's receipt is refused.
        with self.assertRaises(DatabaseError), transaction.atomic():
            PropertyAcknowledgment.objects.create(
                organization=self.org,
                assignment_id=assignment_id,
                sequence=2,
                event_type="CONFIRMED",
                request=request,
                occurred_on=self.agency_day(),
                command=request.command,
                actor_user=request.actor_user,
                recorded_at=request.recorded_at,
            )
        # A command that writes a step out of order is refused as a whole.
        stale = confirmations.State(ACKNOWLEDGMENT)
        stale.request = request
        stale.sequence = 5
        with (
            mock.patch.object(confirmations, "state_of", return_value=stale),
            self.assertRaises(Exception),  # noqa: B017 (the command wraps the refusal)
        ):
            self.confirm(assignment_id, self.crew, request_id=str(request.pk))
        self.assertEqual(self.steps(assignment_id), ["REQUESTED"])


class PossessionTests(ConfirmationCase):
    def test_each_period_asks_again_and_keeps_what_was_missed(self):
        assignment_id = self.give()
        self.set_policy(POSSESSION)
        self.assertEqual(self.run_pass(29).requested, 0)
        self.assertEqual(self.run_pass(30).requested, 1)
        self.assertEqual(self.run_pass(30).requested, 0)
        self.assertEqual(self.sent(REQUESTED, self.crew), 1)
        self.assertEqual(self.state(assignment_id, POSSESSION).request.due_on, self.agency_day(37))
        self.assertEqual(self.run_pass(38).missed, 1)
        self.assertEqual(self.run_pass(60).requested, 1)
        state = self.state(assignment_id, POSSESSION)
        self.assertTrue(state.open)
        old = PossessionVerification.objects.get(assignment_id=assignment_id, sequence=1)
        self.assertEqual(
            self.confirm_refused(assignment_id, self.crew, POSSESSION, request_id=str(old.pk)),
            "REQUEST_NOT_FOUND",
        )
        self.confirm(assignment_id, self.crew, POSSESSION)
        self.assertEqual(
            self.steps(assignment_id, POSSESSION),
            ["REQUESTED", "MISSED", "REQUESTED", "CONFIRMED"],
        )
        self.assertEqual(self.run_pass(89).requested, 0)
        self.assertEqual(self.run_pass(90).requested, 1)
        self.assertEqual(self.steps(assignment_id), [])

    def test_a_long_gap_opens_one_request_not_a_backlog(self):
        assignment_id = self.give()
        self.set_policy(POSSESSION)
        self.assertEqual(self.run_pass(300).requested, 1)
        self.assertEqual(self.run_pass(300).requested, 0)
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED"])

    def test_months_keep_the_day_of_the_month(self):
        policy = PropertyConfirmationPolicy(interval_unit="MONTHS", interval_count=1)
        day = datetime.date
        self.assertEqual(confirmations.next_period(policy, day(2027, 1, 31)), day(2027, 2, 28))
        self.assertEqual(
            confirmations.next_period(policy, day(2027, 1, 31), day(2027, 3, 1)),
            day(2027, 3, 31),
        )

    def test_a_permanent_issue_or_a_return_closes_the_request(self):
        self.set_policy(POSSESSION)
        assignment_id = self.give()
        self.run_pass(30)
        self.act(assignments.convert_assignment, assignment_id, kind="PERMANENT", reason="Keeps it")
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED", "CLOSED"])
        self.assertEqual(self.run_pass(90).requested, 0)
        self.act(
            assignments.convert_assignment, assignment_id, kind="INDEFINITE", reason="Returnable"
        )
        self.assertEqual(self.run_pass(29).requested, 0)
        self.assertEqual(self.run_pass(90).requested, 1)
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.steps(assignment_id, POSSESSION)[-1], "CLOSED")

    def test_removing_the_policy_ends_the_open_request(self):
        self.set_policy(POSSESSION)
        assignment_id = self.give()
        self.run_pass(30)
        self.set_policy(POSSESSION, policy="NONE")
        self.assertEqual(self.run_pass(31).closed, 1)
        self.assertEqual(self.run_pass(90), confirmations.ConfirmationReport())
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED", "CLOSED"])

    def test_a_request_whose_policy_was_removed_is_closed_not_missed(self):
        self.set_policy(POSSESSION)
        assignment_id = self.give()
        self.run_pass(30)
        self.set_policy(POSSESSION, policy="NONE")
        # The job does not run again until the deadline has passed.
        report = self.run_pass(60)
        self.assertEqual((report.closed, report.missed), (1, 0))
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED", "CLOSED"])
        self.assertFalse(
            NotificationOutbox.objects.filter(
                event_type="inventory.property_confirmation_missed"
            ).exists()
        )

    def test_a_policy_removed_during_the_pass_writes_no_missed_step(self):
        self.set_policy(POSSESSION)
        assignment_id = self.give()
        self.run_pass(30)
        write = confirmations._write

        def remove_first(*args):
            self.set_policy(POSSESSION, policy="NONE")
            return write(*args)

        with mock.patch.object(confirmations, "_write", side_effect=remove_first):
            report = self.run_pass(60)
        self.assertEqual((report.skipped, report.missed), (1, 0))
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED"])
        self.assertEqual(self.run_pass(60).closed, 1)

    def test_a_quantity_is_confirmed_while_any_is_outstanding(self):
        item_id = self.create_item(
            **{**MONITOR, "internal_id": "VEST-614", "name": "Vest", "tracking_mode": "RETURNABLE"}
        )
        self.stock_up(item_id, 5)
        self.set_policy(ACKNOWLEDGMENT, item_id=item_id)
        self.set_policy(POSSESSION, item_id=item_id)
        assignment_id = self.invoke(
            assignments.assign,
            item_id=item_id,
            quantity=3,
            location_id=self.station,
            assignee_kind="RECIPIENT",
            assignee_id=self.mine,
            kind="INDEFINITE",
        ).body["assignment_id"]
        self.assertEqual(self.steps(assignment_id), ["REQUESTED"])
        self.run_pass(30)
        self.act(assignments.return_assignment, assignment_id, quantity=1)
        self.assertTrue(self.state(assignment_id, POSSESSION).open)
        self.act(
            assignments.convert_assignment, assignment_id, kind="PERMANENT", reason="Keeps them"
        )
        self.assertFalse(self.state(assignment_id, POSSESSION).open)
        self.assertTrue(self.state(assignment_id).open)
        self.act(assignments.return_assignment, assignment_id)
        self.assertFalse(self.state(assignment_id).open)

    def stock_up(self, item_id, quantity):
        self.invoke(
            ledger.post_transaction,
            transaction_type="RECEIPT",
            lines=[{"location_id": self.station, "item_id": item_id, "quantity": quantity}],
        )


class JobTests(ConfirmationCase):
    def test_nothing_is_created_for_the_time_the_module_was_off(self):
        self.set_policy()
        self.set_policy(POSSESSION)
        assignment_id = self.give()
        resumed = timezone.now() + datetime.timedelta(days=100)
        report = self.run_pass(100, resumed_at=resumed)
        # The deadline passed while it was off: recorded, but nobody is told. The three possession
        # periods that ended meanwhile are skipped.
        self.assertEqual((report.missed, report.requested, report.reminded), (1, 0, 0))
        self.assertEqual(self.sent(MISSED, self.crew), 0)
        self.assertEqual(self.run_pass(102, resumed_at=resumed).reminded, 0)
        self.assertEqual(self.run_pass(103, resumed_at=resumed).reminded, 1)
        self.assertEqual(self.run_pass(119, resumed_at=resumed).requested, 0)
        self.assertEqual(self.run_pass(120, resumed_at=resumed).requested, 1)
        self.assertEqual(self.steps(assignment_id, POSSESSION), ["REQUESTED"])

    def test_the_limit_leaves_the_rest_for_the_next_pass(self):
        self.set_policy()
        other = self.add(values={"asset_tag": "B-1"})
        self.give()
        self.give(asset_id=other)
        report = self.run_pass(8, limit=1)
        self.assertEqual((report.missed, report.waiting), (1, 1))
        self.assertEqual(self.run_pass(8, limit=1).missed, 1)
        for limit in (0, 501, True, "5"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.run_pass(limit=limit)

    def test_a_confirmation_made_during_the_pass_wins(self):
        self.set_policy()
        assignment_id = self.give()
        read = confirmations.states_of
        confirmed = []

        def then_confirm(org_id, need, rows):
            found = read(org_id, need, rows)
            if need == ACKNOWLEDGMENT and not confirmed:
                confirmed.append(True)
                self.confirm(assignment_id, self.crew)
            return found

        with mock.patch.object(confirmations, "states_of", side_effect=then_confirm):
            report = self.run_pass(8)
        self.assertEqual((report.missed, report.skipped, report.errors), (0, 1, 0))
        self.assertEqual(self.steps(assignment_id), ["REQUESTED", "CONFIRMED"])

    def test_one_failure_does_not_stop_the_others(self):
        self.set_policy()
        other = self.add(values={"asset_tag": "B-1"})
        self.give()
        self.give(asset_id=other)
        write = confirmations._write
        for failure in (DatabaseError(), RetryLater("RETRY_LATER")):
            with (
                self.subTest(failure=failure),
                mock.patch.object(confirmations, "_write", side_effect=[failure, None]),
            ):
                report = self.run_pass(8)
                self.assertEqual((report.errors, report.missed), (1, 1))
        self.assertIs(confirmations._write, write)
        self.assertEqual(self.run_pass(8).missed, 2)

    def test_the_command_reports_and_fails_on_errors(self):
        self.set_policy()
        self.give()
        output = io.StringIO()
        with inventory_on(self.org):
            call_command("request_property_confirmations", stdout=output)
        self.assertIn("requested=0 reminded=0 missed=0", output.getvalue())
        broken = confirmations.ConfirmationReport(errors=1)
        with (
            inventory_on(self.org),
            mock.patch(
                "cya.inventory.management.commands.request_property_confirmations"
                ".run_confirmations",
                return_value=broken,
            ),
            self.assertRaises(CommandError),
        ):
            call_command("request_property_confirmations", stdout=io.StringIO())

    def test_the_jobs_steps_are_audited_as_its_service(self):
        self.set_policy()
        assignment_id = self.give()
        self.run_pass(8)
        missed = self.state(assignment_id).missed
        self.assertIsNone(missed.actor_user_id)
        self.assertEqual(missed.command.service_identity, confirmations.SERVICE)
        audit = AuditEvent.objects.get(command=missed.command)
        self.assertEqual((audit.action, audit.outcome), (confirmations.JOB, "SUCCEEDED"))
        # The assignment itself is untouched.
        self.assertEqual(
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count(), 1
        )


class ConfirmationPageTests(ConfirmationCase):
    def test_the_holder_confirms_on_my_property(self):
        self.set_policy()
        assignment_id = self.give()
        page = self.call(my_property, self.crew, "/inventory/my-property/")
        self.assertContains(page, "I received this property")
        data = {
            "action": "confirm",
            "assignment_id": assignment_id,
            "need": ACKNOWLEDGMENT,
            "request_id": str(self.state(assignment_id).request.pk),
        }
        for actor, status in ((self.supervisor, 403), (self.crew, 302), (self.crew, 409)):
            response = self.call(
                my_property, actor, "/inventory/my-property/", method="post", data=dict(data)
            )
            self.assertEqual(response.status_code, status)
        self.assertEqual(self.steps(assignment_id), ["REQUESTED", "CONFIRMED"])
        page = self.call(my_property, self.crew, "/inventory/my-property/")
        self.assertNotContains(page, "I received this property")
        for bad in ({}, {**data, "assignment_id": "x"}, {**data, "request_id": "x"}):
            with self.subTest(bad=bad):
                response = self.call(
                    my_property, self.crew, "/inventory/my-property/", method="post", data=bad
                )
                self.assertEqual(response.status_code, 400)

    def test_staff_work_on_the_assignment_page(self):
        assignment_id = self.give(self.person)
        path = f"/inventory/assignments/{assignment_id}/"

        def post(status, **data):
            response = self.call(
                assignment_detail,
                self.admin,
                path,
                method="post",
                data=data,
                assignment_id=assignment_id,
            )
            self.assertEqual(response.status_code, status)
            return response

        def page():
            return self.call(assignment_detail, self.admin, path, assignment_id=assignment_id)

        self.assertContains(page(), "Require acknowledgment of this assignment")
        choice = {"acknowledgment_revision": "0", "reason": "Costly", "reminder_days": "3"}
        post(409, action="require", respond_days="", **choice)
        post(302, action="require", respond_days="7", **choice)
        self.assertContains(page(), "Record their confirmation")
        answer = {
            "action": "confirm",
            "need": ACKNOWLEDGMENT,
            "request_id": str(self.state(assignment_id).request.pk),
            "confirmed_on": self.agency_day().isoformat(),
        }
        self.assertContains(post(409, **answer, evidence=""), "evidence", status_code=409)
        post(302, **answer, evidence="Signed form 12")
        shown = page()
        self.assertContains(shown, "Signed form 12")
        self.assertNotContains(shown, "Exempt this assignment")
        # The page's other forms still work.
        post(302, action="return", assignment_revision="1")

    def test_the_policy_page_needs_inventory_settings_at_the_root(self):
        path = "/inventory/confirmation-policies/"
        self.allow("catalog", None)
        self.assertEqual(self.call(confirmation_policies, self.supervisor, path).status_code, 403)
        data = {
            "need": POSSESSION,
            "scope": "ITEM",
            "item_id": self.item_id,
            "policy": "REQUIRED",
            "respond_days": "14",
            "reminder_days": "5",
            "interval_count": "6",
            "interval_unit": "MONTHS",
            "revision": "0",
        }

        def post(**changes):
            return self.call(
                confirmation_policies,
                self.admin,
                path,
                method="post",
                data={**data, **changes},
            ).status_code

        self.assertEqual(post(interval_count="x"), 409)
        self.assertEqual(post(revision="x"), 400)
        self.assertEqual(post(), 302)
        page = self.call(confirmation_policies, self.admin, path)
        self.assertContains(page, "Every 6 months, answer within 14 days")
        self.assertEqual(post(policy="NONE", revision="1"), 302)
        page = self.call(confirmation_policies, self.admin, path)
        self.assertNotContains(page, "Every 6 months")
