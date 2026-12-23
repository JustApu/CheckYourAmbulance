"""Inventory notifications from their commands (SPEC IRP-1, IAZ-5, NOT-6; issue #602 part A).

Every event reaches the holders of its permission at its location and the roles, custom roles and
users an Administrator named, but only those who pass the event's own read check; each user once,
never the actor, with the deep link of the first audience they belong to.
"""

from contextlib import contextmanager
from datetime import timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.db import connection
from django.test.utils import CaptureQueriesContext

from cya.accounts.models import Organization, User
from cya.inventory import assignment as assignments
from cya.inventory import counts, discrepancies, holds, notices
from cya.inventory import recipients as inventory_recipients
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    InventoryCount,
    InventoryCountEvent,
    InventoryDiscrepancyEvent,
    InventoryTransferShortfall,
    PropertyAssignmentEvent,
    PropertyIncidentEvent,
    StockHoldEvent,
)
from cya.inventory.tests.test_counts import CountCase
from cya.inventory.tests.test_discrepancies import DiscrepancyCase
from cya.inventory.tests.test_holds import HoldCase
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.inventory.tests.test_property_incidents import IncidentCase
from cya.inventory.tests.test_two_stage_transfers import TwoStageCase
from cya.notifications import commands as notification_commands
from cya.notifications import delivery, digests, inbox
from cya.notifications.models import NotificationDeliveryEvent, NotificationOutbox
from cya.notifications.rules import NotificationError
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.notifications import StubSender


@contextmanager
def inventory_on(org):
    """Inventory on for the runner agency (grant and request checks read the current agency) and
    for the organization the notice code looks events up by."""
    with (
        test_agency_modules({INVENTORY}),
        test_agency_modules({INVENTORY}, agency_id=str(org.pk)),
    ):
        yield


DISCREPANCY = "inventory.discrepancy_opened"


class NoticeMixin:
    """Reading notices and naming targets, inside an agency with Inventory."""

    def notices(self, event, channel="IN_APP"):
        """{recipient id: outbox row} of one event; fails if anyone got it twice."""
        rows = list(
            NotificationOutbox.objects.filter(
                organization=self.org, event_type=event, channel=channel
            )
        )
        found = {str(row.recipient_user_id): row for row in rows}
        self.assertEqual(len(found), len(rows), "a recipient got the same event twice")
        return found

    def links(self, event):
        return {user_id: row.deep_link for user_id, row in self.notices(event).items()}

    def target(self, event, kind, reference, enabled=True, actor=None):
        with inventory_on(self.org):
            return notification_commands.set_recipient_target(
                event_type=event,
                kind=kind,
                reference=str(reference),
                enabled=enabled,
                **self.context(actor or self.admin),
            ).body

    def preference(self, user, event, channel="EMAIL", enabled=True, frequency=None):
        with inventory_on(self.org):
            return notification_commands.set_preference(
                event_type=event,
                channel=channel,
                enabled=enabled,
                frequency=frequency,
                **self.context(user),
            ).body

    def mandatory(self, event, channel="EMAIL"):
        with inventory_on(self.org):
            notification_commands.set_policy(
                event_type=event, channel=channel, mandatory=True, **self.context(self.admin)
            )

    def administrator(self, subject):
        user = self.make_user(subject)
        self.grant(user, "ADMINISTRATOR")
        return user

    def set_effect(self, permission, location_id, effect, role="SUPERVISOR"):
        with inventory_on(self.org):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect=effect,
                **self.context(self.admin),
            )


