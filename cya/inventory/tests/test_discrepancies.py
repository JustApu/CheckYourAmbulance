"""Inventory discrepancies (SPEC 10.10 DSC-1, DSC-2, IAZ-2; issue #589)."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied, Plan, run_command
from cya.core.models import AuditEvent
from cya.inventory import corrections, discrepancies
from cya.inventory.commands import authorizer
from cya.inventory.discrepancy_views import discrepancy_detail, discrepancy_list
from cya.inventory.models import (
    InventoryDiscrepancy,
    InventoryDiscrepancyEvent,
    LedgerTransaction,
    StorageLocation,
)
from cya.inventory.tests.test_ledger import LedgerCase
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.installed import requires_module


class DiscrepancyCase(LedgerCase):
    def open(self, actor=None, location_id=None, **fields):
        """Open a discrepancy the way a source command will: inside that command's apply."""
        actor = actor or self.admin
        location = StorageLocation.objects.get(pk=location_id or self.shelf)
        opened = {}

        def build(_actor):
            def apply(receipt, current):
                opened["row"] = discrepancies.open_discrepancy(
                    receipt,
                    current,
                    location=location,
                    **{"kind": "OVERDRAW", "summary": "Synthetic overdraw of 2", **fields},
                )

            return Plan(
                response_body={},
                apply=apply,
                target_type="STORAGE_LOCATION",
                target_id=str(location.pk),
                new_snapshot={"schema_version": 1, "values": {}},
            )

        context = self.context(actor)
        with test_agency_modules({INVENTORY}):
            run_command(
                organization_id=context["organization_id"],
                operation_id=context["operation_id"],
                command_type="TEST_DISCREPANCY_SOURCE",
                request_digest="0" * 64,
                correlation_id=context["correlation_id"],
                request_attempt_id=context["request_attempt_id"],
                authorize=authorizer(context["organization_id"], context["actor_id"]),
                prepare=build,
            )
        return str(opened["row"].pk)

    def post_opening(self, transaction_type, lines, location_id=None, **fields):
        """Post a transaction that opens a discrepancy sourced to itself, as #590 onward will."""
        manager = LedgerTransaction.objects
        real = manager.create
        location = StorageLocation.objects.get(pk=location_id or self.shelf)
        opened = {}

        def create(**kwargs):
            row = real(**kwargs)
            current = SimpleNamespace(
                user=kwargs["actor_user"], roles=kwargs["actor_roles_at_time"]
            )
            opened["id"] = str(
                discrepancies.open_discrepancy(
                    kwargs["command"],
                    current,
                    location=location,
                    source_transaction=row,
                    **{"kind": "OVERDRAW", "summary": "Synthetic overdraw of 2", **fields},
                ).pk
            )
            return row

        with mock.patch.object(manager, "create", side_effect=create):
            posted = self.post(transaction_type, lines)
        return posted, opened["id"]

    def post_correcting(self, original_id, transaction_type, lines):
        """Correct a transaction through its command (LCR-1, #596): take one unit back and post
        the given lines as its replacement; the CORRECTION transaction is returned."""
        original = LedgerTransaction.objects.get(pk=original_id)
        first = original.lines.order_by("line_number").first()
        return self.invoke(
            corrections.correct_transaction,
            transaction_id=original_id,
            revision=corrections.correction_count(original),
            reversals=[{"line_id": str(first.pk), "quantity": 1}],
            reason="Synthetic keying error",
            replacement={"lines": lines},
        ).body["correction_id"]

    def row(self, discrepancy_id):
        return InventoryDiscrepancy.objects.get(pk=discrepancy_id)

    def status(self, discrepancy_id, status, actor=None, reason=""):
        row = self.row(discrepancy_id)
        return self.invoke(
            discrepancies.set_discrepancy_status,
            actor,
            discrepancy_id=discrepancy_id,
            revision=row.revision,
            status=status,
            reason=reason,
        )

    def history(self, discrepancy_id):
        return list(
            InventoryDiscrepancyEvent.objects.filter(discrepancy_id=discrepancy_id)
            .order_by("sequence")
            .values_list("event_type", "status", "note")
        )


