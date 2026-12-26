"""Personnel separation and property recovery (SPEC 10.13 PROP-9, IAZ-2, IAZ-5; issue #615)."""

import datetime
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import assignment as assignments
from cya.inventory import recipients, stock
from cya.inventory import recovery as recoveries
from cya.inventory.assignment_views import recipient_property
from cya.inventory.models import (
    LedgerTransaction,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyRecovery,
    PropertyRecoveryItem,
    Recipient,
)
from cya.inventory.recovery_views import recovery_detail, recovery_list
from cya.inventory.tests.test_property import ASSET
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.inventory.tests.test_property_quantities import QuantityCase
from cya.routing.modules import INVENTORY, test_agency_modules


class RecoveryMixin:
    def set_active(self, active, recipient=None, actor=None):
        recipient = recipient or self.person
        return self.invoke(
            recipients.set_recipient_active,
            actor,
            recipient_id=recipient,
            revision=Recipient.objects.get(pk=recipient).revision,
            active=active,
        )

    def start(self, actor=None, **kwargs):
        kwargs.setdefault("recipient_id", self.person)
        return self.invoke(recoveries.start_recovery, actor, **kwargs).body["recovery_id"]

    def open(self, recipient=None):
        return recoveries.open_recovery(str(self.org.pk), recipient or self.person)

    def listed(self, assignment_id, recovery_id=None):
        recovery = PropertyRecovery.objects.get(pk=recovery_id) if recovery_id else self.open()
        found = [
            line
            for line in recoveries.lines_of(recovery)
            if str(line.assignment.pk) == str(assignment_id)
        ]
        return found[0] if found else None

    def steps(self, assignment_id, recovery_id=None):
        return [
            (row.event_type, row.outstanding)
            for row in self.listed(assignment_id, recovery_id).rows
        ]

    def exception(self, assignment_id, actor=None, **kwargs):
        kwargs.setdefault("recovery_id", str(self.open().pk))
        kwargs.setdefault("revision", self.listed(assignment_id).sequence)
        kwargs.setdefault("disposition", "LOST")
        kwargs.setdefault("reason", "Synthetic reason")
        return self.invoke(
            recoveries.record_exception, actor, assignment_id=assignment_id, **kwargs
        )

    def code_of(self, call, *args, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            call(*args, **kwargs)
        return raised.exception.reason_code

    def finish(self, recovery_id=None, actor=None):
        return self.invoke(
            recoveries.finish_recovery, actor, recovery_id=recovery_id or str(self.open().pk)
        )

    def cancel(self, recovery_id=None, actor=None, reason="They are staying"):
        return self.invoke(
            recoveries.cancel_recovery,
            actor,
            recovery_id=recovery_id or str(self.open().pk),
            reason=reason,
        )

    def ends(self, recovery_id):
        row = PropertyRecovery.objects.filter(start_id=recovery_id).first()
        return row and row.event_type


class RecoveryCommandTests(RecoveryMixin, AssignmentCase):
    def setUp(self):
        super().setUp()
        self.second_id = self.add(
            values={"asset_tag": "SYN-RECOVERY-2", "serial_number": "SYN-RECOVERY-2"},
            home=self.other_station,
        )

    def test_making_a_recipient_inactive_lists_what_they_still_have(self):
        first = self.assign(kind="INDEFINITE")
        second = self.assign(self.second_id, kind="INDEFINITE")
        self.set_active(False)
        recovery = self.open()
        self.assertEqual((recovery.cause, recovery.leaves_on), ("INACTIVE", None))
        self.assertEqual(self.steps(first), [("LISTED", 1)])
        self.assertEqual(self.steps(second), [("LISTED", 1)])
        # The obligation stays: nothing was returned or changed (PROP-9).
        self.assertEqual(self.history(first), ["ASSIGNED"])

    def test_nothing_to_return_starts_nothing(self):
        self.set_active(False)
        self.assertFalse(PropertyRecovery.objects.exists())
        self.assertEqual(self.code_of(self.start), "RECIPIENT_NOT_FOUND")

    def test_permanently_issued_property_is_not_listed(self):
        self.assign(kind="PERMANENT")
        kept = self.assign(self.second_id, kind="INDEFINITE")
        self.set_active(False)
        self.assertEqual(
            [str(line.assignment.pk) for line in recoveries.lines_of(self.open())], [kept]
        )

    def test_a_return_ticks_its_line_and_the_recovery_finishes(self):
        assignment_id = self.assign(kind="INDEFINITE")
        recovery_id = self.start(leaves_on=str(self.today() + datetime.timedelta(days=7)))
        self.assertEqual(self.code_of(self.finish), "LINES_OUTSTANDING")
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.steps(assignment_id), [("LISTED", 1), ("RECOVERED", 0)])
        self.finish()
        self.assertEqual(self.ends(recovery_id), "FINISHED")
        self.assertIsNone(self.open())
        self.assertEqual(self.code_of(self.finish, recovery_id), "RECOVERY_CLOSED")
        self.assertEqual(self.code_of(self.cancel, recovery_id), "RECOVERY_CLOSED")

    def test_an_exception_settles_a_line_and_changes_nothing_else(self):
        assignment_id = self.assign(kind="INDEFINITE")
        self.set_active(False)
        before = (self.fixed(), self.row(self.asset_id).status, self.history(assignment_id))
        self.exception(assignment_id, disposition="STILL_OWED", reason="Will post it")
        self.exception(assignment_id, disposition="LOST", reason="Never arrived")
        line = self.listed(assignment_id)
        self.assertEqual((line.exception.disposition, line.outstanding), ("LOST", 1))
        self.finish()
        after = (self.fixed(), self.row(self.asset_id).status, self.history(assignment_id))
        self.assertEqual(before, after)

    def test_property_found_after_the_recovery_ended_is_still_returned(self):
        assignment_id = self.assign(kind="INDEFINITE")
        self.set_active(False)
        recovery_id = str(self.open().pk)
        self.exception(assignment_id)
        self.finish()
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.steps(assignment_id, recovery_id), [("LISTED", 1), ("EXCEPTION", 1)])

    def test_property_assigned_or_converted_while_leaving_follows(self):
        first = self.assign(kind="INDEFINITE")
        self.start()
        second = self.assign(self.second_id, kind="INDEFINITE")
        self.assertEqual(self.steps(second), [("LISTED", 1)])
        self.exception(first)
        self.act(assignments.convert_assignment, first, kind="PERMANENT", reason="Synthetic")
        self.assertEqual(self.steps(first)[-1], ("REMOVED", 0))
        self.act(assignments.convert_assignment, first, kind="INDEFINITE", reason="Synthetic")
        self.assertEqual(self.steps(first)[-1], ("LISTED", 1))
        # Outstanding again, so the old exception no longer settles it.
        self.assertFalse(self.listed(first).settled)
        self.exception(second)
        self.assertEqual(self.code_of(self.finish), "LINES_OUTSTANDING")

    def test_one_recovery_is_open_at_a_time_and_a_leaving_one_goes_on(self):
        self.assign(kind="INDEFINITE")
        recovery_id = self.start()
        self.assertEqual(self.code_of(self.start), "RECOVERY_OPEN")
        self.set_active(False)
        self.assertEqual(str(self.open().pk), recovery_id)
        self.assertEqual(self.code_of(self.cancel), "RECIPIENT_INACTIVE")
        self.set_active(True)
        self.assertEqual(self.code_of(self.cancel, reason=" "), "REASON_REQUIRED")
        self.cancel()
        self.assertEqual(self.ends(recovery_id), "CANCELLED")
        self.assertNotEqual(self.start(), recovery_id)

    def test_invalid_values_are_refused(self):
        assignment_id = self.assign(kind="INDEFINITE")
        yesterday = str(self.today() - datetime.timedelta(days=2))
        for leaves_on in ("soon", yesterday, 5):
            self.assertEqual(self.code_of(self.start, leaves_on=leaves_on), "INVALID_LEAVES_ON")
        self.set_active(False)
        self.finish_with_exception(assignment_id)
        self.assertEqual(self.code_of(self.start, leaves_on=str(self.today())), "INVALID_LEAVES_ON")
        self.start()
        for values, code in (
            ({"disposition": "GONE"}, "INVALID_DISPOSITION"),
            ({"reason": "  "}, "REASON_REQUIRED"),
            ({"reason": "x" * 2001}, "REASON_REQUIRED"),
            ({"revision": 0}, "INVALID_REVISION"),
            ({"revision": True}, "INVALID_REVISION"),
            ({"revision": 7}, "STALE_REVISION"),
            ({"recovery_id": str(uuid4())}, "RECOVERY_NOT_FOUND"),
        ):
            with self.subTest(values=values):
                self.assertEqual(self.code_of(self.exception, assignment_id, **values), code)
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.code_of(self.exception, assignment_id), "NOTHING_OUTSTANDING")

    def finish_with_exception(self, assignment_id):
        self.exception(assignment_id)
        self.finish()

    def test_a_replayed_start_changes_nothing_more(self):
        self.assign(kind="INDEFINITE")
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first, again = [
                recoveries.start_recovery(recipient_id=self.person, **context) for _ in range(2)
            ]
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(PropertyRecovery.objects.count(), 1)
        self.assertEqual(PropertyRecoveryItem.objects.count(), 1)

    def test_each_command_needs_property_where_the_line_is(self):
        first = self.assign(kind="INDEFINITE")
        second = self.assign(self.second_id, kind="INDEFINITE")
        # Nothing anywhere: whether the recipient or the recovery exists is not told (IAZ-5).
        self.assertEqual(self.code_of(self.start, self.crew), "RECIPIENT_NOT_FOUND")
        recovery_id = self.start()
        self.assertEqual(self.code_of(self.finish, recovery_id, self.crew), "RECOVERY_NOT_FOUND")
        self.assertEqual(self.code_of(self.exception, first, self.crew), "LINE_NOT_FOUND")
        self.allow("property", self.station, role="CREW")
        self.exception(first, self.crew)
        self.assertEqual(self.code_of(self.exception, second, self.crew), "LINE_NOT_FOUND")
        for end in (self.finish, self.cancel):
            with self.assertRaises(CommandDenied):
                end(recovery_id, self.crew)
        self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), 2)
        self.assertIsNone(self.ends(recovery_id))
        self.allow("property", self.other_station, role="CREW")
        self.exception(second, self.crew)
        self.finish(recovery_id, self.crew)

    def test_a_recovery_is_audited_with_its_own_target(self):
        assignment_id = self.assign(kind="INDEFINITE")
        recovery_id = self.start()
        self.exception(assignment_id)
        self.finish()
        self.assertEqual(
            AuditEvent.objects.filter(
                target_type="PROPERTY_RECOVERY", target_id=recovery_id
            ).count(),
            3,
        )

    def test_a_return_and_an_exception_at_once_leave_one_consistent_line(self):
        assignment_id = self.assign(kind="INDEFINITE")
        recovery_id = self.start()
        revision = self.listed(assignment_id).sequence

        def run(call):
            try:
                call()
                return "done"
            except CommandRefused as error:
                return error.reason_code
            finally:
                connection.close()

        calls = (
            lambda: self.act(assignments.return_assignment, assignment_id, revision=1),
            lambda: self.exception(assignment_id, revision=revision, recovery_id=recovery_id),
        )
        with ThreadPoolExecutor(2) as pool:
            results = [future.result() for future in [pool.submit(run, call) for call in calls]]
        self.assertEqual(results[0], "done")
        self.assertIn(results[1], ("done", "STALE_REVISION"))
        self.assertEqual(self.steps(assignment_id)[-1], ("RECOVERED", 0))


