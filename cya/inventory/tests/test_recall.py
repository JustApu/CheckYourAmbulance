"""Recall traceability from the posted ledger (SPEC 10.8 MOV-12, issue #595)."""

from django.test import RequestFactory

from cya.core.models import AuditEvent
from cya.inventory import recall, returns
from cya.inventory.models import InventoryTransferShortfall
from cya.inventory.recall_views import recall_trace
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_two_stage_transfers import (
    DESTINATION_NAME,
    SOURCE_NAME,
    TwoStagePageCase,
)
from cya.routing.modules import INVENTORY, test_agency_modules


class RecallTests(AllocationCase):
    def test_issue_transfer_and_disposal_are_traced_from_the_ledger(self):
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 10, lot="RCL"),
                self.line(self.cabinet, 2, lot="RCL"),
            ],
        )
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 2, lot="RCL")],
            destination="AMBULANCE",
            destination_text="Unit 1",
        )
        self.post(
            "TRANSFER",
            [
                {
                    **self.line(self.shelf, 3, lot="RCL"),
                    "destination_location_id": self.cabinet,
                }
            ],
        )
        self.post(
            "DISPOSITION",
            [self.line(self.shelf, 1, lot="RCL")],
            reason="Expired stock",
        )
        events, more = recall.trace(self.admin, item_id=self.item_id, lot="RCL")
        self.assertFalse(more)
        self.assertEqual(
            {event["kind"] for event in events},
            {"ISSUE", "TRANSFER", "DISPOSITION"},
        )
        by_kind = {event["kind"]: event for event in events}
        issue, transfer, disposal = (
            by_kind["ISSUE"],
            by_kind["TRANSFER"],
            by_kind["DISPOSITION"],
        )
        self.assertEqual((issue["quantity"], issue["destination_name"]), (2, "Ambulance: Unit 1"))
        self.assertEqual(issue["source_name"], "Synthetic supply shelf")
        self.assertEqual(transfer["quantity"], 3)
        self.assertEqual(transfer["source_name"], "Synthetic supply shelf")
        self.assertEqual(transfer["destination_name"], "Synthetic cabinet")
        self.assertEqual(disposal["quantity"], 1)
        self.assertEqual(disposal["reason"], "Expired stock")
        self.assertEqual(disposal["destination_name"], "Synthetic supply shelf")

    def test_transfer_needs_both_endpoints_and_lot_and_case_are_exact(self):
        self.post("RECEIPT", [self.line(self.shelf, 5, lot="RCL")])
        self.post(
            "TRANSFER",
            [
                {
                    **self.line(self.shelf, 2, lot="RCL"),
                    "destination_location_id": self.cabinet,
                }
            ],
        )
        self.allow("view_stock", self.shelf)
        events, _more = recall.trace(self.supervisor, item_id=self.item_id, lot="RCL")
        self.assertEqual(events, [])
        self.allow("view_stock", self.cabinet)
        events, _more = recall.trace(self.supervisor, item_id=self.item_id, lot="RCL")
        self.assertEqual([event["kind"] for event in events], ["TRANSFER"])
        self.assertEqual(
            [
                event["quantity"]
                for event in recall.trace(self.admin, item_id=self.item_id, lot="rcl")[0]
            ],
            [],
        )
        self.assertEqual(
            [
                event["quantity"]
                for event in recall.trace(self.admin, item_id=self.item_id, lot="RCL")[0]
            ],
            [2],
        )

    def test_historical_destination_text_is_used(self):
        self.post("RECEIPT", [self.line(self.shelf, 4, lot="RCL")])
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 1, lot="RCL")],
            destination="CUSTOM",
            destination_text="Synthetic old destination",
        )
        events, _more = recall.trace(self.admin, item_id=self.item_id, lot="RCL")
        self.assertEqual(
            events[0]["destination_name"], "Custom destination: Synthetic old destination"
        )


class RecallPageTests(AllocationCase):
    def call(self, user, data=None):
        request = RequestFactory().get("/inventory/recall/", data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return recall_trace(request)

    def test_recall_page_requires_view_stock_and_disclaims_current_vehicle_contents(self):
        self.assertEqual(self.call(self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_RECALL",
                outcome="DENIED",
                actor_user=self.supervisor,
            ).exists()
        )
        response = self.call(self.admin)
        self.assertContains(response, "Recall trace")
        self.assertContains(response, "does not show or estimate current vehicle contents")
        self.post("RECEIPT", [self.line(self.shelf, 3, lot="RCL")])
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 1, lot="RCL")],
            destination="AMBULANCE",
            destination_text="Unit 2",
        )
        response = self.call(self.admin, {"item_id": self.item_id, "lot": "RCL"})
        self.assertContains(response, "Unit 2")
        self.assertContains(response, "Historical movements")

    def test_recall_keeps_an_exact_ambiguous_item_filter_selected(self):
        duplicate = self.create_item(internal_id="GLV-2")

        response = self.call(self.admin, {"item_id": self.item_id, "lot": "RCL"})

        self.assertContains(response, "current filter; ambiguous label")
        self.assertContains(response, f'value="{self.item_id}" selected')
        self.assertNotContains(response, f'value="{duplicate}"')


class TwoStageRecallTests(TwoStagePageCase):
    """Recall through a two-stage transfer's in-transit location (MOV-8, IAZ-5; 7797907525)."""

    def traced(self, user):
        events, more = recall.trace(user, item_id=self.item_id, lot="L1")
        self.assertFalse(more)
        return [
            (event["kind"], event["quantity"], event["source_name"], event["destination_name"])
            for event in events
        ]

    def test_dispatch_receipt_and_close_short_are_traced_only_with_both_endpoints(self):
        received = self.dispatched(4)
        self.receive(received, [4])
        closed = self.dispatched(2)
        self.close(closed, reason="Synthetic loss in transit")
        legs = [
            ("DISPATCH", 4, SOURCE_NAME, DESTINATION_NAME),
            ("TRANSFER_RECEIPT", 4, SOURCE_NAME, DESTINATION_NAME),
            ("DISPATCH", 2, SOURCE_NAME, DESTINATION_NAME),
            ("TRANSIT_SHORTFALL", 2, SOURCE_NAME, DESTINATION_NAME),
        ]
        self.assertEqual(
            {name: self.traced(user) for name, user in self.classes.items()},
            {"source only": [], "destination only": [], "both ends": legs, "neither": []},
        )
        self.assertEqual(self.traced(self.admin), legs)
        events, _more = recall.trace(self.both, item_id=self.item_id, lot="L1")
        shortfall = events[-1]
        self.assertEqual(shortfall["reason"], "Synthetic loss in transit")
        self.assertEqual(shortfall["label"], "Closed short in transit")

    def test_a_later_return_of_found_stock_leaves_the_transit_history_unchanged(self):
        closed = self.dispatched(2)
        self.close(closed)
        before = self.traced(self.both)
        shortfall = InventoryTransferShortfall.objects.get(transfer_id=closed)
        self.invoke(
            returns.post_return,
            header={"source": "OTHER", "source_text": "Synthetic found later"},
            lines=[
                {
                    "item_id": self.item_id,
                    "location_id": self.cabinet,
                    "quantity": 1,
                    "lot": "L1",
                    "expiry": LATER,
                    "transfer_shortfall_id": str(shortfall.pk),
                }
            ],
        )
        self.assertEqual(self.traced(self.both), before)
        self.assertEqual([row[0] for row in before], ["DISPATCH", "TRANSIT_SHORTFALL"])
