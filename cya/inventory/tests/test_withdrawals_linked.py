"""Withdrawals linked to a problem (SPEC 10.16 INT-3, INT-4, AC-55; issue #610). Both modules."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("vehicle_checks")

from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.models import AuditEvent
from cya.inventory import restocking, withdrawals
from cya.inventory.models import (
    CatalogItem,
    InventoryWithdrawal,
    InventoryWithdrawalEvent,
    InventoryWithdrawalLine,
)
from cya.inventory.tests.test_restocking import BOTH_MODULES, GOWNS, RestockingCase
from cya.inventory.withdrawal_views import (
    withdrawal_detail,
    withdrawal_new,
)
from cya.routing.modules import INVENTORY, test_agency_modules

TRAINING = {"destination": "TRAINING"}
# A draft header written directly, as only its running create command may (issue #684).
INSERT_WITHDRAWAL = (
    "INSERT INTO inventory_withdrawal (id, organization_id, status, destination,"
    " destination_text, notes, revision, created_by_id, created_at)"
    " VALUES (%s, %s, 'DRAFT', %s, %s, '', 1, %s, %s)"
)


class LinkedCase(RestockingCase):
    def linked(self, deficiency, actor=None, **overrides):
        plan = restocking.link_plan(actor or self.admin, deficiency.pk)
        values = {
            "header": plan.header,
            "lines": plan.lines,
            "deficiency_id": str(deficiency.pk),
            **overrides,
        }
        return self.invoke(withdrawals.create_withdrawal, actor, **values).body["withdrawal_id"]

    def header(self, vehicle=None, **extra):
        return {
            "destination": "AMBULANCE",
            "vehicle_id": str((vehicle or self.vehicle).pk),
            **extra,
        }

    def submit(self, withdrawal_id, actor=None):
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        return self.invoke(
            withdrawals.post_withdrawal, actor, withdrawal_id=withdrawal_id, revision=row.revision
        ).body

    def lines_of(self, withdrawal_id):
        return list(
            InventoryWithdrawalLine.objects.filter(withdrawal_id=withdrawal_id).order_by(
                "line_number"
            )
        )

    def call(self, view, method="get", data=None, user=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(
                "/inventory/withdrawals/", {"operation_id": str(uuid4()), **(data or {})}
            )
        else:
            request = factory.get("/inventory/withdrawals/", data or {})
        request.cya_user = user or self.admin
        return view(request, **kwargs)

    def problem_records(self, deficiency):
        """Everything about the problem that a linked withdrawal must leave alone (INT-4)."""
        from cya.checks.models import CheckObligationLink, CheckRecord
        from cya.deficiencies.models import (
            Deficiency,
            DeficiencyEvent,
            DeficiencyEvidence,
            DeficiencyProjection,
        )
        from cya.obligations.models import Obligation

        projection = DeficiencyProjection.objects.get(deficiency=deficiency)
        return {
            "Deficiency": Deficiency.objects.count(),
            "DeficiencyEvent": DeficiencyEvent.objects.count(),
            "DeficiencyEvidence": DeficiencyEvidence.objects.count(),
            "Obligation": Obligation.objects.count(),
            "CheckRecord": CheckRecord.objects.count(),
            "CheckObligationLink": CheckObligationLink.objects.count(),
            "status": projection.status,
            "last_event": str(projection.last_applied_event_id),
        }


class LinkedWithdrawalTests(LinkedCase):
    def test_a_linked_draft_goes_to_the_problems_vehicle_with_the_suggestion_in_base_units(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem(quantity=2)
        withdrawal_id = self.linked(deficiency)
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual(
            (row.status, row.destination, row.vehicle_id, row.deficiency_id),
            ("DRAFT", "AMBULANCE", deficiency.vehicle_id, deficiency.pk),
        )
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual(
            (line.quantity, line.unit_conversion_id, line.base_quantity, str(line.location_id)),
            (4, None, 4, self.shelf),
        )
        # The history records the link: eleven header keys (migration 0042).
        event = InventoryWithdrawalEvent.objects.get(withdrawal_id=withdrawal_id)
        self.assertEqual(len(event.snapshot), 11)
        self.assertEqual(event.snapshot["deficiency_id"], str(deficiency.pk))
        audit = AuditEvent.objects.get(target_type="INVENTORY_WITHDRAWAL", target_id=withdrawal_id)
        self.assertEqual(audit.new_snapshot["values"]["deficiency_id"], str(deficiency.pk))
        # An unlinked withdrawal records the key as null.
        plain = self.invoke(
            withdrawals.create_withdrawal, header={"destination": "TRAINING"}, lines=[]
        ).body["withdrawal_id"]
        snapshot = InventoryWithdrawalEvent.objects.get(withdrawal_id=plain).snapshot
        self.assertEqual((len(snapshot), snapshot["deficiency_id"]), (11, None))

    def test_a_link_is_refused_unless_it_is_offered_and_names_the_problems_vehicle(self):
        self.map()
        deficiency = self.problem()
        unmapped = self.problem(item=self.suction)
        cases = (
            ({"header": self.header(self.vehicles[1])}, "DEFICIENCY_NOT_FOUND"),
            ({"header": {"destination": "TRAINING"}}, "DEFICIENCY_NOT_FOUND"),
            ({"deficiency_id": str(unmapped.pk)}, "DEFICIENCY_NOT_FOUND"),
            ({"deficiency_id": str(uuid4())}, "DEFICIENCY_NOT_FOUND"),
            ({"deficiency_id": "not-an-id"}, "DEFICIENCY_NOT_FOUND"),
        )
        for overrides, reason in cases:
            with self.subTest(overrides=overrides):
                values = {
                    "header": self.header(),
                    "lines": [],
                    "deficiency_id": str(deficiency.pk),
                    **overrides,
                }
                self.assertEqual(self.refusal(withdrawals.create_withdrawal, **values), reason)
        # With Inventory alone a link is not offered (INT-1), whatever the header.
        with self.only({INVENTORY}):
            self.assertEqual(
                self.refusal(
                    withdrawals.create_withdrawal,
                    header={"destination": "AMBULANCE", "destination_text": "Medic 7"},
                    lines=[],
                    deficiency_id=str(deficiency.pk),
                ),
                "LINK_NOT_OFFERED",
            )
        self.assertFalse(InventoryWithdrawal.objects.exists())

    def test_a_mapping_whose_item_stops_being_consumable_no_longer_links(self):
        """A catalog item's tracking mode may change while it has no stock (issue #610 review):
        a mapping made to a consumable that later names returnable stock offers no restocking
        target, so the problem is not linkable and a linked create is refused, writing nothing."""
        self.map()
        deficiency = self.problem()
        self.assertIsNotNone(
            withdrawals.linkable_deficiency(str(self.org.pk), str(deficiency.pk), user=self.admin)
        )
        CatalogItem.objects.filter(pk=self.gloves).update(tracking_mode="RETURNABLE")
        self.assertIsNone(
            withdrawals.linkable_deficiency(str(self.org.pk), str(deficiency.pk), user=self.admin)
        )
        self.assertIsNone(self.panel(deficiency))
        events = InventoryWithdrawalEvent.objects.count()
        self.assertEqual(
            self.refusal(
                withdrawals.create_withdrawal,
                header=self.header(),
                lines=[],
                deficiency_id=str(deficiency.pk),
            ),
            "DEFICIENCY_NOT_FOUND",
        )
        self.assertFalse(InventoryWithdrawal.objects.exists())
        self.assertEqual(InventoryWithdrawalEvent.objects.count(), events)

    def test_a_linked_draft_is_neither_saved_nor_posted_once_its_item_is_inactive(self):
        """CAT-1 (issue #610 review): a linked draft made while its target was active is
        refused once the item is deactivated, on save and on post; it stays a draft."""
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        lines = [
            {
                "item_id": self.gloves,
                "location_id": self.shelf,
                "quantity": 3,
                "picks": [
                    {"balance_id": str(line.picks.get().balance_id), "quantity": 3}
                    for line in self.lines_of(withdrawal_id)
                ],
            }
        ]
        self.deactivate(self.gloves)
        self.assertEqual(
            self.refusal(
                withdrawals.update_withdrawal,
                withdrawal_id=withdrawal_id,
                revision=1,
                header=self.header(),
                lines=lines,
            ),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=withdrawal_id, revision=1),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=withdrawal_id).status, "DRAFT")

    def test_a_linked_draft_is_not_posted_once_its_variant_is_inactive(self):
        gowns = self.catalog_item(GOWNS)
        small = self.variant(gowns, "GWN-1-S")
        self.receive(self.shelf, 10, item_id=gowns, variant_id=small)
        self.map(gowns, variant_id=small)
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        self.assertTrue(self.lines_of(withdrawal_id))
        self.deactivate(gowns, small)
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=withdrawal_id, revision=1),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=withdrawal_id).status, "DRAFT")

    def test_another_agencys_problem_cannot_be_linked(self):
        self.map()
        deficiency = self.problem()
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        # The command looks the problem up in its own agency only, as this does.
        with test_agency_modules(BOTH_MODULES, agency_id=str(other.pk)):
            self.assertIsNone(withdrawals.linkable_deficiency(str(other.pk), str(deficiency.pk)))

    def test_the_link_is_kept_by_every_change_and_never_set_or_changed(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        lines = [
            {
                "item_id": self.gloves,
                "location_id": self.shelf,
                "quantity": 3,
                "picks": [
                    {"balance_id": str(line.picks.get().balance_id), "quantity": 3}
                    for line in self.lines_of(withdrawal_id)
                ],
            }
        ]
        self.assertEqual(
            self.refusal(
                withdrawals.update_withdrawal,
                withdrawal_id=withdrawal_id,
                revision=1,
                header={**self.header(), "deficiency_id": None},
                lines=lines,
            ),
            "INVALID_WITHDRAWAL",
        )
        for header in ({"destination": "TRAINING"}, self.header(self.vehicles[1])):
            with self.subTest(header=header):
                self.assertEqual(
                    self.refusal(
                        withdrawals.update_withdrawal,
                        withdrawal_id=withdrawal_id,
                        revision=1,
                        header=header,
                        lines=lines,
                    ),
                    "LINKED_DESTINATION_FIXED",
                )
        self.invoke(
            withdrawals.update_withdrawal,
            withdrawal_id=withdrawal_id,
            revision=1,
            header=self.header(notes="Synthetic restock"),
            lines=lines,
        )
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.revision, row.deficiency_id), (2, deficiency.pk))
        # An unlinked draft cannot be linked later: the header has no link field.
        plain = self.invoke(withdrawals.create_withdrawal, header=self.header(), lines=[]).body[
            "withdrawal_id"
        ]
        self.assertEqual(
            self.refusal(
                withdrawals.update_withdrawal,
                withdrawal_id=plain,
                revision=1,
                header={**self.header(), "deficiency_id": str(deficiency.pk)},
                lines=[],
            ),
            "INVALID_WITHDRAWAL",
        )

    def test_int4_posting_a_linked_withdrawal_leaves_the_problem_unchanged(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        before = self.problem_records(deficiency)
        body = self.submit(withdrawal_id)
        self.assertIsNotNone(body["transaction_id"])
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.status, row.deficiency_id), ("POSTED", deficiency.pk))
        self.assertEqual(self.problem_records(deficiency), before)


class LinkedWithdrawalDatabaseTests(LinkedCase):
    def assertRefused(self, sql, params=()):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def test_the_database_keeps_the_link_and_its_vehicle(self):
        self.map()
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        for sql, params in (
            (
                "UPDATE inventory_withdrawal SET deficiency_id=NULL, revision=revision+1 "
                "WHERE id=%s",
                [withdrawal_id],
            ),
            (
                "UPDATE inventory_withdrawal SET vehicle_id=%s, revision=revision+1 WHERE id=%s",
                [self.vehicles[1].pk, withdrawal_id],
            ),
            # A raw insert linked to another vehicle, or to a non-ambulance destination.
            (
                "INSERT INTO inventory_withdrawal (id, organization_id, status, destination,"
                " vehicle_id, deficiency_id, destination_text, notes, revision, created_by_id,"
                " created_at) VALUES (%s, %s, 'DRAFT', 'AMBULANCE', %s, %s, '', '', 1, %s, %s)",
                [
                    new_id(),
                    self.org.pk,
                    self.vehicles[1].pk,
                    deficiency.pk,
                    row.created_by_id,
                    row.created_at,
                ],
            ),
            (
                "INSERT INTO inventory_withdrawal (id, organization_id, status, destination,"
                " deficiency_id, destination_text, notes, revision, created_by_id, created_at)"
                " VALUES (%s, %s, 'DRAFT', 'TRAINING', %s, '', '', 1, %s, %s)",
                [new_id(), self.org.pk, deficiency.pk, row.created_by_id, row.created_at],
            ),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)
        row.refresh_from_db()
        self.assertEqual(
            (row.deficiency_id, row.vehicle_id, row.revision),
            (deficiency.pk, deficiency.vehicle_id, 1),
        )


class LinkedPageTests(LinkedCase):
    def test_the_new_page_offers_a_linked_draft_and_creates_it_on_request(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        page = self.call(withdrawal_new, data={"deficiency": str(deficiency.pk)})
        self.assertContains(page, "Restock from a problem")
        self.assertContains(page, "4 each of Synthetic exam glove · each from Synthetic supply")
        # Showing the page creates nothing; only the request does, and it creates a draft.
        self.assertFalse(InventoryWithdrawal.objects.exists())
        created = self.call(
            withdrawal_new, "post", {"action": "link", "deficiency_id": str(deficiency.pk)}
        )
        self.assertEqual(created.status_code, 302)
        row = InventoryWithdrawal.objects.get()
        self.assertEqual((row.status, row.deficiency_id), ("DRAFT", deficiency.pk))
        detail = self.call(withdrawal_detail, withdrawal_id=str(row.pk))
        self.assertContains(detail, "Restocks problem")
        self.assertContains(detail, f"/problems/{deficiency.pk}/")

    def test_with_one_module_the_link_parameter_is_ignored_and_no_link_is_shown(self):
        self.map()
        deficiency = self.problem()
        withdrawal_id = self.linked(deficiency)
        with self.only({INVENTORY}):
            page = self.call(withdrawal_new, data={"deficiency": str(deficiency.pk)})
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "Restock from a problem")
            detail = self.call(withdrawal_detail, withdrawal_id=withdrawal_id)
            self.assertNotContains(detail, "Restocks problem")
            self.assertNotContains(detail, str(deficiency.pk))
            created = self.call(
                withdrawal_new, "post", {"action": "link", "deficiency_id": str(deficiency.pk)}
            )
            self.assertEqual(created.status_code, 400)
        self.assertEqual(InventoryWithdrawal.objects.count(), 1)

    def test_an_unknown_or_unmapped_problem_is_not_found(self):
        unmapped = self.problem()
        for value in (str(unmapped.pk), str(uuid4()), "not-an-id"):
            with self.subTest(value=value), self.assertRaises(Http404):
                self.call(withdrawal_new, data={"deficiency": value})


class LinkedVariantTests(LinkedCase):
    def test_a_whole_item_with_variants_starts_with_no_lines_and_a_variant_choice(self):
        gowns = self.catalog_item(GOWNS)
        small = self.variant(gowns, "GWN-1-S")
        self.variant(gowns, "GWN-1-L")
        self.receive(self.shelf, 10, item_id=gowns, variant_id=small)
        self.map(gowns)
        deficiency = self.problem()
        plan = restocking.link_plan(self.admin, deficiency.pk)
        self.assertEqual(plan.lines, [])
        (seed,) = plan.seeds
        self.assertEqual(seed["target"], "")
        self.assertEqual(
            [label for _value, label in seed["choices"]],
            [
                "Synthetic isolation gown · Size: L · each",
                "Synthetic isolation gown · Size: S · each",
            ],
        )
        withdrawal_id = self.linked(deficiency)
        self.assertEqual(self.lines_of(withdrawal_id), [])
        detail = self.call(withdrawal_detail, withdrawal_id=withdrawal_id)
        self.assertContains(detail, "Choose a variant of Synthetic isolation gown · each")
        self.assertContains(detail, "Suggested: 4 (target 6, counted 2)")
        # The user picks the variant and quantity and saves through the ordinary update.
        saved = self.call(
            withdrawal_detail,
            "post",
            {
                "action": "save",
                "revision": "1",
                "destination": "AMBULANCE",
                "vehicle_id": str(self.vehicle.pk),
                "row_count": "1",
                "line-0-target": f"{gowns}/{small}",
                "line-0-quantity": "4",
                "line-0-unit": "",
                "line-0-location": self.shelf,
            },
            withdrawal_id=withdrawal_id,
        )
        self.assertEqual(saved.status_code, 302)
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual((str(line.variant_id), line.quantity), (small, 4))
        self.submit(withdrawal_id)
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.status, row.deficiency_id), ("POSTED", deficiency.pk))


class LinkedModuleOffTests(LinkedCase):
    MASK_UNIT = "cases"

    def test_a_linked_draft_stays_editable_after_vehicle_checks_is_turned_off(self):
        """The link and vehicle stay fixed; the lines can still be edited and the draft
        posted with Inventory alone (INT-3, issue #610 review)."""
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem(quantity=2)
        withdrawal_id = self.linked(deficiency)
        with self.only({INVENTORY}):
            saved = self.call(
                withdrawal_detail,
                "post",
                {
                    "action": "save",
                    "revision": "1",
                    "destination": "AMBULANCE",
                    "vehicle_id": str(self.vehicle.pk),
                    "row_count": "1",
                    "line-0-target": self.gloves,
                    "line-0-quantity": "3",
                    "line-0-unit": "",
                    "line-0-location": self.shelf,
                },
                withdrawal_id=withdrawal_id,
            )
            self.assertEqual(saved.status_code, 302)
            row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
            self.assertEqual(
                (row.revision, row.destination, row.vehicle_id, row.deficiency_id),
                (2, "AMBULANCE", self.vehicle.pk, deficiency.pk),
            )
            (line,) = self.lines_of(withdrawal_id)
            self.assertEqual(line.quantity, 3)
            # Its destination still cannot change, and no other vehicle can be named.
            for header in ({"destination": "TRAINING"}, self.header(self.vehicles[1])):
                with self.subTest(header=header):
                    self.assertEqual(
                        self.refusal(
                            withdrawals.update_withdrawal,
                            withdrawal_id=withdrawal_id,
                            revision=2,
                            header=header,
                            lines=[],
                        ),
                        "LINKED_DESTINATION_FIXED",
                    )
            # An unlinked ambulance draft still needs a typed name with Inventory alone.
            self.assertEqual(
                self.refusal(withdrawals.create_withdrawal, header=self.header(), lines=[]),
                "VEHICLE_NOT_OFFERED",
            )
            self.submit(withdrawal_id)
        self.assertEqual(InventoryWithdrawal.objects.get(pk=withdrawal_id).status, "POSTED")


class LinkedBoxUnitTests(LinkedCase):
    MASK_UNIT = "Box"

    def test_a_packaging_unit_named_like_the_inspection_unit_is_used(self):
        box = self.unit(self.gloves, "box", 10)
        self.map()
        self.receive(self.shelf, 50)
        deficiency = self.problem(quantity=2)
        (line,) = self.lines_of(self.linked(deficiency))
        self.assertEqual(
            (line.quantity, str(line.unit_conversion_id), line.base_quantity), (4, box, 40)
        )


class LinkedUnmatchedUnitTests(LinkedCase):
    MASK_UNIT = "cases"

    def test_an_unmatched_unit_starts_with_no_lines_and_a_seeded_row(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem(quantity=2)
        withdrawal_id = self.linked(deficiency)
        self.assertEqual(self.lines_of(withdrawal_id), [])
        detail = self.call(withdrawal_detail, withdrawal_id=withdrawal_id)
        self.assertContains(detail, "Not saved yet")
        self.assertContains(detail, "Suggested: 4 cases (target 6, counted 2)")
        # The seeded row names the mapped item and leaves the quantity empty.
        self.assertContains(detail, f'<option value="{self.gloves}" selected>')
        self.assertContains(
            detail,
            '<input id="line-0-quantity" name="line-0-quantity" inputmode="numeric" size="6" '
            'value="">',
        )
        saved = self.call(
            withdrawal_detail,
            "post",
            {
                "action": "save",
                "revision": "1",
                "destination": "AMBULANCE",
                "vehicle_id": str(self.vehicle.pk),
                "row_count": "1",
                "line-0-target": self.gloves,
                "line-0-quantity": "3",
                "line-0-unit": "",
                "line-0-location": self.shelf,
            },
            withdrawal_id=withdrawal_id,
        )
        self.assertEqual(saved.status_code, 302)
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual((line.quantity, line.base_quantity), (3, 3))
        self.assertEqual(
            InventoryWithdrawal.objects.get(pk=withdrawal_id).deficiency_id, deficiency.pk
        )


class LinkedVisibilityTests(LinkedCase):
    """A problem the user may not view is not found for a link (issue #610 review): the problem
    page's own rule, a built-in role in the Problems section, applies to the command, the linked
    new page and the panel's start link."""

    def hidden_from(self, user):
        """The Problems section's role check sees no role for ``user``; others are unchanged."""
        from cya.shell import navigation

        real = navigation.roles_for
        return mock.patch.object(
            navigation,
            "roles_for",
            side_effect=lambda who: frozenset() if who.pk == user.pk else real(who),
        )

    def test_a_user_who_may_not_view_the_problem_cannot_link_it(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        self.allow("withdraw", self.shelf)
        self.allow("view_stock", self.shelf)
        plan = restocking.link_plan(self.supervisor, deficiency.pk)
        self.assertTrue(restocking.panel(self.supervisor, deficiency.pk).may_start)
        with self.hidden_from(self.supervisor):
            self.assertFalse(withdrawals.may_view_problems(self.supervisor))
            self.assertEqual(
                self.refusal(
                    withdrawals.create_withdrawal,
                    self.supervisor,
                    header=plan.header,
                    lines=plan.lines,
                    deficiency_id=str(deficiency.pk),
                ),
                "DEFICIENCY_NOT_FOUND",
            )
            for method, data in (
                ("get", {"deficiency": str(deficiency.pk)}),
                ("post", {"action": "link", "deficiency_id": str(deficiency.pk)}),
            ):
                with self.subTest(method=method), self.assertRaises(Http404):
                    self.call(withdrawal_new, method, data, user=self.supervisor)
                self.assertFalse(restocking.panel(self.supervisor, deficiency.pk).may_start)
        self.assertFalse(InventoryWithdrawal.objects.exists())
        # The same user, able to view problems again, may link it.
        self.linked(deficiency, self.supervisor)
        self.assertEqual(InventoryWithdrawal.objects.get().deficiency_id, deficiency.pk)

    def test_a_linked_withdrawal_hides_its_problem_from_a_user_who_may_not_view_problems(self):
        self.map()
        self.receive(self.shelf, 10)
        deficiency = self.problem()
        self.allow("withdraw", self.shelf)
        self.allow("view_stock", self.shelf)
        withdrawal_id = self.linked(deficiency, self.supervisor)
        url = reverse("deficiencies-detail", args=[deficiency.pk])
        shown = self.call(withdrawal_detail, user=self.supervisor, withdrawal_id=withdrawal_id)
        self.assertContains(shown, url)
        with self.hidden_from(self.supervisor):
            page = self.call(withdrawal_detail, user=self.supervisor, withdrawal_id=withdrawal_id)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, url)
        self.assertNotContains(page, deficiency.summary)
        self.assertNotContains(page, "Restocks problem")
        self.assertNotContains(page, "Posting this withdrawal does not change the problem")
        # The editable draft explains its fixed destination without naming a problem.
        self.assertContains(page, "This withdrawal's destination is fixed and cannot be changed.")
        self.assertNotContains(page, "linked to a problem")
        self.assertContains(shown, "Posting this withdrawal does not change the problem")
