"""Starting transactions from the stock page (issue #796)."""

import datetime
import re
from uuid import uuid4

from django.http import QueryDict
from django.test import RequestFactory
from django.urls import resolve, reverse

from cya.inventory import disposition_reasons, stock_context, stock_workspace
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryDisposition,
    InventoryDispositionPick,
    InventoryDispositionReason,
    InventoryTransferPick,
    InventoryWithdrawalPick,
    LedgerTransaction,
    StockBalance,
)
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_thresholds import ThresholdCase
from cya.routing.modules import INVENTORY, test_agency_modules

SELECTED = re.compile(r'<option value="([^"]+)"\s*selected>')


class ActionCase(ThresholdCase):
    def setUp(self):
        super().setUp()
        disposition_reasons.ensure_default_disposition_reasons(self.org.pk)
        # The first to expire is what a suggestion takes; the tests choose the other.
        self.receive(self.shelf, 5, lot="FIRST", expiry="2030-01-31")
        self.receive(self.shelf, 6, lot="SECOND", expiry="2031-01-31")
        self.first = self.balance("FIRST")
        self.second = self.balance("SECOND")

    def balance(self, lot):
        return str(StockBalance.objects.get(organization=self.org, lot=lot).pk)

    def request(self, method, url, user, data=None):
        path, _mark, query = url.partition("?")
        if method == "post":
            request = RequestFactory().post(url, {"operation_id": str(uuid4()), **data})
        else:
            request = RequestFactory().get(path, QueryDict(query).dict())
        request.cya_user = user or self.admin
        found = resolve(path)
        with test_agency_modules({INVENTORY}):
            return found.func(request, **found.kwargs)

    def open(self, url, user=None):
        return self.request("get", url, user)

    def send(self, name, data, user=None):
        return self.request("post", reverse(name), user, data)

    def links(self, lot="SECOND", user=None, today=None):
        """``{label: address}`` for one lot's row of the stock page."""
        page = stock_workspace.build(user or self.admin, stock_workspace.Filters(), today=today)
        for section in page.sections:
            for row in section.items:
                for variant in row.variants:
                    for group, _here, actions in variant.groups:
                        if group.lot == lot:
                            return {action.label: action.url for action in actions}
        return None

    def address(self, name, **query):
        text = "&".join(f"{key}={value}" for key, value in query.items())
        return f"{reverse(name)}?{text}"


