"""Finding an item on a vehicle (SPEC 15.4.0 §4.9 LOC-1 to LOC-5, LOC-7; issue #203 part B)."""

from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError
from django.test import Client, SimpleTestCase

from cya.accounts.returns import sign_in_location
from cya.attention.checklist import vehicle_label_rows
from cya.checklists.aliases import fold
from cya.core.models import CommandReceipt
from cya.inspections import item_search
from cya.inspections.tests.test_crew_ui import CrewUiCase

ORG, VEHICLE = "org", "vehicle"


def row(item, label, *, kit=None, compartment=None, system=None, requirement=None):
    place = {"c1": "Cab", "c2": "Rear cabinet", "s1": "Oxygen system"}
    return SimpleNamespace(
        item_id=item,
        item_label=label,
        kit_id=kit,
        kit_label=None,
        kind="PRESENCE_CONDITION",
        compartment_id=compartment,
        compartment_label=place.get(compartment),
        system_id=system,
        system_label=place.get(system),
        item_requirement_id=requirement,
    )


def text(parts):
    return "".join(p.text for p in parts)


def marked(parts):
    return [p.text for p in parts if p.marked]


class SearchLogicTests(SimpleTestCase):
    """The matching, paths and order, over a layout given directly (no database)."""

    # The vehicle's own place order (CFG-2): compartments c1, c2, then system s1, then Not placed.
    ORDER = {"c1": 0, "c2": 1, "s1": 2, item_search.NOT_PLACED: 4}

    def search(self, query, rows, *, aliases=None, kits=None, presence=(), order=None):
        kits = kits or {}
        names = {k: v[0] for k, v in kits.items()}
        instances = {k: v[1] for k, v in kits.items()}
        definitions = {k: v[2] for k, v in kits.items() if v[2]}
        with (
            mock.patch.object(item_search, "_place_order", return_value=order or self.ORDER),
            mock.patch.object(item_search, "vehicle_label_rows", return_value=tuple(rows)) as read,
            mock.patch.object(item_search, "names_in_force", return_value=aliases or {}),
            mock.patch.object(
                item_search, "_kit_names", return_value=(names, instances, definitions)
            ),
            mock.patch.object(item_search, "_presence_items", return_value=set(presence)),
            # Each place's revisions: c1 was revised once (c1, c1b); the others have one.
            mock.patch.object(
                item_search,
                "_same_place",
                side_effect=lambda _o, _v, ids: {
                    i: ("c1", "c1b") if i == "c1" else (i,) for i in ids
                },
            ),
        ):
            result = item_search.search_vehicle(ORG, VEHICLE, query)
        return result, read

    def test_the_folded_text_and_its_origin_agree_with_fold(self):
        for sample in ("  Épi  pen ", "Straße", "ﬁle", "a¨b", "Ångström\tkit", "", " "):
            with self.subTest(sample=sample):
                folded, origin = item_search.folded_with_origin(sample)
                self.assertEqual(folded, fold(sample))
                self.assertEqual(len(origin), len(folded))

    def test_a_word_beginning_matches_ignoring_case_and_accents_and_is_marked(self):
        rows = [
            row("i1", "Oxygen mask", compartment="c1"),
            row("i2", "Épinéphrine auto-injector", compartment="c1"),
            row("i3", "Hypoxygen", compartment="c1"),
        ]
        result, _read = self.search("OX", rows)
        self.assertEqual([text(r.item) for r in result.results], ["Oxygen mask"])
        self.assertEqual(marked(result.results[0].item), ["Ox"])
        result, _read = self.search("epine", rows)
        self.assertEqual(marked(result.results[0].item), ["Épiné"])
        self.assertEqual(text(result.results[0].item), "Épinéphrine auto-injector")
        result, _read = self.search("inj", rows)  # a word after a hyphen begins too
        self.assertEqual(marked(result.results[0].item), ["inj"])
        result, _read = self.search("oxygen ma", rows)  # several words, as typed
        self.assertEqual(marked(result.results[0].item), ["Oxygen ma"])

    def test_fewer_than_two_characters_reads_nothing(self):
        for query in ("", "a", "  b  ", None):
            with self.subTest(query=query):
                result, read = self.search(query, [row("i1", "Oxygen mask")])
                self.assertTrue(result.too_short)
                self.assertEqual(result.results, ())
                read.assert_not_called()

    def test_an_alternate_name_matches_and_is_shown_beside_the_item(self):
        rows = [row("i1", "Bag-valve-mask", compartment="c1"), row("i2", "BVM charger")]
        result, _read = self.search("bvm", rows, aliases={"i1": ["Ambu bag", "BVM"]})
        by_item = {r.item_id: r for r in result.results}
        self.assertEqual(marked(by_item["i1"].alias), ["BVM"])
        self.assertEqual(marked(by_item["i1"].item), [])
        # When the item's own name matched, no alternate name is shown.
        self.assertIsNone(by_item["i2"].alias)

    def test_a_kit_name_finds_the_kit_and_its_contents_with_their_path(self):
        rows = [
            row("i1", "Oxygen mask", kit="k1", compartment="c1"),
            row("i2", "OPA set", kit="k1", compartment="c1"),
            row("i3", "Gauze", kit="k2", compartment="c2"),
        ]
        kits = {"k1": ("Airway Kit", "Airway 1", "d1"), "k2": ("Trauma Kit", "Trauma 1", "d2")}
        result, _read = self.search("airway", rows, kits=kits)
        self.assertEqual(
            [r.path_text for r in result.results],
            ["Cab › Airway Kit › OPA set", "Cab › Airway Kit › Oxygen mask"],
        )
        self.assertEqual(marked(result.results[0].kit), ["Airway"])
        self.assertIsNone(result.results[0].instance)  # one instance of that kit

    def test_the_instance_is_named_when_the_vehicle_has_more_than_one_of_that_kit(self):
        rows = [
            row("i1", "Gauze", kit="k1", compartment="c1"),
            row("i1", "Gauze", kit="k2", compartment="c2"),
            row("i1", "Gauze", compartment="c2", requirement="r1"),
        ]
        kits = {"k1": ("Trauma Kit", "Trauma 1", "d1"), "k2": ("Trauma Kit", "Trauma 2", "d1")}
        result, _read = self.search("gauze", rows, kits=kits)
        self.assertEqual(
            [r.path_text for r in result.results],
            [
                "Cab › Trauma Kit (Trauma 1) › Gauze",
                "Rear cabinet › Gauze",
                "Rear cabinet › Trauma Kit (Trauma 2) › Gauze",
            ],
        )
        # An item kept in more than one place appears once for each (LOC-4).
        self.assertEqual(result.total, 3)
        loose = [r for r in result.results if r.kit_id is None]
        self.assertEqual([(r.item_requirement_id, r.kit) for r in loose], [("r1", None)])

    def test_not_placed_and_systems_are_places_and_presence_lines_are_left_out(self):
        rows = [
            row("i1", "Spare oxygen cylinder"),
            row("i2", "Oxygen regulator", system="s1"),
            row("p1", "Oxygen kit present", kit="k1", compartment="c1"),
        ]
        result, _read = self.search(
            "oxygen", rows, kits={"k1": ("Oxygen Kit", "Oxygen 1", "d1")}, presence={"p1"}
        )
        self.assertEqual(
            [r.path_text for r in result.results],
            ["Oxygen system › Oxygen regulator", "Not placed › Spare oxygen cylinder"],
        )
        # Each result names its place now (LOC-6 compares it with a session's pinned row).
        self.assertEqual([r.place_id for r in result.results], ["s1", None])
        self.assertEqual([r.place_ids for r in result.results], [("s1",), ()])

    def test_results_follow_the_vehicles_place_order_then_item_name_and_stop_at_fifty(self):
        # The checklist lists c2 first, but the vehicle orders c1 before c2 (CFG-2), and the
        # vehicle's order is the one shown (LOC-4).
        rows = [row(f"z{i}", f"Zeta item {i:02}", compartment="c2") for i in range(30)]
        rows += [row(f"a{i}", f"Alpha item {i:02}", compartment="c1") for i in range(30)]
        result, read = self.search("item", rows)
        self.assertEqual((len(result.results), result.total, result.more), (50, 60, True))
        self.assertEqual(text(result.results[0].item), "Alpha item 00")
        self.assertEqual(text(result.results[29].item), "Alpha item 29")
        self.assertEqual(text(result.results[30].item), "Zeta item 00")
        # Only the layout now is read: never a row kept only for an open one-off order (LOC-2).
        read.assert_called_once_with(ORG, VEHICLE, layout_only=True)

    def test_the_place_order_is_compartments_then_systems_in_display_order_then_not_placed(self):
        def revision(pk):
            return (SimpleNamespace(pk=pk), None)

        listed = {"COMPARTMENT": [revision("c9"), revision("c1")], "SYSTEM": [revision("s1")]}
        with mock.patch.object(
            item_search.positions, "positions", side_effect=lambda _o, _v, kind: listed[kind]
        ):
            order = item_search._place_order(ORG, VEHICLE)
        self.assertEqual(sorted(order, key=order.get), ["c9", "c1", "s1", "Not placed"])
        # A place the positions did not list sorts after the listed ones, before Not placed.
        rows = [
            row("i1", "Oxygen loose"),
            row("i2", "Oxygen new place", compartment="c7"),
            row("i3", "Oxygen system part", system="s1"),
        ]
        result, _read = self.search("oxygen", rows, order=order)
        self.assertEqual(
            [r.item_id for r in result.results],
            ["i3", "i2", "i1"],
            [r.path_text for r in result.results],
        )

    def test_a_row_kept_only_for_a_one_off_order_is_not_read(self):
        # vehicle_label_rows falls back to the full checklist path (which keeps a row for an
        # open one-off order whose item or kit has left the vehicle) unless layout_only is set.
        from cya.attention import checklist

        with (
            mock.patch.object(checklist, "Vehicle") as vehicle,
            mock.patch.object(checklist, "_placements", return_value=([], {})),
            mock.patch.object(checklist, "_adhoc_keys_missing", return_value=True),
            mock.patch.object(checklist, "_rows", return_value=[]) as full,
        ):
            vehicle.objects.filter.return_value.exists.return_value = True
            self.assertEqual(checklist.vehicle_label_rows(ORG, VEHICLE, layout_only=True), ())
            full.assert_not_called()
            checklist.vehicle_label_rows(ORG, VEHICLE)
            full.assert_called_once()

    def test_nothing_matches(self):
        result, _read = self.search("defib", [row("i1", "Oxygen mask")])
        self.assertEqual((result.too_short, result.results, result.total), (False, (), 0))