class DiscrepancyCommandTests(DiscrepancyCase):
    def test_a_discrepancy_opens_with_its_source_and_moves_through_its_statuses(self):
        posted, opened_id = self.post_opening(
            "RECEIPT", [self.line(self.shelf, 3)], quantity=2, lot="L1"
        )
        opened = self.row(opened_id)
        self.assertEqual(
            (opened.status, opened.revision, opened.quantity, opened.lot), ("OPEN", 1, 2, "L1")
        )
        self.assertEqual(str(opened.source_transaction_id), posted)
        self.status(str(opened.pk), "INVESTIGATING", reason="Checking the shelf")
        self.status(str(opened.pk), "RESOLVED", reason="Found in the back room")
        # A closing that turns out to be wrong may be reopened; the history keeps every step.
        self.status(str(opened.pk), "OPEN", reason="Not found after all")
        self.status(str(opened.pk), "DISMISSED", reason="Counting error at the source")
        row = self.row(str(opened.pk))
        self.assertEqual(
            (row.status, row.dismissal_reason, row.revision),
            ("DISMISSED", "Counting error at the source", 5),
        )
        self.assertEqual(
            [event[:2] for event in self.history(str(opened.pk))],
            [
                ("OPENED", "OPEN"),
                ("STATUS_CHANGED", "INVESTIGATING"),
                ("STATUS_CHANGED", "RESOLVED"),
                ("STATUS_CHANGED", "OPEN"),
                ("STATUS_CHANGED", "DISMISSED"),
            ],
        )
        self.status(str(opened.pk), "INVESTIGATING")
        self.assertEqual(self.row(str(opened.pk)).dismissal_reason, "")
        audited = AuditEvent.objects.filter(
            action="INVENTORY_DISCREPANCY_SET_STATUS", outcome="SUCCEEDED"
        )
        self.assertEqual(audited.count(), 5)

    def test_dismissing_needs_a_reason_and_invalid_changes_are_refused(self):
        discrepancy_id = self.open()
        for status, reason, code in (
            ("DISMISSED", "", "DISMISSAL_REASON_REQUIRED"),
            ("DISMISSED", "   ", "DISMISSAL_REASON_REQUIRED"),
            ("CLOSED", "x", "INVALID_DISCREPANCY_STATUS"),
            ("OPEN", "", "NO_CHANGE"),
            ("RESOLVED", "x" * 2001, "INVALID_DISCREPANCY_REASON"),
            ("RESOLVED", "bad\x00text", "INVALID_DISCREPANCY_REASON"),
        ):
            with self.subTest(status=status, reason=reason[:10]):
                self.assertEqual(
                    self.refusal(
                        discrepancies.set_discrepancy_status,
                        discrepancy_id=discrepancy_id,
                        revision=1,
                        status=status,
                        reason=reason,
                    ),
                    code,
                )
        self.assertEqual(
            self.refusal(
                discrepancies.set_discrepancy_status,
                discrepancy_id=discrepancy_id,
                revision=7,
                status="RESOLVED",
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                discrepancies.set_discrepancy_status,
                discrepancy_id=str(uuid4()),
                revision=1,
                status="RESOLVED",
            ),
            "DISCREPANCY_NOT_FOUND",
        )
        self.assertEqual(self.row(discrepancy_id).revision, 1)

    def test_assignment_notes_and_correction_links(self):
        discrepancy_id = self.open(quantity=2)
        self.invoke(
            discrepancies.assign_discrepancy,
            discrepancy_id=discrepancy_id,
            revision=1,
            assignee_id=str(self.supervisor.pk),
        )
        self.assertEqual(self.row(discrepancy_id).assignee_id, self.supervisor.pk)
        inactive = User.objects.create(
            organization=self.org,
            email="synthetic.inactive@example.org",
            display_name="Synthetic inactive",
            active=False,
        )
        other_org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other_org, email="synthetic.stranger@example.org", display_name="X"
        )
        for assignee in (inactive, stranger):
            with self.subTest(assignee=assignee.display_name):
                self.assertEqual(
                    self.refusal(
                        discrepancies.assign_discrepancy,
                        discrepancy_id=discrepancy_id,
                        revision=2,
                        assignee_id=str(assignee.pk),
                    ),
                    "USER_NOT_FOUND",
                )
        self.invoke(
            discrepancies.assign_discrepancy,
            discrepancy_id=discrepancy_id,
            revision=2,
            assignee_id=None,
        )
        self.assertIsNone(self.row(discrepancy_id).assignee_id)
        self.invoke(
            discrepancies.add_discrepancy_note,
            discrepancy_id=discrepancy_id,
            note="Two boxes were on the truck.\nChecking with the crew.",
        )
        self.assertEqual(
            self.refusal(
                discrepancies.add_discrepancy_note, discrepancy_id=discrepancy_id, note=" "
            ),
            "INVALID_DISCREPANCY_NOTE",
        )
        original = self.post("RECEIPT", [self.line(self.shelf, 2)])
        # An ordinary posting is not a correction, however related it looks.
        self.assertEqual(
            self.refusal(
                discrepancies.link_discrepancy_correction,
                discrepancy_id=discrepancy_id,
                revision=4,
                transaction_id=original,
            ),
            "NOT_A_CORRECTION",
        )
        correction = self.post_correcting(original, "RECEIPT", [self.line(self.shelf, 1)])
        self.invoke(
            discrepancies.link_discrepancy_correction,
            discrepancy_id=discrepancy_id,
            revision=4,
            transaction_id=correction,
        )
        for transaction_id, code in (
            (correction, "CORRECTION_ALREADY_LINKED"),
            (str(uuid4()), "TRANSACTION_NOT_FOUND"),
        ):
            with self.subTest(code):
                self.assertEqual(
                    self.refusal(
                        discrepancies.link_discrepancy_correction,
                        discrepancy_id=discrepancy_id,
                        revision=5,
                        transaction_id=transaction_id,
                    ),
                    code,
                )
        source, sourced = self.post_opening("RECEIPT", [self.line(self.cabinet, 1)])
        self.assertEqual(
            self.refusal(
                discrepancies.link_discrepancy_correction,
                discrepancy_id=sourced,
                revision=1,
                transaction_id=source,
            ),
            "CORRECTION_IS_SOURCE",
        )
        # Linking changes no status and no balance (LCR-1 corrections post on their own).
        self.assertEqual(self.row(discrepancy_id).status, "OPEN")
        self.assertEqual(
            [event[0] for event in self.history(discrepancy_id)],
            ["OPENED", "ASSIGNED", "ASSIGNED", "NOTE_ADDED", "CORRECTION_LINKED"],
        )

    def test_changes_need_adjust_at_the_discrepancys_location_and_denials_are_audited(self):
        discrepancy_id = self.open()
        commands = (
            (discrepancies.set_discrepancy_status, {"revision": 1, "status": "INVESTIGATING"}),
            (discrepancies.assign_discrepancy, {"revision": 1, "assignee_id": None}),
            (discrepancies.add_discrepancy_note, {"note": "Synthetic note"}),
        )
        self.allow("view_stock", self.shelf)
        self.allow("adjust", self.cabinet)
        for command, kwargs in commands:
            with self.subTest(command.__name__), self.assertRaises(CommandDenied):
                self.invoke(command, self.supervisor, discrepancy_id=discrepancy_id, **kwargs)
        self.assertEqual(
            AuditEvent.objects.filter(outcome="DENIED", actor_user=self.supervisor).count(), 3
        )
        self.allow("adjust", self.shelf)
        self.status(discrepancy_id, "INVESTIGATING", actor=self.supervisor)
        self.assertEqual(self.row(discrepancy_id).status, "INVESTIGATING")

    @requires_module("vehicle_checks")
    def test_a_discrepancy_is_not_a_deficiency_and_has_no_deadline(self):
        from cya.vehicle_checks.testing import Deficiency

        before = Deficiency.objects.count()
        discrepancy_id = self.open()
        self.status(discrepancy_id, "INVESTIGATING")
        self.assertEqual(Deficiency.objects.count(), before)
        fields = {field.name for field in InventoryDiscrepancy._meta.get_fields()}
        self.assertFalse({"due_at", "deadline", "escalated_at", "deficiency"} & fields)

    def test_opening_refuses_a_callers_mistakes(self):
        other_org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = StorageLocation.objects.create(organization=other_org, name="Other shelf")
        item = self.item_id
        for fields in (
            {"kind": "MYSTERY"},
            {"quantity": 0},
            {"quantity": -2},
            {"quantity": True},
            {"summary": "  "},
            {"summary": "x" * 201},
            {"item": _foreign_item(other_org)},
        ):
            with self.subTest(fields=list(fields)), self.assertRaises(ValueError):
                self.open(**fields)
        # A discrepancy is opened by its source's own command, never by a later one.
        earlier = self.post("RECEIPT", [self.line(self.shelf, 1)])
        with self.assertRaises(ValueError):
            self.open(source_transaction=_transaction(earlier))
        self.assertFalse(InventoryDiscrepancy.objects.exists())
        with self.assertRaises(ValueError):
            self.open(location_id=foreign.pk, item=_item(item))