class RecoveryQuantityTests(RecoveryMixin, QuantityCase):
    def test_a_quantity_comes_back_in_parts(self):
        assignment_id = self.assign_quantity(8)["assignment_id"]
        self.start()
        posted = LedgerTransaction.objects.count()
        self.give_back(assignment_id, quantity=3)
        self.issue(assignment_id, quantity=1)
        self.assertEqual(
            self.steps(assignment_id), [("LISTED", 8), ("RECOVERED", 5), ("REMOVED", 4)]
        )
        line = self.listed(assignment_id)
        self.assertEqual((line.recovered, line.removed, line.settled), (3, 1, False))
        self.exception(assignment_id, disposition="AGREED_TO_KEEP")
        self.finish()
        # Only the return posted anything: an exception never writes stock off (PROP-9, LED-1).
        self.assertEqual(LedgerTransaction.objects.count(), posted + 1)


class RecoveryPageTests(RecoveryMixin, AssignmentCase):
    def call(self, view, user, data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/property-recoveries/"
        if data is None:
            request = factory.get(path)
        else:
            request = factory.post(path, {"operation_id": str(uuid4()), **data})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_recovery_is_run_from_its_pages(self):
        assignment_id = self.assign(kind="INDEFINITE")
        page = self.call(recipient_property, self.admin, recipient_id=self.person)
        self.assertContains(page, "Start the recovery")
        started = self.call(recovery_list, self.admin, {"recipient_id": self.person})
        self.assertEqual(started.status_code, 302)
        recovery_id = str(self.open().pk)
        self.assertIn(recovery_id, started["Location"])
        again = self.call(recovery_list, self.admin, {"recipient_id": self.person})
        self.assertContains(again, "already open", status_code=409)
        page = self.call(recipient_property, self.admin, recipient_id=self.person)
        self.assertContains(page, "Property recovery</a>")
        self.assertNotContains(page, "Start the recovery")

        def post(status, **data):
            response = self.call(recovery_detail, self.admin, data, recovery_id=recovery_id)
            self.assertEqual(response.status_code, status)
            return response

        self.assertContains(
            self.call(recovery_detail, self.admin, recovery_id=recovery_id), "To be returned"
        )
        self.assertContains(post(409, action="finish"), "Settle every line", status_code=409)
        values = {"assignment_id": assignment_id, "revision": "1", "reason": "Broken in use"}
        post(409, action="exception", disposition="", **values)
        post(400, action="exception", disposition="LOST", **{**values, "revision": "x"})
        post(400, action="other")
        post(302, action="exception", disposition="LOST", **values)
        post(302, action="finish")
        page = self.call(recovery_detail, self.admin, recovery_id=recovery_id)
        self.assertContains(page, "Finished")
        self.assertContains(page, "Broken in use")
        self.assertNotContains(page, "Finish the recovery")
        self.assertContains(self.call(recovery_list, self.admin), "No open recovery")

    def test_the_pages_show_only_the_viewers_locations(self):
        tag = "SYN-HIDDEN-9"
        hidden = self.add(values={"asset_tag": tag, "serial_number": tag}, home=self.other_station)
        self.assign(hidden, kind="INDEFINITE")
        recovery_id = self.start()
        self.allow("property", self.station, role="CREW")
        self.assertNotContains(self.call(recovery_list, self.crew), "Synthetic")
        with self.assertRaises(Http404):
            self.call(recovery_detail, self.crew, recovery_id=recovery_id)
        self.assign(kind="INDEFINITE")
        page = self.call(recovery_detail, self.crew, recovery_id=recovery_id)
        self.assertContains(page, ASSET["asset_tag"])
        self.assertNotContains(page, tag)
        for unknown in ("not-an-id", str(uuid4())):
            with self.assertRaises(Http404):
                self.call(recovery_detail, self.admin, recovery_id=unknown)

    def test_a_viewer_without_property_is_refused(self):
        self.assertEqual(self.call(recovery_list, self.crew).status_code, 403)

    def test_a_passed_leaving_date_is_shown(self):
        self.assign(kind="INDEFINITE")
        recovery_id = self.start(leaves_on=str(stock.agency_today(self.org)))
        page = self.call(recovery_detail, self.admin, recovery_id=recovery_id)
        self.assertNotContains(page, "They were to leave on")
        later = stock.agency_today(self.org) + datetime.timedelta(days=1)
        with mock.patch("cya.inventory.recovery_views.stock.agency_today", return_value=later):
            page = self.call(recovery_detail, self.admin, recovery_id=recovery_id)
        self.assertContains(page, "They were to leave on")


class RecoveryDatabaseTests(RecoveryMixin, AssignmentCase):
    def receipt(self, command_type, **response):
        return append_receipt(
            organization=self.org,
            operation_id=new_id(),
            actor_user=self.admin,
            command_type=command_type,
            request_digest="0" * 64,
            response_status=200,
            response_body=response,
            correlation_id=new_id(),
        )

    def signed(self, receipt):
        return {
            "organization": self.org,
            "command": receipt,
            "actor_user": self.admin,
            "recorded_at": receipt.recorded_at,
        }

    def header_refused(self, message, command_type, response, **values):
        with self.assertRaisesRegex(DatabaseError, message), transaction.atomic():
            receipt = self.receipt(command_type, **response)
            PropertyRecovery.objects.create(
                recipient_id=self.person, **values, **self.signed(receipt)
            )

    def item_refused(self, message, command_type, response, **values):
        with self.assertRaisesRegex(DatabaseError, message), transaction.atomic():
            receipt = self.receipt(command_type, **response)
            PropertyRecoveryItem.objects.create(**values, **self.signed(receipt))

    def test_rows_are_append_only(self):
        self.assign(kind="INDEFINITE")
        self.start()
        for model in (PropertyRecoveryItem, PropertyRecovery):
            with self.assertRaisesRegex(DatabaseError, "append-only"):
                model.objects.update(reason="changed")
            with self.assertRaisesRegex(DatabaseError, "append-only"):
                with connection.cursor() as cursor:
                    cursor.execute(f"DELETE FROM {model._meta.db_table}")

    def test_a_recovery_starts_and_ends_only_as_its_command_says(self):
        assignment_id = self.assign(kind="INDEFINITE")
        new = new_id()
        start = {"event_type": "STARTED", "sequence": 1, "cause": "LEAVING", "id": new}
        named = {"recovery_id": new, "recipient_id": self.person}
        self.header_refused(
            "does not match", recoveries.START, {**named, "recovery_id": "x"}, **start
        )
        self.header_refused("does not match", recoveries.FINISH, named, **start)
        self.header_refused("sequence", recoveries.START, named, **{**start, "sequence": 2})
        self.header_refused(
            "contradicts", recoveries.START, named, **{**start, "cause": "INACTIVE"}
        )
        recovery_id = self.start()
        self.header_refused("out of order", recoveries.START, named, **{**start, "sequence": 2})
        end = {"sequence": 2, "start_id": recovery_id}
        self.header_refused(
            "every line settled",
            recoveries.FINISH,
            {"recovery_id": recovery_id},
            event_type="FINISHED",
            **end,
        )
        self.set_active(False)
        self.header_refused(
            "contradicts",
            recoveries.CANCEL,
            {"recovery_id": recovery_id},
            event_type="CANCELLED",
            reason="Staying",
            **end,
        )
        self.exception(assignment_id)
        self.finish()

    def test_a_line_states_what_is_outstanding(self):
        assignment_id = self.assign(kind="INDEFINITE")
        recovery_id = self.start()
        named = {"recovery_id": recovery_id, "assignment_id": assignment_id}
        exception = {
            **named,
            "event_type": "EXCEPTION",
            "sequence": 2,
            "outstanding": 1,
            "disposition": "LOST",
            "reason": "Synthetic",
        }
        kind = recoveries.EXCEPTION
        self.item_refused("states what", kind, named, **{**exception, "outstanding": 2})
        self.item_refused("sequence", kind, named, **{**exception, "sequence": 3})
        self.item_refused("does not match", kind, {**named, "assignment_id": "x"}, **exception)
        self.item_refused("does not match", assignments.RETURN, named, **exception)
        returned = {**named, "event_type": "RECOVERED", "sequence": 2, "outstanding": 0}
        # A return that did not happen cannot be recorded.
        self.item_refused("states what", assignments.RETURN, named, **returned)
        other = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Other", "kind": "PERSON", "external": False},
        ).body["recipient_id"]
        theirs = self.assign(
            self.add(values={"asset_tag": "SYN-OTHER-1", "serial_number": "SYN-OTHER-1"}),
            assignee_id=other,
            kind="INDEFINITE",
        )
        self.item_refused(
            "the recipient's",
            assignments.ASSIGN,
            {"assignment_id": theirs},
            recovery_id=recovery_id,
            assignment_id=theirs,
            event_type="LISTED",
            sequence=1,
            outstanding=1,
        )
        self.exception(assignment_id)
        self.finish()
        self.item_refused("open recovery", kind, named, **{**exception, "sequence": 3})
        self.assertTrue(PropertyAssignment.objects.filter(pk=assignment_id).exists())
        self.assertEqual(
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count(), 1
        )
