"""Fleet readiness (issue 17): RPT-7 states kept apart, deficiency facts, bounds and as-of."""

import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from unittest import mock, skipUnless

from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.attention import readiness, shared_picture
from cya.attention.tests.support import AttentionCase
from cya.checklists.models import Vehicle
from cya.checks.commands import correct_check, invalidate_chain
from cya.deficiencies import acknowledgement, service
from cya.deficiencies.closure import close_administrator
from cya.deficiencies.commands import assign_deficiency, regrade_severity, set_deadline
from cya.deficiencies.dependency import enter_dependency
from cya.deficiencies.models import DeficiencyEvent, DeficiencySeverity
from cya.deficiencies.suspension import suspend_checks
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.obligations.current import FACTS_CACHE
from cya.obligations.state import ObligationState, State
from cya.operations.commands import set_vehicle_status


class ReadinessCase(AttentionCase):
    def picture(self, **kw):
        return readiness.fleet_readiness(str(self.org.pk), now=self.clock.now, **kw)

    def mine(self, picture=None):
        picture = picture or self.picture()
        return next(v for v in picture.vehicles if v.vehicle_id == str(self.vehicle.pk))

    def latest(self, pk):
        return str(DeficiencyEvent.objects.filter(deficiency_id=pk).latest("sequence").pk)

    def into_window(self):
        self.clock.set(self.clock.now + timedelta(hours=5))  # inside the 06:00 window