def _transaction(transaction_id):
    from cya.inventory.models import LedgerTransaction

    return LedgerTransaction.objects.get(pk=transaction_id)


def _item(item_id):
    from cya.inventory.models import CatalogItem

    return CatalogItem.objects.get(pk=item_id)


def _foreign_item(organization):
    from cya.inventory.models import CatalogItem

    return CatalogItem.objects.create(
        organization=organization,
        internal_id="SYN-FOREIGN",
        name="Other agency item",
        base_unit="each",
        kind="SERVICE",
    )


class DiscrepancyDatabaseTests(DiscrepancyCase):
    def test_the_database_keeps_facts_fixed_history_append_only_and_rows_forever(self):
        discrepancy_id = self.open(quantity=2)
        self.status(discrepancy_id, "DISMISSED", reason="Synthetic reason")
        for sql in (
            "UPDATE inventory_discrepancy SET quantity=3, revision=revision+1 WHERE id=%s",
            "UPDATE inventory_discrepancy SET kind='COUNT_DIFFERENCE', revision=revision+1 "
            "WHERE id=%s",
            "UPDATE inventory_discrepancy SET summary='changed', revision=revision+1 WHERE id=%s",
            "UPDATE inventory_discrepancy SET status='INVESTIGATING' WHERE id=%s",
            "UPDATE inventory_discrepancy SET status='OPEN', revision=revision+1 WHERE id=%s",
            "DELETE FROM inventory_discrepancy WHERE id=%s",
            "UPDATE inventory_discrepancy_event SET note='x' WHERE discrepancy_id=%s",
            "DELETE FROM inventory_discrepancy_event WHERE discrepancy_id=%s",
        ):
            with self.subTest(sql=sql[:60]), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [discrepancy_id])
        row = self.row(discrepancy_id)
        self.assertEqual((row.status, row.quantity, row.revision), ("DISMISSED", 2, 2))

    def test_the_database_opens_discrepancies_open_and_attributes_every_event(self):
        location = StorageLocation.objects.get(pk=self.shelf)
        for extra in ({"status": "RESOLVED"}, {"revision": 2}, {"assignee": self.admin}):
            with self.subTest(extra=list(extra)), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    InventoryDiscrepancy.objects.create(
                        organization=self.org,
                        kind="OVERDRAW",
                        location=location,
                        summary="Synthetic",
                        opened_at=location_time(),
                        **extra,
                    )
        discrepancy_id = self.open()
        opened = InventoryDiscrepancyEvent.objects.get(discrepancy_id=discrepancy_id)
        for changes in (
            {"sequence": 2, "event_type": "NOTE_ADDED", "note": "Forged"},
            {"sequence": 2, "event_type": "OPENED"},
            {"sequence": 2, "event_type": "STATUS_CHANGED", "status": "RESOLVED"},
        ):
            with self.subTest(changes=changes), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    InventoryDiscrepancyEvent.objects.create(
                        organization=self.org,
                        discrepancy_id=discrepancy_id,
                        command=opened.command,
                        actor_user=opened.actor_user,
                        recorded_at=opened.recorded_at,
                        **{"status": "OPEN", **changes},
                    )
        self.assertEqual(
            InventoryDiscrepancyEvent.objects.filter(discrepancy_id=discrepancy_id).count(), 1
        )

    def test_the_opening_event_of_a_sourced_discrepancy_is_its_sources_command(self):
        source, _sourced = self.post_opening("RECEIPT", [self.line(self.shelf, 2)])
        other = InventoryDiscrepancyEvent.objects.get(discrepancy_id=self.open())
        location = StorageLocation.objects.get(pk=self.shelf)
        with transaction.atomic():
            forged = InventoryDiscrepancy.objects.create(
                organization=self.org,
                kind="OVERDRAW",
                location=location,
                summary="Synthetic forged opening",
                source_transaction_id=source,
                opened_at=other.recorded_at,
            )
        # Another command's receipt, attributed in every other way, cannot open it.
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryDiscrepancyEvent.objects.create(
                organization=self.org,
                discrepancy=forged,
                command=other.command,
                actor_user=other.actor_user,
                sequence=1,
                event_type="OPENED",
                status="OPEN",
                recorded_at=other.recorded_at,
            )
        self.assertFalse(InventoryDiscrepancyEvent.objects.filter(discrepancy=forged).exists())

    def test_the_database_links_only_corrections(self):
        discrepancy_id = self.open()
        original = self.post("RECEIPT", [self.line(self.shelf, 2)])
        correction = self.post_correcting(original, "RECEIPT", [self.line(self.shelf, 1)])
        self.invoke(
            discrepancies.link_discrepancy_correction,
            discrepancy_id=discrepancy_id,
            revision=1,
            transaction_id=correction,
        )
        linked = InventoryDiscrepancyEvent.objects.get(
            discrepancy_id=discrepancy_id, event_type="CORRECTION_LINKED"
        )
        # A genuine link receipt, attributed in every other way, cannot link a plain posting.
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryDiscrepancyEvent.objects.create(
                organization=self.org,
                discrepancy_id=discrepancy_id,
                command=linked.command,
                actor_user=linked.actor_user,
                sequence=3,
                event_type="CORRECTION_LINKED",
                status="OPEN",
                correction_transaction_id=original,
                recorded_at=linked.recorded_at,
            )
        self.assertEqual(
            InventoryDiscrepancyEvent.objects.filter(discrepancy_id=discrepancy_id).count(), 2
        )

    def test_concurrent_changes_to_one_discrepancy_have_one_winner(self):
        discrepancy_id = self.open()
        barrier = threading.Barrier(2)

        def change(status):
            try:
                barrier.wait(timeout=10)
                self.status_at(discrepancy_id, status, revision=1)
                return "applied"
            except Exception as error:  # noqa: BLE001 - the loser's reason is the result
                return getattr(error, "reason_code", type(error).__name__)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(change, ("RESOLVED", "INVESTIGATING")))
        self.assertEqual(results, ["STALE_REVISION", "applied"])
        self.assertEqual(self.row(discrepancy_id).revision, 2)
        self.assertEqual(len(self.history(discrepancy_id)), 2)

    def status_at(self, discrepancy_id, status, revision):
        return self.invoke(
            discrepancies.set_discrepancy_status,
            discrepancy_id=discrepancy_id,
            revision=revision,
            status=status,
        )