class FindItemPageTests(CrewUiCase):
    """The page and its JSON answer, over the fixture vehicle's real layout."""

    def url(self, vehicle=None):
        return f"/inspection/vehicles/{vehicle or self.vehicle.pk}/find-item/"

    def a_label(self):
        rows = vehicle_label_rows(str(self.org.pk), str(self.vehicle.pk))
        self.assertTrue(rows, "the fixture vehicle has a layout")
        return rows[0].item_label

    def test_the_vehicle_page_offers_the_search(self):
        page = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/")
        html = page.content.decode()
        self.assertIn('role="search"', html)
        self.assertIn(f'action="{self.url()}"', html)
        self.assertIn('<label for="vehicle-find-item">', html)

    def test_a_search_finds_an_item_on_the_page_and_in_json_and_records_nothing(self):
        label = self.a_label()
        word = label.split()[0]
        receipts = CommandReceipt.objects.count()
        page = self.client.get(self.url(), {"q": word})
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn(f"<mark>{word}</mark>", html)
        self.assertIn('role="status" aria-live="polite"', html)
        self.assertIn(f"found on {self.vehicle.display_name}", html)
        self.assertEqual(self.config(page)["find_url"], self.url())
        answer = self.client.get(self.url(), {"q": word.lower(), "format": "json"})
        self.assertEqual(answer.status_code, 200)
        self.assertIn("no-store", answer["Cache-Control"])
        body = answer.json()
        self.assertEqual(body["status"], "OK")
        self.assertTrue(body["results"])
        self.assertIn({"text": word, "marked": True}, body["results"][0]["item"])
        self.assertEqual(CommandReceipt.objects.count(), receipts)

    def test_no_match_and_too_short_say_so(self):
        page = self.client.get(self.url(), {"q": "zzqqxx"})
        self.assertIn(
            f"No item on {self.vehicle.display_name} matches your search.", page.content.decode()
        )
        short = self.client.get(self.url(), {"q": "a", "format": "json"}).json()
        self.assertEqual((short["results"], short["summary"][:20]), ([], "Type at least 2 char"))
        empty = self.client.get(self.url())
        self.assertEqual(empty.status_code, 200)
        self.assertIn(
            '<p id="find-item-status" role="status" aria-live="polite"></p>', empty.content.decode()
        )

    def test_an_unknown_vehicle_is_not_found_and_sign_in_is_required(self):
        self.assertEqual(self.client.get(self.url(uuid4()), {"q": "ox"}).status_code, 404)
        self.assertEqual(self.client.get(self.url("not-an-id")).status_code, 404)
        anonymous = Client()
        page = anonymous.get(self.url())
        self.assertEqual((page.status_code, page["Location"]), (302, sign_in_location(self.url())))
        self.assertEqual(anonymous.get(self.url(), {"format": "json"}).status_code, 401)

    def test_each_json_result_names_its_checklist_row(self):
        label = self.a_label()
        layout = vehicle_label_rows(str(self.org.pk), str(self.vehicle.pk))
        body = self.client.get(self.url(), {"q": label.split()[0], "format": "json"}).json()
        first = body["results"][0]
        target = first["target"]
        self.assertEqual(
            set(target),
            {"item_id", "kit_id", "item_requirement_id", "place_id", "place_ids", "place"},
        )
        self.assertIn(target["place_id"], target["place_ids"] or [None])
        # The target is a row of the item this result names, not merely some row of the layout.
        name = "".join(p["text"] for p in first["item"])
        place = "".join(p["text"] for p in first["place"])
        self.assertEqual(target["place"], place)
        self.assertIn(
            target["place_id"],
            {
                str(r.compartment_id or r.system_id or "") or None
                for r in layout
                if r.item_label == name
            },
        )
        rows = {
            (
                str(r.item_id),
                str(r.kit_id) if r.kit_id else None,
                None if r.kit_id or not r.item_requirement_id else str(r.item_requirement_id),
            )
            for r in layout
            if r.item_label == name
        }
        self.assertTrue(rows, "the result names an item of the layout")
        found = (target["item_id"], target["kit_id"], target["item_requirement_id"])
        self.assertIn(found, rows)

    def test_a_sessions_pinned_row_and_the_search_agree_on_the_place_after_a_rename(self):
        # LOC-6: a session's rows are pinned to when it opened, and the search reads the layout
        # now. For a place that has not moved, the pinned row's place is one of the result's
        # place_ids, also after the place is renamed (a new revision of the same slot).
        from django.urls import reverse

        from cya.checklists.models import Compartment
        from cya.kits.positions import revise_position

        session_id = self.open().json()["result"]["session_id"]
        rows = self.client.get(
            reverse("api-vehicle-checklist", args=[self.vehicle.pk]), {"session_id": session_id}
        ).json()["items"]
        word = self.a_label().split()[0]

        def placed_results():
            body = self.client.get(self.url(), {"q": word, "format": "json"}).json()
            return [r for r in body["results"] if r["target"]["place_id"]]

        def pinned_place(target):
            for row in rows:
                same_item = row["item_id"] == target["item_id"]
                if same_item and (row["kit_id"] or None) == target["kit_id"]:
                    return row["compartment_id"] or row["system_id"]
            self.fail("the session's checklist has a row for the result's item")

        results = [
            r
            for r in placed_results()
            if Compartment.objects.filter(pk=r["target"]["place_id"]).exists()
        ]
        self.assertTrue(results, "the fixture has an item in a compartment")
        target = results[0]["target"]
        self.assertIn(pinned_place(target), target["place_ids"])
        slot = Compartment.objects.get(pk=target["place_id"]).stable_slot_id
        revise_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            stable_slot_id=str(slot),
            label="Synthetic renamed compartment",
            **self.context(),
        )
        after = next(
            r["target"]
            for r in placed_results()
            if r["target"]["item_id"] == target["item_id"]
            and r["target"]["kit_id"] == target["kit_id"]
        )
        self.assertNotEqual(after["place_id"], target["place_id"], "the rename is a new revision")
        self.assertEqual(after["place"], "Synthetic renamed compartment")
        self.assertIn(pinned_place(target), after["place_ids"])

    def test_a_sessions_page_offers_the_search_to_move_to_a_row(self):
        # LOC-6: in a session, choosing a result moves to its row; the form names the same search.
        session_id = self.open().json()["result"]["session_id"]
        page = self.client.get(f"/inspection/sessions/{session_id}/")
        html = page.content.decode()
        self.assertIn('id="find-item-form"', html)
        self.assertIn('data-choose="checklist"', html)
        self.assertIn(f'action="{self.url()}"', html)
        self.assertIn('<p id="find-item-status" role="status" aria-live="polite"></p>', html)
        self.assertIn("cya:find-item-choose", html)
        self.assertEqual(self.config(page)["find_url"], self.url())

    def test_an_unreadable_layout_answers_unavailable_without_a_partial_list(self):
        with mock.patch.object(item_search, "vehicle_label_rows", side_effect=DatabaseError):
            page = self.client.get(self.url(), {"q": "ox"})
            answer = self.client.get(self.url(), {"q": "ox", "format": "json"})
        self.assertEqual(page.status_code, 503)
        self.assertEqual((answer.status_code, answer.json()), (503, {"status": "UNAVAILABLE"}))