class LinkTests(ActionCase):
    def test_every_action_opens_with_the_chosen_stock_filled_in(self):
        links = self.links()
        self.assertEqual(
            list(links),
            [
                "Issue",
                "Transfer",
                "Receive more",
                "Return",
                "Dispose",
                "Count",
                "Hold",
                "Label",
                "Lot history",
            ],
        )
        before = LedgerTransaction.objects.count()
        for label, url in links.items():
            with self.subTest(action=label):
                page = self.open(url)
                self.assertEqual(page.status_code, 200)
                body = page.content.decode()
                if label != "Label":
                    self.assertIn(self.item_id, SELECTED.findall(body))
                if label not in ("Label", "Lot history"):
                    self.assertIn(self.shelf, SELECTED.findall(body))
                if label in ("Return", "Count", "Hold", "Lot history"):
                    self.assertIn('value="SECOND"', body)
                    self.assertIn('value="2031-01-31"', body)
                if label in ("Issue", "Transfer", "Dispose"):
                    self.assertIn(f'value="{self.second}" checked', body)
                    self.assertIn("lot SECOND, expires 2031-01-31, 6 each at", body)
                self.assertIn("data-stock-return", body)
        self.assertEqual(LedgerTransaction.objects.count(), before)

    def test_receiving_does_not_assume_the_same_lot(self):
        self.assertNotContains(self.open(self.links()["Receive more"]), "SECOND")

    def test_actions_follow_each_permission(self):
        self.allow("view_stock", self.shelf)
        self.assertEqual(set(self.links(user=self.supervisor)), {"Label", "Lot history"})
        self.allow("withdraw", self.shelf)
        self.assertIn("Issue", self.links(user=self.supervisor))
        self.allow("manage_stock", self.shelf)
        links = self.links(user=self.supervisor)
        self.assertLessEqual({"Transfer", "Receive more", "Return", "Count"}, set(links))
        self.assertFalse({"Dispose", "Hold"} & set(links))
        for label, url in links.items():
            with self.subTest(action=label):
                self.assertEqual(self.open(url, self.supervisor).status_code, 200)

    def test_a_returnable_item_is_assigned_and_not_issued(self):
        radio = self.create_item(
            internal_id="RAD-1",
            name="Synthetic radio",
            tracking_mode="RETURNABLE",
            expiry_policy="NOT_TRACKED",
        )
        self.receive(self.shelf, 3, item_id=radio, lot="RADIOS", expiry=None)
        links = self.links("RADIOS")
        self.assertIn("Assign", links)
        self.assertFalse({"Issue", "Return"} & set(links))
        body = self.open(links["Assign"]).content.decode()
        self.assertIn(radio, SELECTED.findall(body))
        self.assertIn(self.shelf, SELECTED.findall(body))

    def test_an_inactive_item_or_variant_is_only_moved_or_cleared(self):
        kept = {"Transfer", "Dispose", "Count", "Hold"}
        for mode, start in (("CONSUMABLE", "Issue"), ("RETURNABLE", "Assign")):
            item = self.create_item(
                internal_id=f"{mode}-1", name=f"Synthetic {mode.lower()} gown", tracking_mode=mode
            )
            small = self.add_variant(item, f"{mode}-1-S", {"Size": "S"})
            self.receive(self.shelf, 3, item_id=item, variant_id=small, lot=mode)
            self.assertLessEqual({start, "Receive more"} | kept, set(self.links(mode)))
            for model, pk in ((CatalogVariant, small), (CatalogItem, item)):
                with self.subTest(mode=mode, inactive=model.__name__):
                    model.objects.filter(pk=pk).update(active=False)
                    links = set(self.links(mode))
                    self.assertFalse({start, "Receive more"} & links)
                    self.assertLessEqual(kept, links)
                    model.objects.filter(pk=pk).update(active=True)

    def test_stock_that_is_not_usable_can_be_disposed_of_but_not_issued(self):
        links = self.links("FIRST", today=datetime.date(2030, 6, 1))
        self.assertFalse({"Issue", "Transfer"} & set(links))
        self.assertIn("Dispose", links)

    def test_an_item_without_stock_can_be_received(self):
        empty = self.create_item(internal_id="EMP-1", name="Synthetic empty thing")
        page = stock_workspace.build(
            self.admin, stock_workspace.Filters(availability="none", item=empty)
        )
        (action,) = page.sections[0].items[0].actions
        self.assertIn(empty, SELECTED.findall(self.open(action.url).content.decode()))
        self.allow("view_stock", self.shelf)
        page = stock_workspace.build(
            self.supervisor, stock_workspace.Filters(availability="none", item=empty)
        )
        self.assertEqual(page.sections[0].items[0].actions, ())

    def test_stock_that_reads_the_same_as_another_choice_has_no_actions(self):
        gown = self.create_item(internal_id="GWN-1", name="Synthetic twin gown")
        first = self.add_variant(gown, "GWN-1-A", {"Size": "S"})
        second = self.add_variant(gown, "GWN-1-B", {"Size": "M"})
        large = self.add_variant(gown, "GWN-1-C", {"Size": "L"})
        # The catalog refuses this, but an older record may still have it.
        CatalogVariant.objects.filter(pk=second).update(attributes={"Size": "S"})
        for variant, lot in ((first, "TWIN-A"), (second, "TWIN-B"), (large, "LARGE")):
            self.receive(self.shelf, 3, item_id=gown, variant_id=variant, lot=lot)
        page = self.open(reverse("inventory-stock"))
        self.assertContains(page, 'aria-label="Issue Synthetic twin gown · Size: L · each from ')
        self.assertContains(
            page,
            'aria-label="Count Synthetic twin gown · Size: L · each from Synthetic supply shelf, lot LARGE"',
        )
        for lot in ("TWIN-A", "TWIN-B"):
            self.assertEqual(self.links(lot), {})
        self.assertIn("Issue", self.links("LARGE"))
        notice = "Another catalog choice reads the same as this one"
        page = self.open(reverse("inventory-stock"))
        self.assertContains(page, notice, count=2)
        CatalogVariant.objects.filter(pk=second).update(attributes={"Size": "M"})
        self.assertIn("Issue", self.links("TWIN-A"))
        self.assertIn("Issue", self.links("TWIN-B"))
        self.assertNotContains(self.open(reverse("inventory-stock")), notice)

    def test_items_with_the_same_name_need_a_distinction_people_can_read(self):
        one = self.create_item(internal_id="TWN-1", name="Synthetic twin strap")
        self.receive(self.shelf, 3, item_id=one, lot="STRAP")
        self.assertIn("Issue", self.links("STRAP"))
        # A property item is never listed here, so it neither blocks an action nor shows.
        self.create_item(
            internal_id="TWN-0",
            name="Synthetic twin strap",
            description="Synthetic property only",
            tracking_mode="INDIVIDUAL",
        )
        self.assertIn("Issue", self.links("STRAP"))
        self.assertNotContains(self.open(reverse("inventory-stock")), "Synthetic property only")
        two = self.create_item(internal_id="TWN-2", name="Synthetic twin strap")
        self.assertEqual(self.links("STRAP"), {})
        empty = stock_workspace.Filters(availability="none", item=two)
        self.assertEqual(stock_workspace.build(self.admin, empty).sections[0].items[0].actions, ())
        CatalogItem.objects.filter(pk=two).update(description="Synthetic long strap")
        self.assertIn("Issue", self.links("STRAP"))
        row = stock_workspace.build(self.admin, empty).sections[0].items[0]
        self.assertIn("description: Synthetic long strap", row.label)
        self.assertEqual([action.label for action in row.actions], ["Receive"])
        self.assertNotIn("TWN-", self.open(reverse("inventory-stock")).content.decode())

    def test_the_page_marks_its_actions_and_rows_for_the_way_back(self):
        request = RequestFactory().get("/inventory/stock/")
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            page = stock_list(request)
        self.assertContains(page, f'id="stock-{self.item_id}"')
        self.assertContains(page, "data-stock-page")
        self.assertContains(page, "data-stock-action")
        self.assertContains(page, "inventory-stock-return")


