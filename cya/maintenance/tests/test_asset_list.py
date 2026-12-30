"""The equipment list with the state of its checks and its filters (SPEC EQC-16, issue #842)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cya.equipment_maintenance import asset_list, asset_pages
from cya.maintenance import assets, check_gate
from cya.maintenance.access import user_groups
from cya.maintenance.tests.test_asset_problem_commands import CHECK
from cya.maintenance.tests.test_asset_states import StatesCase
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, test_agency_modules
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency_case import other_agency
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


@override_settings(**real_collaborator_settings())
class AssetListTests(RoutingAuditCleanup, StatesCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.url = reverse("equipment-assets")

    def as_(self, user):
        return self.harness.sign_in(user.idp_subject)[0]

    def listed_tags(self, *when, user=None, **query):
        found = asset_list.listing(
            user or self.admin, query, self.when(*when), offset=0, size=asset_pages.PAGE_SIZE
        )
        self.assertEqual(found["total"], len(found["rows"]))
        return [row["record"].asset_tag for row in found["rows"]]

    def tag(self, asset_id):
        return assets.asset_contexts(self.admin, [asset_id])[asset_id].asset_tag

    def test_each_state_finds_the_assets_that_are_in_it(self):
        self.generate(0, 5, 30)
        flares = self.flares(0, 5)
        with self.at(0, 6):
            self.record(self.pin(flares), observed_date=self.first_day.isoformat())
        self.check(0, 6, outcome="FAILED")
        change = assets.set_equipment_asset_status
        self.set_status(self.pumps[1], change, 0, 6, status="OUT_OF_SERVICE")
        monitor = self.tag(self.asset_id)
        for when, state, expected in (
            ((0, 7), "due", {monitor, "PUMP-7", "PUMP-9"}),
            ((0, 9), "due", set()),
            ((0, 9), "overdue", {monitor, "PUMP-7", "PUMP-9"}),
            ((0, 9), "attention", {monitor}),
            ((0, 9), "expiring", {"FLARE-1"}),
            ((1, 9), "expired", {"FLARE-1"}),
            ((0, 9), "out_of_service", {"PUMP-8"}),
            ((0, 9), "no such state", set()),
        ):
            with self.subTest(when=when, state=state):
                self.assertEqual(set(self.listed_tags(*when, state=state)), expected)
        self.assertEqual(len(self.listed_tags(0, 9)), len(assets.asset_subjects(self.org_id)))

    def test_place_and_category_narrow_the_list_together_with_the_state(self):
        self.generate(0, 5, 30)
        with self.at(0, 5):
            assets.create_equipment_asset(
                values={"asset_tag": "BAG-1", "name": "Bag", "category": "Bags"},
                **self.context(self.admin),
            )
        self.set_place(self.pumps[0], "Training room")
        self.assertEqual(self.listed_tags(0, 7, category="Bags"), ["BAG-1"])
        self.assertEqual(self.listed_tags(0, 7, category="Bags", state="due"), [])
        self.assertEqual(self.listed_tags(0, 7, place="Training room", state="due"), ["PUMP-7"])
        self.assertEqual(self.listed_tags(0, 7, place="No such place"), [])

    def set_place(self, asset_id, name):
        revision = assets.asset_contexts(self.admin, [asset_id])[asset_id].revision
        with self.at(0, 5):
            assets.move_equipment_asset(
                asset_id=asset_id,
                revision=revision,
                place_kind="NAMED",
                place_name=name,
                **self.context(self.admin),
            )

    def test_a_place_that_may_not_be_seen_is_not_named_or_found(self):
        self.set_place(self.pumps[0], "Locked cabinet")
        real = assets.asset_contexts

        def withheld(user, asset_ids):
            return {
                pk: record._replace(place_kind="NOT_VISIBLE", place_label="Place not visible")
                for pk, record in real(user, asset_ids).items()
            }

        with patch.object(assets, "asset_contexts", withheld):
            self.assertEqual(self.listed_tags(0, 7, place="Locked cabinet"), [])
            page = self.as_(self.crew).get(self.url)
        self.assertContains(page, "Place not visible")
        self.assertNotContains(page, "Locked cabinet")

    def test_the_page_says_what_is_left_and_keeps_its_filters_from_page_to_page(self):
        self.generate(0, 5, 30)
        self.check(0, 6)
        client = self.as_(self.crew)
        with self.at(0, 9), patch.object(asset_pages, "PAGE_SIZE", 1):
            page = client.get(self.url, {"state": "overdue", "offset": "1"})
            self.assertContains(page, "Assets 2 to 2 of 4 that match.")
            self.assertContains(page, "?state=overdue&amp;offset=0")
            self.assertContains(page, "?state=overdue&amp;offset=2")
            self.assertContains(page, '<option value="overdue" selected>Overdue</option>')
            # Past the end is the last page.
            last = client.get(self.url, {"state": "overdue", "offset": "900"})
            self.assertContains(last, "Assets 4 to 4 of 4 that match.")
            nothing = client.get(self.url, {"state": "expired"})
            self.assertContains(nothing, "No asset matches these filters.")
        with self.at(0, 9):
            page = client.get(self.url)
        self.assertContains(page, "1 item left, due ")
        self.assertContains(page, "Not yet")

    def test_someone_who_may_only_check_equipment_has_the_list_and_no_custody(self):
        # The fixture gives the crew only this group.
        self.assertEqual(user_groups(self.crew, EQUIPMENT_MAINTENANCE), {CHECK})
        client = self.as_(self.crew)
        with patch.object(assets, "custody_contexts") as custody:
            page = client.get(self.url)
        self.assertEqual(page.status_code, 200)
        custody.assert_not_called()
        self.assertContains(page, reverse("equipment-asset", args=[self.asset_id]))
        self.assertNotContains(page, reverse("equipment-maintenance-vendors"))
        self.assertContains(client.get("/"), self.url)

    def test_someone_without_the_groups_and_an_agency_without_the_module_have_no_list(self):
        self.groups("SUPPLY_OFFICER")
        self.assertEqual(self.as_(self.officer).get(self.url).status_code, 403)
        client = self.as_(self.crew)
        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY}),
        ):
            self.assertEqual(client.get(self.url).status_code, 404)

    def test_while_equipment_checks_are_closed_the_list_is_as_it_was(self):
        self.generate(0, 5, 30)
        client = self.as_(self.admin)
        with self.at(0, 9), patch.object(check_gate, "_OPEN", False):
            page = client.get(self.url, {"state": "overdue"})
        self.assertContains(page, "PUMP-7")
        for text in ("Last fully checked", "Overdue", "Filter the assets", "No checklist"):
            self.assertNotContains(page, text)

    def test_another_agency_s_assets_are_never_listed(self):
        other, stranger = other_agency()
        with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(other.pk)):
            self.assertEqual(self.listed_tags(0, 7, user=stranger), [])
            self.assertEqual(self.listed_tags(0, 7, user=stranger, state="due"), [])

    def test_the_page_reads_only_its_own_assets_unless_a_state_is_asked(self):
        def queries(**query):
            with CaptureQueriesContext(connection) as made:
                self.listed_tags(0, 7, **query)
            return len(made.captured_queries)

        with patch.object(asset_list, "asset_states", wraps=asset_list.asset_states) as read:
            asset_list.listing(self.admin, {}, self.when(0, 7), offset=0, size=2)
            self.assertEqual(len(list(read.call_args.args[1])), 2)
            asset_list.listing(self.admin, {"state": "due"}, self.when(0, 7), offset=0, size=2)
            everything = assets.asset_subjects(self.org_id)
            self.assertEqual(list(read.call_args.args[1]), everything)
        self.assertEqual(queries(), queries(state="due"))

    def test_the_plain_list_opens_when_the_states_cannot_be_worked_out(self):
        self.generate(0, 5, 30)
        target = "cya.vehicle_checks.facade.asset_newest_due_times"
        for user in (self.admin, self.crew):  # the crew may only check equipment
            client = self.as_(user)
            with (
                self.subTest(user=user.display_name),
                self.at(0, 9),
                patch(target, side_effect=assets.TooManyStatusChanges("x")),
            ):
                page = client.get(self.url, {"state": "overdue"})
                self.assertContains(page, "The state of the checks is unavailable right now.")
                self.assertContains(page, "PUMP-7")
                self.assertNotContains(page, "Filter the assets")