class StateTests(ReadinessCase):
    def test_a_fresh_fleet_shows_only_open_states(self):
        vehicle = self.mine()
        self.assertEqual(vehicle.status, "IN_SERVICE")
        self.assertGreater(vehicle.counts["UPCOMING"] + vehicle.counts["CURRENT"], 0)
        open_states = {"OVERDUE", "DUE", "CURRENT", "UPCOMING"}
        recorded = {k for k, _label in readiness.CATEGORIES if k not in open_states}
        self.assertTrue(all(vehicle.counts[k] == 0 for k in recorded))
        self.assertEqual(vehicle.deficiencies, [])
        self.assertEqual(vehicle.suspensions, [])

    def test_recorded_outcomes_are_counted_apart_never_as_one_flag(self):
        self.into_window()
        self.record(self.suction)  # Passed
        self.failed(self.masks, quantity=1)  # Failed, with a deficiency
        self.failed(
            self.kit_item,
            kit_id=self.reference,
            outcome="UNABLE_TO_INSPECT",
            explanation="Synthetic reason.",
        )
        vehicle = self.mine()
        self.assertEqual(vehicle.counts["PASSED"], 1)
        self.assertEqual(vehicle.counts["FAILED"], 1)
        self.assertEqual(vehicle.counts["UNABLE"], 1)  # still owed, with its Unable check
        self.assertEqual(vehicle.progress["checked"], 2)
        self.assertEqual(len(vehicle.deficiencies), 2)  # the Failed and the Unable reports
        self.assertNotIn("compliant", json.dumps(vehicle.counts).lower())

    def test_invalidated_and_superseded_checks_are_counted(self):
        self.into_window()
        bad = self.record(self.masks, quantity=6).body["check_id"]
        invalidate_chain(check_id=bad, explanation="Synthetic reason.", **self.context(self.admin))
        wrong = self.failed(self.suction).body["check_id"]
        correct_check(
            check_id=wrong,
            expected_tip_check_id=wrong,
            outcome="PASSED",
            **self.context(self.crew),
        )  # the author's correction replaces the Failed entry, which is superseded
        vehicle = self.mine()
        self.assertEqual(vehicle.counts["INVALIDATED"], 1)
        self.assertEqual(vehicle.counts["SUPERSEDED"], 1)
        self.assertEqual(vehicle.counts["PASSED"], 1)  # the corrected suction check
        self.assertEqual(vehicle.counts["FAILED"], 0)

    def test_suspended_and_exempt_are_their_own_states(self):
        self.into_window()
        pk = self.failed(self.suction).body["deficiency_ids"][0]
        suspend_checks(
            deficiency_id=pk,
            expected_event_id=self.latest(pk),
            items=[{"item_id": str(self.suction.pk)}],
            **self.context(self.supervisor),
        )
        vehicle = self.mine()
        self.assertEqual(len(vehicle.suspensions), 1)
        self.assertEqual(vehicle.suspensions[0]["label"], self.suction.label)
        # Today's suction obligation keeps its Failed check (recorded before the suspension);
        # tomorrow's, inside the window, is Suspended.
        self.assertEqual((vehicle.counts["FAILED"], vehicle.counts["SUSPENDED"]), (1, 1))
        set_vehicle_status(
            vehicle_id=str(self.vehicle.pk),
            status="OUT_OF_SERVICE",
            explanation="Synthetic reason.",
            **self.context(self.supervisor),
        )
        self.clock.set(self.clock.now + timedelta(days=1))
        vehicle = self.mine()
        self.assertEqual(vehicle.status, "OUT_OF_SERVICE")
        self.assertGreater(vehicle.counts["EXEMPT"], 0)

    def test_every_rpt7_category_has_its_own_count(self):
        # States that need rules or late checks are fed in directly; the counting is the same code.
        base = self.mine()  # a real history to hang the synthetic states on
        self.assertTrue(base)
        obligation = mock.Mock(id="o", due_at=self.clock.now)
        states = [
            ObligationState(obligation, State.SATISFIED, "c1", "NOT_APPLICABLE"),
            ObligationState(obligation, State.SATISFIED, "d1", "SUPERVISOR_COMPLETED"),
            ObligationState(obligation, State.SATISFIED, "c2", "PASSED", None, 3600),
            ObligationState(obligation, State.WAIVED, "w1"),
            ObligationState(obligation, State.WAIVED, "w2"),
            ObligationState(obligation, State.EXEMPT, "s1"),
            ObligationState(obligation, State.SUSPENDED, "x1"),
            ObligationState(obligation, State.OVERDUE),
        ]
        history = mock.Mock(
            determinations=[
                mock.Mock(id="w1", rule=mock.Mock(id="carry"), obligation_id="o"),
                mock.Mock(id="w2", rule=mock.Mock(id="seal"), obligation_id="o"),
            ],
            check_records=(),
            check_decisions=(),
            check_links=(),
        )
        for d in history.determinations:
            d.determination_type = "WAIVED"
            d.recorded_at = self.clock.now
        with (
            mock.patch.object(readiness, "rebuild_vehicle_projection", return_value=states),
            mock.patch.object(readiness, "replay_checks", return_value=((), ())),
            mock.patch.object(readiness, "_carry_over_rules", return_value={"carry"}),
        ):
            counts, progress = readiness._obligations(
                str(self.org.pk), str(self.vehicle.pk), self.clock.now, history
            )
        expected = {
            "NOT_APPLICABLE": 1,
            "UNABLE_COMPLETED": 1,
            "PASSED": 1,
            "COMPLETED_LATE": 1,
            "CARRIED_OVER": 1,
            "WAIVED": 1,
            "EXEMPT": 1,
            "SUSPENDED": 1,
            "OVERDUE": 1,
        }
        self.assertEqual({k: v for k, v in counts.items() if v}, expected)
        self.assertEqual(progress, {"checked": 3, "owed": 4})