def location_time():
    from django.utils import timezone

    return timezone.now()


class DiscrepancyPageTests(DiscrepancyCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/discrepancies/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_pages_show_only_viewable_locations_and_a_refused_list_is_audited(self):
        shelf = self.open(summary="Synthetic shelf difference")
        cabinet = self.open(location_id=self.cabinet, summary="Synthetic cabinet difference")
        response = self.call(discrepancy_list, self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_DISCREPANCIES", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.allow("view_stock", self.shelf)
        listed = self.call(discrepancy_list, self.supervisor)
        self.assertContains(listed, "Overdraw")
        self.assertContains(listed, f"/inventory/discrepancies/{shelf}/")
        self.assertNotContains(listed, cabinet)
        self.assertContains(
            self.call(discrepancy_detail, self.supervisor, discrepancy_id=shelf),
            "Synthetic shelf difference",
        )
        # IAZ-5: a discrepancy the user may not view is not found.
        with self.assertRaises(Http404):
            self.call(discrepancy_detail, self.supervisor, discrepancy_id=cabinet)
        page = self.call(discrepancy_detail, self.supervisor, discrepancy_id=shelf)
        self.assertNotContains(page, "Work on it")
        self.assertContains(page, "no deadline")

    def test_a_source_is_linked_only_where_its_transaction_may_be_opened(self):
        self.allow("view_stock", self.shelf)
        for place, linked in ((self.shelf, True), (self.cabinet, False)):
            posted, opened = self.post_opening("RECEIPT", [self.line(place, 4)])
            with self.subTest(linked=linked):
                page = self.call(discrepancy_detail, self.supervisor, discrepancy_id=opened)
                check = self.assertContains if linked else self.assertNotContains
                check(page, posted)
                self.assertContains(
                    self.call(discrepancy_detail, self.admin, discrepancy_id=opened), posted
                )

    def test_a_manager_changes_status_assigns_and_adds_notes_from_the_page(self):
        discrepancy_id = self.open()
        page = self.call(discrepancy_detail, self.admin, discrepancy_id=discrepancy_id)
        self.assertContains(page, "Work on it")
        refused = self.call(
            discrepancy_detail,
            self.admin,
            "post",
            {"action": "status", "revision": "1", "status": "DISMISSED", "reason": ""},
            discrepancy_id=discrepancy_id,
        )
        self.assertContains(refused, "Give a reason to dismiss", status_code=409)
        for data in (
            {"action": "status", "revision": "1", "status": "INVESTIGATING", "reason": "Looking"},
            {"action": "assign", "revision": "2", "assignee": str(self.supervisor.pk)},
            {"action": "note", "note": "Synthetic note from the page"},
        ):
            with self.subTest(action=data["action"]):
                response = self.call(
                    discrepancy_detail, self.admin, "post", data, discrepancy_id=discrepancy_id
                )
                self.assertEqual(response.status_code, 302)
        row = self.row(discrepancy_id)
        self.assertEqual((row.status, row.assignee_id), ("INVESTIGATING", self.supervisor.pk))
        shown = self.call(discrepancy_detail, self.admin, discrepancy_id=discrepancy_id)
        self.assertContains(shown, "Synthetic note from the page")
        bad = self.call(
            discrepancy_detail,
            self.admin,
            "post",
            {"action": "unknown"},
            discrepancy_id=discrepancy_id,
        )
        self.assertEqual(bad.status_code, 400)