class ContextTests(ActionCase):
    def named(self, user=None, **query):
        return stock_context.from_query(user or self.admin, query)

    def test_a_group_that_does_not_match_is_left_out(self):
        other = self.create_item(internal_id="OTH-1", name="Synthetic other")
        for query in (
            {"target": other, "source": self.shelf, "group": self.second},
            {"target": self.item_id, "source": self.cabinet, "group": self.second},
            {"target": self.item_id, "source": self.shelf, "group": str(uuid4())},
            {"target": self.item_id, "source": self.shelf, "group": "x"},
        ):
            with self.subTest(query=query):
                found = self.named(**query)
                self.assertEqual((found.item_id, found.location_id), tuple(query.values())[:2])
                self.assertEqual((found.group_id, found.lot, found.expiry), ("", "", ""))

    def test_a_location_the_viewer_may_not_see_is_left_out(self):
        self.allow("view_stock", self.cabinet)
        found = self.named(
            self.supervisor, target=self.item_id, source=self.shelf, group=self.second
        )
        self.assertEqual((found.location_id, found.group_id, found.lot), ("", "", ""))

    def test_an_unknown_item_or_variant_never_becomes_another_item(self):
        gown = self.create_item(internal_id="GWN-1", name="Synthetic gown")
        size = self.add_variant(gown, "GWN-1-L", {"Size": "L"})
        for target in (str(uuid4()), "x", f"{self.item_id}/{size}", f"{gown}/x"):
            with self.subTest(target=target):
                self.assertEqual(self.named(target=target).target, "")
        self.assertEqual(self.named(target=f"{gown}/{size}").target, f"{gown}/{size}")

    def test_a_posted_group_the_viewer_may_not_see_is_not_described(self):
        rows = [{"group": self.second, "group_for": ""}]
        self.allow("view_stock", self.cabinet)
        stock_context.describe_groups(self.supervisor, rows)
        self.assertEqual(rows, [{"group": "", "group_for": ""}])