class DiscrepancyNoticeTests(NoticeMixin, DiscrepancyCase):
    def setUp(self):
        super().setUp()
        self.allow("adjust", self.shelf)
        self.allow("view_stock", self.shelf)

    def test_adjust_holders_at_the_location_get_it_and_the_actor_does_not(self):
        other_admin = self.administrator("admin2")
        discrepancy_id = self.open(quantity=2)
        notices = self.notices(DISCREPANCY)
        self.assertEqual(set(notices), {str(self.supervisor.pk), str(other_admin.pk)})
        self.assertNotIn(str(self.admin.pk), notices)  # the actor
        row = notices[str(self.supervisor.pk)]
        self.assertEqual(row.deep_link, f"/inventory/discrepancies/{discrepancy_id}/")
        self.assertEqual(
            row.payload,
            {"discrepancy_id": discrepancy_id, "kind": "OVERDRAW", "location_id": self.shelf},
        )
        history = InventoryDiscrepancyEvent.objects.get(
            discrepancy_id=discrepancy_id, event_type="OPENED"
        )
        self.assertEqual(
            (row.source_event_type, row.source_event_id, row.command_id),
            ("inventory_discrepancy_event", str(history.pk), history.command_id),
        )
        self.assertEqual(set(self.notices(DISCREPANCY, "EMAIL")), set(notices))

    def test_a_holder_elsewhere_and_a_named_user_who_cannot_see_it_get_nothing(self):
        self.allow("adjust", self.cabinet, role="SUPPLY_OFFICER")
        officer = self.make_user("officer")
        self.grant(officer, "SUPPLY_OFFICER")
        self.target(DISCREPANCY, "USER", self.crew.pk)
        self.open()
        notices = self.notices(DISCREPANCY)
        self.assertNotIn(str(officer.pk), notices)
        self.assertNotIn(str(self.crew.pk), notices)

    def test_a_named_role_and_user_reach_those_who_can_see_it_once_each(self):
        self.allow("view_stock", self.shelf, role="CREW")
        self.grant(self.crew, "CREW")
        self.target(DISCREPANCY, "ROLE", "SUPERVISOR")
        self.target(DISCREPANCY, "USER", self.supervisor.pk)
        self.target(DISCREPANCY, "USER", self.crew.pk)
        self.open()
        notices = self.notices(DISCREPANCY)  # fails on a duplicate
        self.assertIn(str(self.supervisor.pk), notices)
        self.assertIn(str(self.crew.pk), notices)

    def test_a_removed_target_and_an_inactive_user_name_nobody(self):
        self.allow("view_stock", self.shelf, role="CREW")
        self.grant(self.crew, "CREW")
        self.target(DISCREPANCY, "USER", self.crew.pk)
        self.target(DISCREPANCY, "USER", self.crew.pk, enabled=False)
        self.open()
        self.assertNotIn(str(self.crew.pk), self.notices(DISCREPANCY))
        self.target(DISCREPANCY, "USER", self.crew.pk)
        User.objects.filter(pk=self.crew.pk).update(active=False)
        self.open()
        self.assertFalse(
            NotificationOutbox.objects.filter(recipient_user=self.crew, event_type=DISCREPANCY)
        )

    def test_another_agency_is_never_reached_or_named(self):
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other, email="synthetic.stranger@example.org", display_name="X"
        )
        with self.assertRaises(NotificationError) as raised:
            self.target(DISCREPANCY, "USER", stranger.pk)
        self.assertEqual(raised.exception.code, "NOT_FOUND")
        self.open()
        self.assertFalse(NotificationOutbox.objects.filter(organization=other))
        self.assertFalse(NotificationOutbox.objects.filter(recipient_user=stranger))

    def test_an_optional_email_follows_the_preference_and_a_mandatory_one_does_not(self):
        self.preference(self.supervisor, DISCREPANCY, enabled=False)
        self.open()
        self.assertNotIn(str(self.supervisor.pk), self.notices(DISCREPANCY, "EMAIL"))
        self.assertIn(str(self.supervisor.pk), self.notices(DISCREPANCY))
        # A mandatory email reaches them although their preference is off.
        self.mandatory(DISCREPANCY)
        self.open()
        rows = NotificationOutbox.objects.filter(
            recipient_user=self.supervisor, event_type=DISCREPANCY, channel="EMAIL"
        )
        self.assertEqual([row.mandatory for row in rows], [True])

    def test_assigning_tells_the_adjust_holders_and_unassigning_tells_nobody(self):
        discrepancy_id = self.open(quantity=2)
        self.invoke(
            discrepancies.assign_discrepancy,
            discrepancy_id=discrepancy_id,
            revision=1,
            assignee_id=str(self.supervisor.pk),
        )
        assigned = self.notices("inventory.discrepancy_assigned")
        self.assertEqual(set(assigned), {str(self.supervisor.pk)})
        self.invoke(
            discrepancies.assign_discrepancy,
            discrepancy_id=discrepancy_id,
            revision=2,
            assignee_id=None,
        )
        self.assertEqual(len(self.notices("inventory.discrepancy_assigned")), 1)

    def test_an_agency_without_inventory_sees_and_sends_none_of_it(self):
        self.open()
        self.assertTrue(self.notices(DISCREPANCY, "EMAIL"))
        # ChecklistCase subscribes the agency to Ambulance checks only outside invoke().
        with test_agency_modules({VEHICLE_CHECKS}, agency_id=str(self.org.pk)):
            page = inbox.inbox(self.supervisor)
            self.assertFalse([i for i in page["items"] if i["event_type"].startswith("inventory.")])
            sender = StubSender()
            delivery.deliver_pending(str(self.org.pk), sender, base_url="")
            self.assertEqual(sender.calls, 0)

    def test_a_digest_checks_visibility_again_before_sending(self):
        self.preference(self.supervisor, DISCREPANCY, frequency="DAILY")
        self.open()
        self.open()
        held = list(
            NotificationOutbox.objects.filter(
                recipient_user=self.supervisor, event_type=DISCREPANCY, channel="EMAIL"
            )
        )
        self.assertEqual(len(held), 2)
        self.assertTrue(all(row.digest_due_at for row in held))
        due = max(row.digest_due_at for row in held) + timedelta(minutes=1)
        with test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)):
            sender = StubSender()
            self.assertEqual(
                delivery.deliver_pending(str(self.org.pk), sender, base_url="").sent, 0
            )
            self.set_effect("view_stock", self.shelf, "DENY")
            self.set_effect("adjust", self.shelf, "DENY")
            report = digests.send_digests(str(self.org.pk), sender, now=due, base_url="")
        self.assertEqual((report.emails, report.dropped), (0, 2))
        self.assertEqual(sender.calls, 0)
        self.assertEqual(
            sorted(
                NotificationDeliveryEvent.objects.filter(outbox__in=held).values_list(
                    "outcome", "error_code"
                )
            ),
            [("GAVE_UP", "NOT_VISIBLE")] * 2,
        )

    def test_a_digest_is_one_email_of_counts_with_no_payload_text(self):
        self.preference(self.supervisor, DISCREPANCY, frequency="WEEKLY")
        ids = [self.open(), self.open()]
        due = (
            NotificationOutbox.objects.filter(recipient_user=self.supervisor, channel="EMAIL")
            .latest("digest_due_at")
            .digest_due_at
        )
        self.assertEqual(due.astimezone(ZoneInfo(self.org.station_zone)).weekday(), 0)  # Monday
        sender = StubSender()
        with test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)):
            report = digests.send_digests(
                str(self.org.pk), sender, now=due + timedelta(minutes=1), base_url=""
            )
            again = digests.send_digests(
                str(self.org.pk), sender, now=due + timedelta(hours=2), base_url=""
            )
        self.assertEqual((report.emails, report.sent), (1, 2))
        self.assertEqual((again.emails, again.sent), (0, 0))
        (message,) = sender.sent
        self.assertEqual(message.subject, digests.SUBJECT)
        self.assertIn("Discrepancy opened: 2", message.body)
        self.assertIn("/notifications/", message.body)
        for discrepancy_id in ids:
            self.assertNotIn(discrepancy_id, message.body)


