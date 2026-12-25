"""Inspection search (RPT-1, issue #485): filters, statuses, links, bounds and local days.

Over real HTTP sign-in. The fixture is the paper-entry one (PaperUiCase): the agency is in New
York time, vehicle A has its own published checklist, and sessions and paper entries are made
through the real commands at instants the test clock sets. The search runs on 2026-06-20 at
08:00 New York time unless a test says otherwise, so the default range is 2026-06-07 to
2026-06-20.
"""

from datetime import UTC, date, datetime, time, timedelta
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.db.models.signals import post_init
from django.test.utils import CaptureQueriesContext

from cya.accounts.models import Organization
from cya.checklists.models import Vehicle
from cya.inspections import search_views
from cya.inspections.commands import end_session, open_or_join_session
from cya.inspections.models import InspectionSession
from cya.paper.invalidation import invalidate_paper_entry_batch
from cya.paper.models import PaperEntryBatch
from cya.testing.agency_case import other_agency
from cya.tests.test_cross_organization_isolation import signed_in_client

from .test_paper_entry_ui import PaperUiCase

URL = "/inspection/search/"
JUNE_20 = datetime(2026, 6, 20, 12, tzinfo=UTC)  # 08:00 in New York
WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE")


def utc(*parts):
    return datetime(*parts, tzinfo=UTC)


class SearchCase(PaperUiCase):
    # The clock only moves forward: every write happens after the ones before it.
    def later(self, at):
        if at > self.clock.now:
            self.clock.set(at)

    def inspection(self, user, at, end="CLOSED", template=None, vehicle=None):
        """A session opened by user at `at`, ended a minute later unless end is None."""
        self.assertGreater(at, self.clock.now, "the test clock only moves forward")
        self.clock.set(at)
        session_id = open_or_join_session(
            vehicle_id=str((vehicle or self.vehicle).pk),
            template_id=str((template or self.checklist).pk),
            **self.context(user),
        ).body["session_id"]
        if end:
            self.clock.set(at + timedelta(minutes=1))
            end_session(session_id=session_id, state=end, **self.context(user))
        return session_id

    def sheet_on(self, actor, performers, on, at=time(6, 15), entered=JUNE_20):
        """A paper entry performed on the local date `on` (06:15), entered at `entered`."""
        self.later(entered)
        return self.enter(
            actor=actor, performers=performers, performed_on=on, performed_time=at
        ).body["batch_id"]

    def search(self, client, query="", at=JUNE_20):
        self.later(at)
        response = client.get(URL + (f"?{query}" if query else ""))
        self.assertEqual(response.status_code, 200)
        return response

    def listed(self, response):
        page = response.context["page"]
        return [row["id"] for row in page["rows"]] if page else None

    def statuses(self, response):
        return {row["id"]: row["status_label"] for row in response.context["page"]["rows"]}

    def vehicle_b(self):
        """Vehicle B with its own published checklist, published on 2026-06-10."""
        self.clock.set(utc(2026, 6, 10, 0))
        vehicle = self.vehicles[1]
        checklist = self.vehicle_checklist(vehicle=vehicle, label="Synthetic B checklist")
        self.publish_own(checklist=checklist, vehicle=vehicle)
        return vehicle, checklist