class DeficiencyFactTests(ReadinessCase):
    def test_overdue_dependency_acknowledgement_and_age_are_shown(self):
        pk = self.failed(self.suction).body["deficiency_ids"][0]
        assign_deficiency(
            deficiency_id=pk,
            assignee_id=str(self.crew.pk),
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        set_deadline(
            deficiency_id=pk,
            deadline=self.clock.now + timedelta(hours=1),
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        follow_up = self.clock.now + timedelta(days=3)
        enter_dependency(
            deficiency_id=pk,
            explanation="Synthetic vendor.",
            follow_up_at=follow_up,
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        acknowledgement.set_acknowledgement_maximum(maximum_days=3, **self.context(self.admin))
        acknowledgement.acknowledge_escalation(
            deficiency_id=pk,
            explanation="Synthetic review.",
            action_plan="Synthetic plan.",
            period_days=1,
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        self.clock.set(self.clock.now + timedelta(hours=2))
        row = self.mine().deficiencies[0]
        self.assertEqual(row["status"], "AWAITING_EXTERNAL_DEPENDENCY")
        self.assertTrue(row["overdue"])
        self.assertTrue(row["awaiting_dependency"])
        self.assertEqual(row["follow_up_at"], follow_up)
        self.assertIsNotNone(row["acknowledged_until"])
        self.assertEqual(row["severity"]["code"], "HIGH")
        self.assertEqual(self.mine().by_status, {"AWAITING_EXTERNAL_DEPENDENCY": 1})
        # Once the acknowledgement expires it is no longer shown as active.
        self.clock.set(self.clock.now + timedelta(days=2))
        self.assertIsNone(self.mine().deficiencies[0]["acknowledged_until"])


class FanOutTests(ReadinessCase):
    """PR 34 review: the deficiency list is bounded in the database and facts are read in bulk."""

    def queries(self, cold=True):
        # Issue #99: a cold read also fetches the page's facts; clear the per-process cache so
        # the counts compared here do not depend on what an earlier read left in it.
        if cold:
            FACTS_CACHE.clear()
        with CaptureQueriesContext(connection) as captured:
            self.picture()
        return captured.captured_queries

    def test_the_deficiency_list_query_carries_the_limit(self):
        for item in (self.suction, self.masks, self.siren):
            self.failed(item, **({"quantity": 1} if item == self.masks else {}))
        with mock.patch.object(readiness, "DEFICIENCY_LIMIT", 1):
            sql = [
                q["sql"]
                for q in self.queries()
                if "`deficiency`" in q["sql"] and "status_then" in q["sql"]
            ]
            vehicle = self.mine()
        self.assertTrue(sql)
        self.assertTrue(all("LIMIT 2" in q for q in sql), sql)
        self.assertEqual((len(vehicle.deficiencies), vehicle.deficiencies_truncated), (1, True))

    def test_queries_do_not_grow_with_the_number_of_deficiencies(self):
        self.failed(self.suction)
        one = len(self.queries())
        self.failed(self.masks, quantity=1)
        self.failed(self.siren)
        self.assertEqual(len(self.mine().deficiencies), 3)
        self.assertEqual(len(self.queries()), one)

    def test_obligation_evidence_is_read_once_for_the_page(self):
        # Issue 33: one batch read for every listed vehicle, not about 13 queries per vehicle.
        self.into_window()
        self.record(self.suction)
        self.failed(self.masks, vehicle=self.vehicles[1], quantity=1)
        self.assertGreater(len(self.vehicles), 1)
        # Cold: one digest read and one batched fetch for the whole page (issue #99). Warm: the
        # digest read alone. Neither grows with the number of vehicles.
        for cold, reads in ((True, 2), (False, 1)):
            sql = [q["sql"] for q in self.queries(cold=cold)]
            self.assertEqual(sum("FROM `obligation_projection`" in q for q in sql), reads)
            self.assertFalse(any("FROM `check_obligation_link`" in q for q in sql))
            self.assertFalse(any("FROM `check_record`" in q for q in sql))
        with mock.patch.object(
            readiness, "load_projection_histories", wraps=readiness.load_projection_histories
        ) as batch:
            picture = self.picture()
        batch.assert_not_called()
        # An explicit historical read retains the batch replay path.
        with mock.patch.object(
            readiness, "load_projection_histories", wraps=readiness.load_projection_histories
        ) as batch:
            self.picture(as_of=self.clock.now)
        batch.assert_called_once()
        self.assertEqual(
            sorted(batch.call_args.args[0]), sorted(v.vehicle_id for v in picture.vehicles)
        )

    def test_bulk_facts_match_the_per_deficiency_readers(self):
        pk = self.failed(self.suction).body["deficiency_ids"][0]
        set_deadline(
            deficiency_id=pk,
            deadline=self.clock.now + timedelta(hours=1),
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        enter_dependency(
            deficiency_id=pk,
            explanation="Synthetic vendor.",
            follow_up_at=self.clock.now + timedelta(days=2),
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        acknowledgement.set_acknowledgement_maximum(maximum_days=3, **self.context(self.admin))
        acknowledgement.acknowledge_escalation(
            deficiency_id=pk,
            explanation="Synthetic review.",
            action_plan="Synthetic plan.",
            period_days=1,
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        regrade_severity(
            deficiency_id=pk,
            severity="LOW",
            explanation="Synthetic re-grade.",
            expected_event_id=self.latest(pk),
            **self.context(self.supervisor),
        )
        self.clock.set(self.clock.now + timedelta(hours=2))
        org, at = str(self.org.pk), self.clock.now
        row = self.mine().deficiencies[0]
        deadline = service.extension_state(org, pk, as_of=at)
        acknowledged = acknowledgement.acknowledgement_state(org, pk, as_of=at)["acknowledgement"]
        self.assertEqual(
            (
                row["governing_deadline"],
                row["overdue"],
                row["age_days"],
                row["long_running"],
                row["extension_count"],
                row["follow_up_at"],
                row["acknowledged_until"],
                row["severity"]["code"],
            ),
            (
                deadline["governing_deadline"],
                deadline["overdue"],
                deadline["age_seconds"] // 86400,
                deadline["long_running"],
                deadline["extension_count"],
                service.dependency_state(org, pk, as_of=at)["dependency"]["follow_up_at"],
                acknowledged["acknowledgement_until"],
                service.severity_history(org, pk)["severity"]["code"],
            ),
        )
        self.assertEqual(row["severity"]["code"], "LOW")


class SuspensionBoundTests(ReadinessCase):
    """PR 34 follow-up review: suspensions in force are selected in the database, bounded."""

    def suspend(self, item, **fields):
        pk = self.failed(item, **fields).body["deficiency_ids"][0]
        suspend_checks(
            deficiency_id=pk,
            expected_event_id=self.latest(pk),
            items=[{"item_id": str(item.pk)}],
            **self.context(self.supervisor),
        )
        return pk

    def test_only_suspensions_in_force_are_read_and_the_list_is_bounded(self):
        ended = self.suspend(self.siren)
        before_close = self.clock.now
        close_administrator(
            deficiency_id=ended,
            expected_event_id=self.latest(ended),
            explanation="Synthetic closure.",
            **self.context(self.admin),
        )
        self.suspend(self.suction)
        self.suspend(self.masks, quantity=1)
        labels = [row["label"] for row in self.mine().suspensions]
        self.assertEqual(sorted(labels), sorted([self.suction.label, self.masks.label]))
        with (
            mock.patch.object(readiness, "SUSPENSION_LIMIT", 1),
            CaptureQueriesContext(connection) as captured,
        ):
            vehicle = self.mine()
        self.assertEqual((len(vehicle.suspensions), vehicle.suspensions_truncated), (1, True))
        # The dashboard's own reads (the obligation loader's suspension evidence is separate and
        # already bounded, refusing past 10,000 rows).
        sql = [
            q["sql"]
            for q in captured.captured_queries
            if "FROM `check_suspension` WHERE (`check_suspension`.`action` = 'START'" in q["sql"]
        ]
        self.assertEqual(len(sql), len(self.vehicles))  # one bounded read per vehicle
        self.assertTrue(all("NOT (EXISTS" in q and q.endswith("LIMIT 2") for q in sql), sql)
        # As of before the closure, the ended suspension was still in force.
        past = self.mine(self.picture(as_of=before_close)).suspensions
        self.assertEqual([row["label"] for row in past], [self.siren.label])


class BoundsAndHistoryTests(ReadinessCase):
    def test_vehicle_and_deficiency_limits_say_they_cut_the_list(self):
        self.failed(self.suction)
        self.failed(self.masks, quantity=1)
        with mock.patch.object(readiness, "DEFICIENCY_LIMIT", 1):
            vehicle = self.mine()
        self.assertEqual(len(vehicle.deficiencies), 1)
        self.assertTrue(vehicle.deficiencies_truncated)
        with mock.patch.object(readiness, "VEHICLE_LIMIT", 1):
            picture = self.picture()
        self.assertEqual(len(picture.vehicles), 1)
        self.assertEqual(picture.truncated, len(self.vehicles) > 1)

    def test_an_as_of_picture_is_unchanged_by_later_events(self):
        self.into_window()
        self.record(self.suction)
        then = self.clock.now
        before = self.mine(self.picture(as_of=then))
        self.failed(self.masks, quantity=1)
        set_vehicle_status(
            vehicle_id=str(self.vehicle.pk),
            status="LIMITED_SERVICE",
            explanation="Synthetic reason.",
            restrictions="Synthetic restriction.",
            **self.context(self.supervisor),
        )
        later = self.mine(self.picture(as_of=then))
        self.assertEqual(
            (later.status, later.counts, later.deficiencies), (before.status, before.counts, [])
        )
        self.assertEqual(self.mine().status, "LIMITED_SERVICE")

    def test_a_future_or_naive_as_of_is_refused(self):
        with self.assertRaises(ValueError):
            self.picture(as_of=self.clock.now + timedelta(days=1))
        with self.assertRaises(ValueError):
            self.picture(as_of=self.clock.now.replace(tzinfo=None))


class RowBoundTests(ReadinessCase):
    """Issue #347: past the row bound the picture is read in smaller reads and is the same."""

    def setUp(self):
        super().setUp()
        self.into_window()
        self.record(self.suction)
        bad = self.record(self.masks, quantity=6).body["check_id"]
        invalidate_chain(check_id=bad, explanation="Synthetic reason.", **self.context(self.admin))
        self.failed(self.kit_item, kit_id=self.reference)
        # The next day's window: yesterday's unrecorded rows are Overdue (RPT-5a reads them).
        self.clock.set(self.clock.now + timedelta(days=1, hours=2))

    def bound(self, rows):
        from contextlib import ExitStack

        from cya.attention import readiness_counts
        from cya.obligations import current, projections

        stack = ExitStack()
        for module in (projections, current, readiness_counts):
            stack.enter_context(mock.patch.object(module, "MAX_ROWS", rows))
        return stack

    def smallest(self, **kw):
        """(the smallest bound the picture fits, that picture), below the page read's need."""
        from cya.obligations.projections import ProjectionBoundExceeded

        for rows in range(1, 400):
            with self.bound(rows):
                try:
                    picture = self.picture(**kw)
                except ProjectionBoundExceeded:
                    continue
                ids = [v.vehicle_id for v in picture.vehicles]
                with self.assertRaises(ProjectionBoundExceeded, msg="the page must pass it"):
                    readiness._read(str(self.org.pk), ids, self.clock.now, "as_of" not in kw)
            return rows, picture
        self.fail("no bound below 400 rows fits the picture")

    def test_a_page_past_the_bound_gives_the_same_picture(self):
        expected = self.picture()
        self.assertGreater(expected.totals["OVERDUE"] + expected.totals["MISSED"], 0)
        self.assertGreater(expected.totals["INVALIDATED"], 0)
        _rows, picture = self.smallest()
        self.assertEqual(picture, expected)

    def test_an_as_of_page_past_the_bound_gives_the_same_picture(self):
        now = self.clock.now
        expected = self.picture(as_of=now)
        _rows, picture = self.smallest(as_of=now)
        self.assertEqual(picture, expected)

    def test_without_the_current_projection_the_page_reads_histories_in_parts(self):
        expected = self.picture(as_of=self.clock.now)
        rows, _picture = self.smallest(as_of=self.clock.now)
        with self.bound(rows), mock.patch.object(readiness, "current_states", return_value=None):
            picture = self.picture()
        self.assertEqual(picture.vehicles, expected.vehicles)

    def test_one_key_past_the_bound_is_still_refused(self):
        from cya.obligations.projections import ProjectionBoundExceeded

        rows, _picture = self.smallest()
        with self.bound(rows - 1), self.assertRaises(ProjectionBoundExceeded):
            self.picture()

    def test_rpt5a_candidates_past_the_bound_are_read_per_vehicle_then_per_item(self):
        from cya.attention import readiness_counts
        from cya.obligations.projections import ProjectionBoundExceeded

        expected = self.picture()
        self.assertGreater(expected.totals["OVERDUE"] + expected.totals["MISSED"], 0)
        real = readiness_counts._ids_after
        calls = []

        def capped(
            organization_id, at, vehicles, after, item_ids=None, kit_keys=None, due_range=None
        ):
            calls.append((len(vehicles), item_ids))
            if item_ids is None or len(item_ids) > 1:
                raise ProjectionBoundExceeded("synthetic")
            return real(
                organization_id,
                at,
                vehicles,
                after,
                item_ids=item_ids,
                kit_keys=kit_keys,
                due_range=due_range,
            )

        with mock.patch.object(readiness_counts, "_ids_after", side_effect=capped):
            self.assertEqual(self.picture(), expected)
        self.assertTrue(any(n == 1 and items is None for n, items in calls))
        self.assertTrue(any(items is not None and len(items) == 1 for _n, items in calls))

    def test_rpt5a_candidates_of_an_item_past_the_bound_are_read_per_kit_unit(self):  # Part D
        from cya.attention import readiness_counts
        from cya.obligations.projections import ProjectionBoundExceeded

        expected = self.picture()
        real = readiness_counts._ids_after
        kit_item, units = str(self.kit_item.pk), []

        def capped(
            organization_id, at, vehicles, after, item_ids=None, kit_keys=None, due_range=None
        ):
            # The page, a whole vehicle, several items, or the kit item with all its units
            # pass the "bound"; one item outside it, or one kit unit, fits.
            whole_kit_item = item_ids == frozenset({kit_item}) and kit_keys is None
            several_units = kit_keys is not None and len(kit_keys) > 1
            if item_ids is None or len(item_ids) > 1 or whole_kit_item or several_units:
                raise ProjectionBoundExceeded("synthetic")
            if kit_keys is not None:
                units.append(next(iter(kit_keys)))
            return real(
                organization_id,
                at,
                vehicles,
                after,
                item_ids=item_ids,
                kit_keys=kit_keys,
                due_range=due_range,
            )

        with mock.patch.object(readiness_counts, "_ids_after", side_effect=capped):
            self.assertEqual(self.picture(), expected)
        self.assertGreater(len(set(units)), 1, "the kit item was read per kit unit")

    def assert_an_item_needed_its_kit_units(self, rows, current):
        """At this bound, the kit item read alone (all its units) passes it: Part D split it."""
        from cya.obligations.projections import ProjectionBoundExceeded

        with self.bound(rows), self.assertRaises(ProjectionBoundExceeded):
            readiness._read(
                str(self.org.pk),
                [str(self.vehicle.pk)],
                self.clock.now,
                current,
                item_ids=frozenset({str(self.kit_item.pk)}),
            )

    def test_a_page_past_the_bound_reads_an_item_by_kit_unit(self):  # Part D
        expected = self.picture()
        rows, picture = self.smallest()
        self.assert_an_item_needed_its_kit_units(rows, current=True)
        self.assertEqual(picture, expected)

    def test_an_as_of_page_past_the_bound_reads_an_item_by_kit_unit(self):  # Part D
        now = self.clock.now
        expected = self.picture(as_of=now)
        rows, picture = self.smallest(as_of=now)
        self.assert_an_item_needed_its_kit_units(rows, current=False)
        self.assertEqual(picture, expected)


class ReadinessHttpTests(CrewUiCase):
    URL = "/api/v1/fleet-readiness"

    def supervisor_client(self):
        client, user = self.harness.sign_in("ready-sup")
        self.grant(user, "SUPERVISOR")
        return client

    def test_crew_are_refused_and_supervisors_read_json_and_the_screen(self):
        self.assertEqual(self.client.get(self.URL).status_code, 403)
        self.assertEqual(self.client.get("/fleet/readiness/").status_code, 403)
        self.assertEqual(self.client.get("/fleet/readiness/panel/").status_code, 403)
        sup = self.supervisor_client()
        body = sup.get(self.URL).json()
        self.assertEqual(body["status"], "OK")
        self.assertEqual(
            [c["code"] for c in body["categories"]], [c for c, _label in readiness.CATEGORIES]
        )
        vehicle = next(v for v in body["vehicles"] if v["vehicle_id"] == str(self.vehicle.pk))
        self.assertEqual(set(vehicle["obligations"]), {c for c, _l in readiness.CATEGORIES})
        page = sup.get("/fleet/readiness/")
        self.assertContains(page, "readiness-config")
        self.assertContains(page, "Required checks by state")
        self.assertNotContains(page, 'compliant" flag:')
        # Issue #278: SPEC 8.4.0 §17.3 wants a change shown within 60 s; with a shared picture up
        # to 15 s old, 15 s + this timer + one read must fit in that.
        self.assertEqual(page.context["config"]["refresh_seconds"], 20)
        self.assertContains(page, "Updates every 20 seconds.")

    def test_vehicle_summaries_keep_attention_signals_separate_and_link_workflows(self):
        deficiency_id = self.failed(self.suction).body["deficiency_ids"][0]
        sup = self.supervisor_client()
        page = sup.get("/fleet/readiness/")
        self.assertContains(page, 'data-attention="true"')
        self.assertContains(page, 'data-status="IN_SERVICE"')
        self.assertContains(page, "Failed: 0")
        self.assertContains(page, "Critical / High shown: 1")
        self.assertContains(page, "Overdue:")
        self.assertContains(page, "Missed:")
        self.assertContains(page, "Suspensions:")
        self.assertContains(page, "Required checks, problems and suspensions")
        self.assertContains(page, "an open Critical / High problem; a suspended check")
        self.assertNotContains(page, "top two active configured severity ranks")
        self.assertContains(page, f'href="/inspection/vehicles/{self.vehicle.pk}/"')
        self.assertContains(page, f'href="/status/vehicles/{self.vehicle.pk}/"')
        self.assertContains(page, f'href="/problems/{deficiency_id}/"')
        self.assertContains(page, 'id="readiness-attention-only"')
        self.assertNotContains(page, 'data-readiness="compliant"')

    def test_vehicle_summary_uses_configured_severity_rank_and_label(self):
        DeficiencySeverity.objects.create(
            organization=self.org,
            code="URGENT",
            revision=1,
            label="Urgent",
            description="Synthetic top severity for this organization.",
            rank=5,
            active=True,
            effective_at=self.clock.now - timedelta(days=1),
        )
        self.failed(self.suction, create=self.new_fields(severity="URGENT"))
        page = self.supervisor_client().get("/fleet/readiness/")
        self.assertContains(page, "Urgent / Critical shown: 1")
        self.assertContains(page, 'data-attention="true"')

    def test_vehicle_summary_resolves_reordered_level_by_code_at_as_of(self):
        self.failed(self.suction, create=self.new_fields(severity="MEDIUM"))
        effective = self.clock.now + timedelta(minutes=1)
        DeficiencySeverity.objects.create(
            organization=self.org,
            code="MEDIUM",
            revision=2,
            label="Serious",
            description="Synthetic reordered medium level.",
            rank=5,
            active=True,
            effective_at=effective,
        )
        self.clock.set(effective)
        page = self.supervisor_client().get("/fleet/readiness/")
        self.assertContains(page, "Serious / Critical shown: 1")
        self.assertContains(page, 'data-attention="true"')

    def test_as_of_is_validated_and_shown_as_a_static_picture(self):
        sup = self.supervisor_client()
        for query in (
            "?as_of=nope",
            "?as_of=2026-06-01T00:00:00",
            "?other=1",
            "?as_of=2999-01-01T00:00:00%2B00:00",
        ):
            with self.subTest(query):
                self.assertEqual(sup.get(self.URL + query).status_code, 400)
        then = (timezone.now() - timedelta(minutes=1)).isoformat()
        page = sup.get("/fleet/readiness/", {"as_of": then})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "This past picture does not update.")
        self.assertNotContains(page, "readiness-config")

    def test_screen_as_of_uses_station_local_time_and_spec_dst_resolution(self):
        self.org.station_zone = "America/New_York"
        self.org.save(update_fields=["station_zone"])
        sup = self.supervisor_client()
        gap = sup.get("/fleet/readiness/", {"as_of": "2025-03-09T02:30"})
        self.assertEqual(gap.status_code, 200)
        self.assertContains(gap, "As of 2025-03-09 03:00:00")
        self.assertContains(gap, 'name="as_of" type="datetime-local" value="2025-03-09T03:00"')
        fold = sup.get("/fleet/readiness/", {"as_of": "2025-11-02T01:30"})
        self.assertEqual(fold.status_code, 200)
        self.assertContains(fold, "As of 2025-11-02 01:30:00 EDT")


@override_settings(CYA_READINESS_SHARED_PICTURE_SECONDS=15)
class SharedPictureHttpTests(CrewUiCase):
    """SPEC 8.4.0 §17.3 (OQ-89, issue #278 Part J): only live panel re-reads share a picture."""

    PANEL = "/fleet/readiness/panel/"

    def setUp(self):
        super().setUp()
        shared_picture.STORE.clear()
        self.addCleanup(shared_picture.STORE.clear)
        self.sup, user = self.harness.sign_in("shared-sup")
        self.grant(user, "SUPERVISOR")

    def rename(self, name):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(display_name=name)

    def test_a_panel_re_read_may_show_the_picture_the_first_load_stored(self):
        first = self.sup.get("/fleet/readiness/")
        # SPEC 8.4.0 §17.3: the screen promises 60 s, typically 30 s, not a tighter push bound.
        self.assertContains(
            first, "Changes usually show within 30 seconds, and always within a minute."
        )
        self.assertNotContains(first, "plus the time to refresh")
        name = self.vehicle.display_name
        self.rename("Renamed medic")
        # The test clock advances a microsecond per reading, so stay clear of the exact bound
        # here; LivePictureTests checks exactly 15 s and 15 s + 1 µs.
        stored_at = first.context["picture"].as_of
        self.clock.set(stored_at + timedelta(seconds=14))
        shared = self.sup.get(self.PANEL)
        self.assertContains(shared, name)
        self.assertNotContains(shared, "Renamed medic")
        self.assertEqual(shared.context["picture"].as_of, stored_at)
        # Older than 15 s: the re-read computes and stores its own.
        self.clock.set(stored_at + timedelta(seconds=16))
        self.assertContains(self.sup.get(self.PANEL), "Renamed medic")

    def test_a_first_load_never_shows_a_shared_picture(self):
        self.sup.get("/fleet/readiness/")
        self.rename("Renamed medic")
        self.assertContains(self.sup.get("/fleet/readiness/"), "Renamed medic")
        self.assertContains(self.sup.get(self.PANEL), "Renamed medic")  # it stored its own

    def test_read_only_screen_and_panel_compute_without_storing_a_shared_picture(self):
        with mock.patch("cya.attention.readiness_views.current_frame", return_value=object()):
            self.assertEqual(self.sup.get("/fleet/readiness/").status_code, 200)
            self.assertEqual(self.sup.get(self.PANEL).status_code, 200)

        self.assertIsNone(shared_picture.STORE.get(str(self.org.pk)))
        if hasattr(shared_picture.STORE, "_leases"):
            self.assertEqual(shared_picture.STORE._leases, {})

    def test_the_api_and_as_of_views_neither_read_nor_store_a_shared_picture(self):
        self.sup.get("/fleet/readiness/")
        stored = shared_picture.STORE.get(str(self.org.pk))
        self.rename("Renamed medic")
        self.clock.set(self.clock.now + timedelta(seconds=1))
        names = [
            v["display_name"] for v in self.sup.get("/api/v1/fleet-readiness").json()["vehicles"]
        ]
        self.assertIn("Renamed medic", names)
        then = self.clock.now.isoformat()
        self.assertContains(self.sup.get(self.PANEL, {"as_of": then}), "Renamed medic")
        self.assertContains(self.sup.get("/fleet/readiness/", {"as_of": then}), "Renamed medic")
        self.assertEqual(shared_picture.STORE.get(str(self.org.pk)), stored)

    def test_the_role_check_runs_before_any_shared_picture(self):
        self.sup.get("/fleet/readiness/")
        self.assertEqual(self.client.get(self.PANEL).status_code, 403)  # crew

    @override_settings(CYA_READINESS_SHARED_PICTURE_SECONDS=0)
    def test_zero_turns_sharing_off(self):
        self.sup.get("/fleet/readiness/")
        self.rename("Renamed medic")
        self.assertContains(self.sup.get(self.PANEL), "Renamed medic")


class ReadinessScriptTests(SimpleTestCase):
    @skipUnless(shutil.which("node"), "optional Node client harness is unavailable")
    def test_offline_readiness_script_regressions(self):
        script = Path(__file__).with_name("readiness_script_harness.js")
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