class CountNoticeTests(NoticeMixin, CountCase):
    def setUp(self):
        super().setUp()
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        self.stock(5)

    def test_opening_tells_the_managers_who_can_see_it(self):
        self.target("inventory.count_opened", "USER", self.crew.pk)
        count_id = self.open()["count_id"]
        self.assertEqual(
            self.links("inventory.count_opened"),
            {str(self.supervisor.pk): f"/inventory/counts/{count_id}/"},
        )
        history = InventoryCountEvent.objects.get(count_id=count_id, event_type="OPENED")
        row = self.notices("inventory.count_opened")[str(self.supervisor.pk)]
        self.assertEqual(row.source_event_id, str(history.pk))

    def test_a_finished_count_awaits_review_only_while_a_line_differs(self):
        matching = self.open()["count_id"]
        self.record(matching, [self.identity(5)])
        self.finish(matching)
        self.assertFalse(self.notices("inventory.count_awaiting_review"))
        differing = self.open()["count_id"]
        self.record(differing, [self.identity(3)])
        self.finish(differing)
        (row,) = self.notices("inventory.count_awaiting_review").values()
        self.assertEqual(str(row.recipient_user_id), str(self.supervisor.pk))
        self.assertEqual(row.payload["difference_count"], 1)
        self.assertEqual(row.payload["count_id"], differing)

    def test_the_difference_check_reads_the_ledger_once_not_once_per_line(self):
        count_id = self.open()["count_id"]
        self.record(count_id, [self.identity(3)])
        row = InventoryCount.objects.get(pk=count_id)
        with (
            mock.patch(
                "cya.inventory.ledger.balance_at", side_effect=AssertionError("one read per line")
            ),
            CaptureQueriesContext(connection) as queries,
        ):
            self.assertEqual(notices.count_differences(row), 1)
        self.assertEqual(len(queries), 1)

    def test_a_notice_stops_showing_once_the_recipient_loses_access(self):
        count_id = self.open()["count_id"]
        self.record(count_id, [self.identity(3)])
        self.finish(count_id)
        user = User.objects.get(pk=self.supervisor.pk)
        with inventory_on(self.org):
            # opening the count told the supervisor too, so more than one notice is there
            shown = [item["event_type"] for item in inbox.inbox(user)["items"]]
            self.assertIn("inventory.count_awaiting_review", shown)
            self.assertTrue(all(event.startswith("inventory.") for event in shown))
            self.assertEqual(inbox.unread_count(user), len(shown))
            # access revoked after the notice was queued (grants are append-only: a new revision)
            self.set_effect("manage_stock", self.shelf, "NONE")
            self.set_effect("view_stock", self.shelf, "NONE")
            self.assertEqual(inbox.inbox(user), {"items": [], "truncated": False})
            self.assertEqual(inbox.unread_count(user), 0)
        self.assertTrue(self.notices("inventory.count_awaiting_review"))  # the row is kept

    def test_a_differing_spot_count_awaits_review(self):
        body = self.invoke(counts.spot_count, line=self.identity(3)).body
        (row,) = self.notices("inventory.count_awaiting_review").values()
        self.assertEqual(row.deep_link, f"/inventory/counts/{body['count_id']}/")
        self.assertEqual(InventoryCount.objects.get(pk=body["count_id"]).status, "FINISHED")