class SearchTests(SearchCase):
    def test_the_default_is_only_mine_over_the_last_14_local_days(self):
        client, user = self.sign_in("search-crew")
        old = self.inspection(user, utc(2026, 6, 3, 13))  # before 2026-06-07
        other = self.inspection(self.crew, utc(2026, 6, 18, 12))
        mine = self.inspection(user, utc(2026, 6, 19, 12))
        self.clock.set(JUNE_20)
        with CaptureQueriesContext(connection) as queries:
            response = client.get(URL)
        self.assertEqual(response.status_code, 200)
        writes = [q["sql"] for q in queries if q["sql"].lstrip().upper().startswith(WRITES)]
        self.assertEqual(writes, [], "the search writes nothing")
        self.assertEqual(self.listed(response), [mine])
        page = response.content.decode()
        self.assertIn('value="mine" checked', page)
        self.assertNotIn('value="everyone" checked', page)
        self.assertIn('name="from" value="2026-06-07"', page)
        self.assertIn('name="to" value="2026-06-20"', page)
        self.assertIn(f'href="/inspection/sessions/{mine}/"', page)
        self.assertIn("Synthetic own checklist", page)
        self.assertIn("Inspection", page)
        self.assertIn("2026-06-19 08:00", page, "the time is shown in station time")
        self.assertNotIn(old, page)
        self.assertNotIn(other, page)

    def test_everyones_lists_another_users_session_without_a_link(self):
        client, user = self.sign_in("search-crew")
        other = self.inspection(self.crew, utc(2026, 6, 18, 12))
        mine = self.inspection(user, utc(2026, 6, 19, 12))
        response = self.search(client, "who=everyone")
        self.assertEqual(self.listed(response), [mine, other])
        page = response.content.decode()
        self.assertIn('value="everyone" checked', page)
        self.assertIn(f'href="/inspection/sessions/{mine}/"', page)
        self.assertNotIn(f'href="/inspection/sessions/{other}/"', page)

    def test_vehicle_checklist_and_date_filters(self):
        client, user = self.sign_in("search-crew")
        vehicle, checklist = self.vehicle_b()
        on_a = self.inspection(user, utc(2026, 6, 12, 12))
        on_b = self.inspection(user, utc(2026, 6, 15, 12), template=checklist, vehicle=vehicle)
        self.assertEqual(self.listed(self.search(client)), [on_b, on_a])
        self.assertEqual(self.listed(self.search(client, f"vehicle={vehicle.pk}")), [on_b])
        self.assertEqual(self.listed(self.search(client, f"vehicle={self.vehicle.pk}")), [on_a])
        self.assertEqual(self.listed(self.search(client, f"checklist={checklist.pk}")), [on_b])
        self.assertEqual(self.listed(self.search(client, f"checklist={self.checklist.pk}")), [on_a])
        self.assertEqual(self.listed(self.search(client, "from=2026-06-14&to=2026-06-16")), [on_b])
        self.assertEqual(self.listed(self.search(client, "from=2026-06-01&to=2026-06-12")), [on_a])
        page = self.search(client, f"vehicle={vehicle.pk}").content.decode()
        self.assertIn(f'<option value="{vehicle.pk}" selected>', page)

    def test_an_inactive_vehicle_stays_searchable(self):
        client, user = self.sign_in("search-crew")
        vehicle, checklist = self.vehicle_b()
        on_b = self.inspection(user, utc(2026, 6, 15, 12), template=checklist, vehicle=vehicle)
        Vehicle.objects.filter(pk=vehicle.pk).update(active=False)
        response = self.search(client, f"vehicle={vehicle.pk}")
        self.assertEqual(self.listed(response), [on_b])
        self.assertIn(
            f'<option value="{vehicle.pk}" selected>{vehicle.display_name} (inactive)</option>',
            response.content.decode(),
        )

    def test_a_capped_list_still_reaches_every_vehicle_and_checklist(self):
        """Active vehicles filling the list bound must not hide an inactive one with history."""
        client, user = self.sign_in("search-crew")
        vehicle, checklist = self.vehicle_b()
        on_b = self.inspection(user, utc(2026, 6, 15, 12), template=checklist, vehicle=vehicle)
        Vehicle.objects.filter(pk=vehicle.pk).update(active=False)
        Vehicle.objects.create(organization=self.org, display_name="Synthetic active filler")
        option = f'<option value="{vehicle.pk}"'
        with (
            mock.patch.object(search_views, "MAX_VEHICLES", 1),
            mock.patch.object(search_views, "MAX_CHECKLISTS", 1),
        ):
            capped = self.search(client).content.decode()
            self.assertNotIn(option, capped, "active vehicles fill the one-row list")
            self.assertIn('name="vehicle_find"', capped)
            self.assertIn("The vehicle list shows vehicles 1 to 1", capped)
            self.assertIn('name="checklist_find"', capped)
            found = self.search(client, f"vehicle_find={vehicle.display_name}")
            self.assertIn(
                f"{option}>{vehicle.display_name} (inactive)</option>", found.content.decode()
            )
            self.assertEqual(self.listed(found), self.listed(self.search(client)))
            chosen = self.search(client, f"vehicle={vehicle.pk}")
            self.assertIn(f"{option} selected>", chosen.content.decode())
            self.assertEqual(self.listed(chosen), [on_b])
            by_label = self.search(client, "checklist_find=Synthetic B").content.decode()
            self.assertIn(f'<option value="{checklist.pk}"', by_label)
            picked = self.search(client, f"checklist={checklist.pk}").content.decode()
            self.assertIn(f'<option value="{checklist.pk}" selected>', picked)
        page = self.search(client).content.decode()
        self.assertNotIn('name="vehicle_find"', page, "no Find box when every vehicle is listed")

    def test_same_named_vehicles_are_all_reachable_through_the_list_pages(self):
        """More same-named vehicles than the list bound: the pages reach every one by link."""
        client, user = self.sign_in("search-crew")
        vehicle, checklist = self.vehicle_b()
        on_b = self.inspection(user, utc(2026, 6, 15, 12), template=checklist, vehicle=vehicle)
        Vehicle.objects.filter(pk=vehicle.pk).update(active=False, display_name="Synthetic twin")
        for _ in range(3):
            Vehicle.objects.create(organization=self.org, display_name="Synthetic twin")
        option = f'<option value="{vehicle.pk}"'
        with mock.patch.object(search_views, "MAX_VEHICLES", 2):
            response = self.search(client, "vehicle_find=Synthetic twin&status=completed")
            self.assertNotIn(option, response.content.decode(), "Find alone cannot reach it")
            seen, pages = [], 0
            while option not in response.content.decode():
                next_url = response.context["vehicle_list"]["next_url"]
                self.assertIsNotNone(next_url, "a later page of the list holds the vehicle")
                self.assertIn("status=completed", next_url, "the filters stay in the list links")
                self.assertNotIn("vehicle=", next_url.replace("vehicle_", ""))
                response = self.search(client, next_url.split("?", 1)[1])
                seen += response.context["vehicle_choices"]
                pages += 1
                self.assertLessEqual(len(response.context["vehicle_choices"]), 2)
            self.assertEqual(pages, 1)
            self.assertIn("Synthetic twin (inactive)", dict(seen).values())
            self.assertIsNotNone(response.context["vehicle_list"]["previous_url"])
            self.assertIsNone(response.context["vehicle_list"]["next_url"])
            picked = self.search(client, f"vehicle={vehicle.pk}")
            self.assertEqual(self.listed(picked), [on_b])
            self.assertEqual(self.search(client, "vehicle_list=x").status_code, 200)

    def test_each_status_is_folded_from_the_events_and_filters(self):
        client, user = self.sign_in("search-crew")
        start = utc(2026, 6, 19, 8)
        past = self.inspection(user, start, end="INCOMPLETE")  # deadline start + 6 h
        closed = self.inspection(user, start + timedelta(hours=1))
        incomplete = self.inspection(user, start + timedelta(hours=8), end="INCOMPLETE")
        in_progress = self.inspection(user, start + timedelta(hours=9), end=None)
        batch = self.sheet_on(
            user, [user], date(2026, 6, 19), entered=start + timedelta(hours=9, minutes=2)
        )
        at = start + timedelta(hours=9, minutes=5)
        response = self.search(client, at=at)
        self.assertEqual(
            self.statuses(response),
            {
                past: "Incomplete, cannot be resumed",
                closed: "Closed",
                incomplete: "Incomplete",
                in_progress: "In progress",
                batch: "Entered from paper",
            },
        )
        for status, expected in (
            ("in_progress", [in_progress]),
            ("completed", [closed]),
            ("incomplete", [incomplete]),
            ("past_deadline", [past]),
            ("paper", [batch]),
        ):
            with self.subTest(status=status):
                self.assertEqual(self.listed(self.search(client, f"status={status}", at)), expected)
        self.assertIn(
            '<option value="completed" selected>Completed (closed)</option>',
            self.search(client, "status=completed", at).content.decode(),
        )

    def test_an_open_session_past_its_end_reads_as_incomplete_past_the_deadline(self):
        client, user = self.sign_in("search-crew")
        session = self.inspection(user, utc(2026, 6, 19, 8), end=None)
        response = self.search(client, "status=past_deadline", utc(2026, 6, 19, 15))
        self.assertEqual(self.listed(response), [session])

    def test_a_broken_event_history_reads_unavailable(self):
        client, user = self.sign_in("search-crew")
        session = self.inspection(user, utc(2026, 6, 19, 8))
        with mock.patch.object(search_views, "fold_session", side_effect=ValueError("broken")):
            response = self.search(client)
            self.assertEqual(self.statuses(response), {session: "Unavailable"})
            self.assertEqual(self.listed(self.search(client, "status=completed")), [])

    def test_paper_entries_naming_the_user_are_theirs_and_only_the_entry_actor_gets_a_link(self):
        client, user = self.sign_in("search-sup", role="SUPERVISOR")
        named = self.sheet_on(self.supervisor, [user], date(2026, 6, 18))
        entered = self.sheet_on(user, [self.crew], date(2026, 6, 19))
        response = self.search(client)
        self.assertEqual(self.listed(response), [named])
        self.assertNotIn(f'href="/inspection/paper-entry/{named}/"', response.content.decode())
        self.assertIn("Paper entry", response.content.decode())
        invalidate_paper_entry_batch(
            batch_id=entered,
            explanation="Synthetic wrong time.",
            **self.context(self.supervisor),
        )
        everyone = self.search(client, "who=everyone")
        self.assertEqual(self.listed(everyone), [entered, named])
        self.assertEqual(
            self.statuses(everyone),
            {entered: "Entered from paper, invalidated", named: "Entered from paper"},
        )
        page = everyone.content.decode()
        self.assertIn(f'href="/inspection/paper-entry/{entered}/"', page)
        self.assertNotIn(f'href="/inspection/paper-entry/{named}/"', page)
        self.assertEqual(
            self.listed(self.search(client, "who=everyone&status=paper")), [entered, named]
        )

    def test_an_invalid_filter_lists_nothing_and_says_why(self):
        client, user = self.sign_in("search-crew")
        mine = self.inspection(user, utc(2026, 6, 19, 12))
        foreign_org = Organization.objects.create(name="Synthetic other", station_zone="UTC")
        foreign = Vehicle.objects.create(organization=foreign_org, display_name="Synthetic far")
        cases = {
            "from=2026-13-01": "must be a date written as YYYY-MM-DD",
            "to=06/20/2026": "must be a date written as YYYY-MM-DD",
            "from=2026-06-15&to=2026-06-10": "must not be after the Through date",
            "from=2025-01-01&to=2026-06-20": "at most 366 days",
            f"vehicle={uuid4()}": "Choose a vehicle from the list.",
            f"vehicle={foreign.pk}": "Choose a vehicle from the list.",
            "vehicle=not-an-id": "Choose a vehicle from the list.",
            f"checklist={uuid4()}": "Choose a checklist from the list.",
            "status=finished": "Choose a status from the list.",
            "who=others": "Choose Only mine or Everyone",
            "status=paper&status=paper": "supplied more than once",
            "who=" + "x" * 101: "limited to 100 characters",
        }
        for query, message in cases.items():
            with self.subTest(query=query):
                response = self.search(client, query)
                self.assertIsNone(self.listed(response))
                page = response.content.decode()
                self.assertIn(message, page.replace("&#x27;", "'"))
                self.assertIn('role="alert"', page)
                self.assertNotIn(mine, page)
        kept = self.search(client, "from=2026-06-15&to=2026-06-10").content.decode()
        self.assertIn('name="from" value="2026-06-15"', kept, "the form keeps what was asked")

    def test_another_agencys_inspections_are_never_shown(self):
        _client, user = self.sign_in("search-crew")
        session = self.inspection(user, utc(2026, 6, 19, 12))
        batch = self.sheet_on(user, [user], date(2026, 6, 19))
        _org, foreign_user = other_agency()
        foreign = signed_in_client(foreign_user)
        response = self.search(foreign, "who=everyone&from=2026-01-01&to=2026-12-31")
        self.assertEqual(self.listed(response), [])
        page = response.content.decode()
        self.assertIn("No inspections match these filters.", page)
        for marker in (session, batch, self.vehicle.display_name, "Synthetic own checklist"):
            self.assertNotIn(marker, page)

    def test_crew_supervisors_and_administrators_may_open_it_and_signed_out_is_sent_to_sign_in(
        self,
    ):
        for subject, role in (
            ("search-crew", None),
            ("search-sup", "SUPERVISOR"),
            ("search-admin", "ADMINISTRATOR"),
        ):
            with self.subTest(role=role):
                client, _user = self.sign_in(subject, role=role)
                self.assertIn("Inspection search", self.search(client).content.decode())
        signed_out = self.client.get(URL)
        self.assertEqual(signed_out.status_code, 302)
        self.assertIn("/auth/login/", signed_out["Location"])

    def test_the_vehicle_list_links_to_the_search(self):
        client, _user = self.sign_in("search-crew")
        self.assertIn(
            f'href="{URL}">Search inspections</a>', client.get("/inspection/").content.decode()
        )