class ChosenGroupTests(ActionCase):
    def row(self, quantity, location=True, **extra):
        values = {
            "row_count": "1",
            "line_count": "1",
            "action": "save",
            "line-0-target": self.item_id,
            "line-0-quantity": str(quantity),
            "line-0-unit": "",
            "line-0-group": self.second,
            "line-0-group_for": f"{self.item_id}|{self.shelf}",
        }
        if location:
            values["line-0-location"] = self.shelf
        return {**values, **extra}

    def withdraw(self, quantity, **extra):
        response = self.send(
            "inventory-withdrawal-new", {"destination": "TRAINING", **self.row(quantity, **extra)}
        )
        return response, [
            (str(pick.balance_id), pick.quantity)
            for pick in InventoryWithdrawalPick.objects.order_by("pick_number")
        ]

    def test_a_withdrawal_takes_the_chosen_group(self):
        response, picks = self.withdraw(4)
        self.assertEqual((response.status_code, picks), (302, [(self.second, 4)]))
        self.assertContains(self.open(response["Location"]), "data-stock-return")

    def test_clearing_the_box_takes_the_suggestion(self):
        response, picks = self.withdraw(4, **{"line-0-group": ""})
        self.assertEqual((response.status_code, picks), (302, [(self.first, 4)]))

    def test_changing_the_line_takes_the_suggestion_for_what_it_now_says(self):
        self.receive(self.cabinet, 9, lot="THIRD")
        response, picks = self.withdraw(4, **{"line-0-location": self.cabinet})
        self.assertEqual((response.status_code, picks), (302, [(self.balance("THIRD"), 4)]))

    def test_more_than_the_group_holds_is_refused_and_the_entry_is_kept(self):
        response, picks = self.withdraw(7)
        self.assertEqual(picks, [])
        self.assertContains(response, 'value="7"', status_code=response.status_code)
        self.assertGreaterEqual(response.status_code, 400)
        self.assertContains(
            response, f'value="{self.second}" checked', status_code=response.status_code
        )
        self.assertContains(response, "data-stock-return", status_code=response.status_code)

    def test_a_repeated_submission_makes_one_draft(self):
        data = {"destination": "TRAINING", **self.row(2), "operation_id": str(uuid4())}
        first = self.send("inventory-withdrawal-new", data)
        again = self.send("inventory-withdrawal-new", data)
        self.assertEqual(first["Location"], again["Location"])
        self.assertEqual(InventoryWithdrawalPick.objects.count(), 1)

    def test_a_transfer_takes_the_chosen_group(self):
        response = self.send(
            "inventory-transfer-new",
            {
                "source_location_id": self.shelf,
                "destination_location_id": self.cabinet,
                "mode": "IMMEDIATE",
                **self.row(3, location=False),
            },
        )
        self.assertEqual(response.status_code, 302)
        (pick,) = InventoryTransferPick.objects.all()
        self.assertEqual((str(pick.balance_id), pick.quantity), (self.second, 3))

    def reason(self):
        return str(
            InventoryDispositionReason.objects.get(organization=self.org, seed_key="DAMAGED").pk
        )

    def disposed(self):
        return [
            (str(pick.balance_id), pick.quantity)
            for pick in InventoryDispositionPick.objects.order_by("pick_number")
        ]

    def test_a_disposition_takes_the_chosen_group_and_its_groups_can_be_changed(self):
        response = self.send(
            "inventory-disposition-new", {"reason_id": self.reason(), **self.row(4)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.disposed(), [(self.second, 4)])
        draft = InventoryDisposition.objects.get()
        url = reverse("inventory-disposition", args=[draft.pk])
        page = self.open(url)
        self.assertContains(page, "SECOND / 2031-01-31")
        self.assertNotContains(page, "balance id")
        body = page.content.decode()
        basis = re.search(r'name="line-0-basis" value="([^"]+)"', body)[1]
        edited = {
            "action": "save",
            "reason_id": self.reason(),
            "revision": "1",
            **self.row(4, **{"line-0-group": ""}),
            "line-0-basis": basis,
            "line-0-pick_count": "2",
            "line-0-pick-0-balance": self.first,
            "line-0-pick-0-quantity": "1",
            "line-0-pick-1-balance": self.second,
            "line-0-pick-1-quantity": "3",
        }
        self.assertEqual(self.request("post", url, None, edited).status_code, 302)
        self.assertEqual(self.disposed(), [(self.first, 1), (self.second, 3)])
        # A changed quantity no longer says what those groups were chosen for.
        edited |= {"revision": "2", "line-0-quantity": "2"}
        self.assertEqual(self.request("post", url, None, edited).status_code, 302)
        self.assertEqual(self.disposed(), [(self.first, 2)])

    def test_a_disposition_offers_only_locations_where_the_user_may_dispose(self):
        self.allow("view_stock", self.shelf)
        self.allow("view_stock", self.cabinet)
        self.allow("adjust", self.shelf)
        body = self.open(reverse("inventory-disposition-new"), self.supervisor).content.decode()
        self.assertIn(self.shelf, body)
        self.assertNotIn(self.cabinet, body)

    def test_a_disposition_line_with_a_bad_group_quantity_changes_nothing(self):
        data = self.row(4, **{"line-0-group": ""})
        basis = "|".join((self.item_id, "", "", "4", self.shelf))
        for bad in ("x", "1 2", "-1", "1.5"):
            with self.subTest(quantity=bad):
                response = self.send(
                    "inventory-disposition-new",
                    {
                        "reason_id": self.reason(),
                        **data,
                        "line-0-basis": basis,
                        "line-0-pick_count": "1",
                        "line-0-pick-0-balance": self.first,
                        "line-0-pick-0-quantity": bad,
                    },
                )
                self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(InventoryDisposition.objects.exists())