class HoldNoticeTests(NoticeMixin, HoldCase):
    def test_placing_and_releasing_tell_managers_who_can_see_the_hold(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.allow("manage_stock")  # at the agency root, where an agency hold is read
        self.allow("view_stock", self.shelf)
        self.target("inventory.hold_placed", "USER", self.crew.pk)
        placed = self.place(scope="AGENCY").body
        hold_id = placed["hold_ids"][0]
        self.assertEqual(
            self.links("inventory.hold_placed"),
            {str(self.supervisor.pk): f"/inventory/holds/{hold_id}/"},
        )
        row = self.notices("inventory.hold_placed")[str(self.supervisor.pk)]
        self.assertEqual(
            row.source_event_id,
            str(StockHoldEvent.objects.get(hold_id=hold_id, event_type="PLACED").pk),
        )
        self.assertEqual(row.payload["hold_count"], len(placed["hold_ids"]))
        self.invoke(holds.release_hold, hold_id=hold_id)
        self.assertEqual(set(self.notices("inventory.hold_released")), {str(self.supervisor.pk)})

    def test_a_hold_elsewhere_reaches_no_one_who_cannot_see_it(self):
        # The supervisor manages the shelf only; the hold is on the cabinet. Named as a role, they
        # still get nothing: they cannot see the hold.
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        self.target("inventory.hold_placed", "ROLE", "SUPERVISOR")
        self.place(scope="LOCATION", location_id=self.cabinet)
        self.assertNotIn(str(self.supervisor.pk), self.notices("inventory.hold_placed"))


class TransferNoticeTests(NoticeMixin, TwoStageCase):
    """The audience matrix: the admin manages and views both ends, the supervisor the source only,
    the receiver the destination only, and the crew member neither."""

    def setUp(self):
        super().setUp()
        self.second_supervisor = self.make_user("supervisor2")
        self.grant(self.second_supervisor, "SUPERVISOR")
        for event in ("inventory.transfer_dispatched", "inventory.transfer_received_short"):
            self.target(event, "ROLE", "SUPERVISOR")
            self.target(event, "USER", self.crew.pk)

    def test_dispatch_sends_the_transfer_or_the_incoming_delivery_by_what_each_may_see(self):
        transfer_id = self.dispatched(actor=self.supervisor)
        self.assertEqual(
            self.links("inventory.transfer_dispatched"),
            {
                str(self.admin.pk): f"/inventory/transfers/{transfer_id}/",  # both ends
                str(self.receiver.pk): f"/inventory/transfers/{transfer_id}/receive/",
            },
        )  # the source-only supervisor, the crew member and the actor get nothing

    def test_a_short_close_sends_the_transfer_or_its_shortfall(self):
        transfer_id = self.dispatched(actor=self.supervisor)
        second_receiver = self.make_user("receiver2")
        self.grant(second_receiver, "SUPPLY_OFFICER")
        self.close(transfer_id)  # by the receiver
        shortfall = InventoryTransferShortfall.objects.get(transfer_id=transfer_id)
        self.assertEqual(
            self.links("inventory.transfer_received_short"),
            {
                str(self.admin.pk): f"/inventory/transfers/{transfer_id}/",
                str(second_receiver.pk): f"/inventory/discrepancies/{shortfall.discrepancy_id}/",
            },
        )
        row = self.notices("inventory.transfer_received_short")[str(self.admin.pk)]
        self.assertEqual(row.payload["short_count"], 1)


class AssignmentNoticeTests(NoticeMixin, AssignmentCase):
    def setUp(self):
        super().setUp()
        self.allow("property", self.station)

    def own_recipient(self, user):
        return self.invoke(
            inventory_recipients.create_recipient,
            values={"name": f"Synthetic {user.pk}", "kind": "PERSON", "external": False},
            user_id=str(user.pk),
        ).body["recipient_id"]

    def test_assigning_and_returning_tell_property_holders_and_the_named_assignee(self):
        self.target("inventory.asset_assigned", "USER", self.crew.pk)
        assignment_id = self.assign(assignee_id=self.own_recipient(self.crew), kind="INDEFINITE")
        self.assertEqual(
            self.links("inventory.asset_assigned"),
            {
                str(self.supervisor.pk): f"/inventory/assignments/{assignment_id}/",
                str(self.crew.pk): "/inventory/my-property/",
            },
        )
        row = self.notices("inventory.asset_assigned")[str(self.supervisor.pk)]
        history = PropertyAssignmentEvent.objects.get(
            assignment_id=assignment_id, event_type="ASSIGNED"
        )
        self.assertEqual(row.source_event_id, str(history.pk))
        self.assertEqual(row.payload["asset_id"], self.asset_id)
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(
            set(self.notices("inventory.assignment_returned")), {str(self.supervisor.pk)}
        )

    def test_property_elsewhere_is_not_enough(self):
        self.set_effect("property", self.station, "NONE")
        self.allow("property", self.other_station)
        self.assign(kind="INDEFINITE")
        self.assertNotIn(str(self.supervisor.pk), self.notices("inventory.asset_assigned"))


class IncidentNoticeTests(NoticeMixin, IncidentCase):
    def test_reporting_and_resolving_tell_property_holders(self):
        self.allow("property", self.station)
        self.target("inventory.incident_reported", "USER", self.crew.pk)
        incident_id = self.report()
        self.assertEqual(
            self.links("inventory.incident_reported"),
            {str(self.supervisor.pk): f"/inventory/incidents/{incident_id}/"},
        )
        history = PropertyIncidentEvent.objects.get(incident_id=incident_id, event_type="REPORTED")
        row = self.notices("inventory.incident_reported")[str(self.supervisor.pk)]
        self.assertEqual(row.source_event_id, str(history.pk))
        self.assertEqual(row.payload, {"incident_id": incident_id, "kind": "DAMAGE"})
        self.resolve(incident_id, "UNAVAILABLE")
        (resolved,) = self.notices("inventory.incident_resolved").values()
        self.assertEqual(resolved.payload["outcome"], "UNAVAILABLE")

    def test_the_actor_alone_with_property_hears_nothing(self):
        self.report()
        self.assertFalse(self.notices("inventory.incident_reported"))