class SearchBoundTests(SearchCase):
    def test_pages_and_the_scan_bound(self):
        client, user = self.sign_in("search-crew")
        batches = [self.sheet_on(user, [user], date(2026, 6, day)) for day in (17, 18, 19)]
        newest_first = list(reversed(batches))
        with mock.patch.object(search_views, "PAGE_SIZE", 2):
            first = self.search(client)
            self.assertEqual(self.listed(first), newest_first[:2])
            next_url = first.context["page"]["next_url"]
            self.assertIn("page=2", next_url)
            self.assertIn("from=2026-06-07", next_url, "the filters stay in the page links")
            second = self.search(client, next_url.split("?", 1)[1])
            self.assertEqual(self.listed(second), newest_first[2:])
            self.assertIsNotNone(second.context["page"]["previous_url"])
            self.assertIn("invalid", self.search(client, "page=0").context["page"]["page_error"])
        self.assertNotIn("Only the newest", self.search(client).content.decode())
        with mock.patch.object(search_views, "MAX_SCAN", 2):
            bounded = self.search(client)
            self.assertEqual(self.listed(bounded), newest_first[:2])
            self.assertIn(
                "Only the newest 2 matching inspections are searched. Narrow the dates or filters.",
                bounded.content.decode(),
            )

    def test_one_bound_covers_both_kinds_together(self):
        """Sessions and paper entries share MAX_SCAN: no search loads more objects than that."""
        client, user = self.sign_in("search-crew")
        made = []
        for number in (11, 12, 13):
            made.append(self.inspection(user, utc(2026, 6, number, 12)))
            made.append(
                self.sheet_on(user, [user], date(2026, 6, number), entered=utc(2026, 6, number, 13))
            )
        newest_first = self.listed(self.search(client))
        self.assertEqual(sorted(newest_first), sorted(made))
        loaded = []

        def count(sender, instance, **kwargs):
            if sender in (InspectionSession, PaperEntryBatch):
                loaded.append(instance)

        post_init.connect(count)
        try:
            with mock.patch.object(search_views, "MAX_SCAN", 3):
                bounded = self.search(client)
        finally:
            post_init.disconnect(count)
        self.assertEqual(self.listed(bounded), newest_first[:3])
        self.assertLessEqual(len(loaded), 3, "at most MAX_SCAN inspections are loaded")
        self.assertIn("Only the newest 3 matching inspections", bounded.content.decode())

    def test_the_query_count_does_not_grow_with_the_rows(self):
        client, user = self.sign_in("search-crew")

        def count(expected):
            with CaptureQueriesContext(connection) as queries:
                response = client.get(URL + "?who=everyone")
            self.assertEqual(len(response.context["page"]["rows"]), expected)
            return len(queries)

        def day(number, actor):
            self.inspection(actor, utc(2026, 6, number, 12))
            self.sheet_on(user, [user], date(2026, 6, number), entered=utc(2026, 6, number, 13))

        day(10, user)
        one_each = count(2)
        for number in (11, 12, 13):
            day(number, self.crew)
        self.assertEqual(count(8), one_each)

    def test_local_days_on_a_daylight_saving_change(self):
        """New York springs forward on 2027-03-14: that local day is 23 hours long."""
        client, user = self.sign_in("search-crew")
        before = self.inspection(user, utc(2027, 3, 14, 4, 30))  # 03-13 23:30 EST
        first = self.inspection(user, utc(2027, 3, 14, 5, 30))  # 03-14 00:30 EST
        last = self.inspection(user, utc(2027, 3, 15, 3, 30))  # 03-14 23:30 EDT
        after = self.inspection(user, utc(2027, 3, 15, 4, 30))  # 03-15 00:30 EDT
        at = utc(2027, 3, 20, 12)
        day = "from=2027-03-14&to=2027-03-14"
        self.assertEqual(self.listed(self.search(client, day, at)), [last, first])
        self.assertEqual(
            self.listed(self.search(client, "from=2027-03-13&to=2027-03-13", at)), [before]
        )
        self.assertEqual(
            self.listed(self.search(client, "from=2027-03-15&to=2027-03-15", at)), [after]
        )
