"""Item attention, view ordering, the filter and as-of reproducibility (issue 83 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/83))."""

from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from cya.attention.checklist import (
    ChecklistQueryError,
    _effective_position_order,
    vehicle_checklist,
)
from cya.attention.facts import item_attention, verify_attention
from cya.attention.tests.support import AttentionCase
from cya.checklists import commands as checklist_commands
from cya.checklists.models import ChecklistTemplate, Compartment, Item, VehicleSystem
from cya.checks.commands import correct_check
from cya.deficiencies.commands import regrade_severity
from cya.deficiencies.models import DeficiencyEvent, DeficiencyProjection
from cya.inspections import commands as inspection_commands
from cya.inspections.models import InspectionSession
from cya.kits.positions import (
    add_position,
    alphabetize_positions,
    alphabetize_preview,
    revise_position,
)
from cya.kits.tests.support import KitCase
from cya.obligations.models import Obligation
from cya.obligations.projections import get_vehicle_obligations_as_of
from cya.obligations.state import NO_KIT, CheckEvidence, State, SuspensionEvidence
from cya.operations.commands import set_vehicle_status


class ItemReadTests(AttentionCase):
    """Issue #278: a read naming items gives those items' rows exactly as the whole list does."""

    def assert_item_reads_match(self, **kw):
        full = self.rows(**kw)
        for item_id in {r.item_id for r in self.rows()}:
            part = vehicle_checklist(
                str(self.org.pk), str(self.vehicle.pk), item_ids=[item_id], **kw
            )
            self.assertIsNone(part.group_progress)
            self.assertEqual(list(part.rows), [r for r in full if r.item_id == item_id], kw)

    def history(self):
        self.clock.set(self.at(hours=5, minutes=30))
        self.failed(self.suction)  # red, with a deficiency
        self.record(self.masks, quantity=6)
        self.failed(self.kit_item, kit_id=self.kit_b)  # one kit's row only
        self.clock.set(self.at(days=1, hours=7))  # due again; yesterday's rows are history

    def test_each_item_read_matches_the_whole_list_in_every_view(self):
        self.history()
        self.assertTrue(any(r.attention.red for r in self.rows()))
        for kw in (
            {},
            {"view": "PRIORITY"},
            {"needs_attention_only": True},
            {"checklist_version_id": self.version_id},
        ):
            self.assert_item_reads_match(**kw)

    def test_it_matches_without_the_current_projection_too(self):
        self.history()
        with mock.patch("cya.obligations.current.current_rows", return_value=None):
            self.assert_item_reads_match()

    def test_an_item_read_evaluates_only_that_items_obligations(self):
        from cya.obligations import current

        self.history()
        calls = []
        real = current.evaluate_facts

        def counting(facts, instant):
            calls.append(facts)
            return real(facts, instant)

        with mock.patch.object(current, "evaluate_facts", side_effect=counting):
            self.rows()
            whole = len(calls)
            calls.clear()
            vehicle_checklist(str(self.org.pk), str(self.vehicle.pk), item_ids=[str(self.masks.pk)])
        self.assertGreater(whole, len(calls), "the whole read used the current projection")
        self.assertTrue(calls)

    def test_the_projection_read_is_limited_to_the_items(self):  # issue #278 Part H
        from cya.attention.checklist import _fact_item_id
        from cya.obligations.current import current_rows, evaluate_facts

        self.history()
        org, vehicle, now = str(self.org.pk), str(self.vehicle.pk), self.clock.now
        whole = current_rows(org, [vehicle], now, include_all_ad_hoc=True)[vehicle]
        for item in (self.suction, self.masks, self.kit_item):
            item = str(item.pk)
            part = current_rows(org, [vehicle], now, include_all_ad_hoc=True, item_ids={item})
            expected = [f for f in whole if _fact_item_id(f) == item]
            self.assertTrue(expected)
            self.assertEqual(
                [evaluate_facts(f, now) for f in part[vehicle]],
                [evaluate_facts(f, now) for f in expected],
            )

    def test_the_deficiency_read_is_limited_to_the_items(self):  # issue #278 Part H
        from cya.attention.facts import deficiency_facts

        self.history()
        org, vehicle = str(self.org.pk), str(self.vehicle.pk)
        for as_of in (None, self.clock.now):
            whole = deficiency_facts(org, vehicle, as_of)
            self.assertTrue(whole)
            for item in (self.suction, self.masks, self.kit_item):
                item = str(item.pk)
                expected = [
                    d
                    for d in whole
                    if item in d.item_ids or any(i == item for i, _unit in d.item_units)
                ]
                with self.subTest(as_of=as_of, item=item):
                    self.assertEqual(deficiency_facts(org, vehicle, as_of, {item}), expected)

    def test_bad_item_lists_are_refused(self):
        org, vehicle = str(self.org.pk), str(self.vehicle.pk)
        too_many = [str(uuid4()) for _ in range(21)]
        for item_ids in ([], ["nope"], [None], too_many):
            with self.assertRaises(ChecklistQueryError) as raised:
                vehicle_checklist(org, vehicle, item_ids=item_ids)
            self.assertEqual(raised.exception.code, "INVALID_ITEMS")


class RowBoundTests(AttentionCase):
    """Issue #347: past the row bound, the checklist reads its items in parts, with the same rows."""

    def setUp(self):
        super().setUp()
        self.clock.set(self.at(hours=5, minutes=30))
        self.failed(self.suction)
        self.record(self.masks, quantity=6)
        self.failed(self.kit_item, kit_id=self.kit_b)
        self.clock.set(self.at(days=1, hours=7))

    def bound(self, rows):
        from cya.obligations import current, projections

        return mock.patch.multiple(projections, MAX_ROWS=rows), mock.patch.multiple(
            current, MAX_ROWS=rows
        )

    def per_item(self):
        from collections import Counter

        from cya.attention.checklist import _fact_item_id
        from cya.obligations.current import current_rows

        vehicle = str(self.vehicle.pk)
        whole = current_rows(str(self.org.pk), [vehicle], self.clock.now, include_all_ad_hoc=True)
        return Counter(_fact_item_id(f) for f in whole[vehicle])

    def test_a_vehicle_past_the_bound_gets_the_whole_lists_rows(self):
        counts = self.per_item()
        self.assertGreater(len(counts), 2)
        views = ({}, {"view": "PRIORITY"}, {"needs_attention_only": True})
        expected = [self.rows(**kw) for kw in views]
        bound = max(counts.values())
        self.assertLess(bound, sum(counts.values()), "the whole window must pass the bound")
        first, second = self.bound(bound)
        with first, second:
            for kw, rows in zip(views, expected, strict=True):
                self.assertEqual(self.rows(**kw), rows, kw)
            for item_id in counts:
                part = vehicle_checklist(str(self.org.pk), str(self.vehicle.pk), item_ids=[item_id])
                self.assertEqual(list(part.rows), [r for r in expected[0] if r.item_id == item_id])

    def per_key(self):
        from collections import Counter

        from cya.obligations.current import current_rows, evaluate_facts

        vehicle, now = str(self.vehicle.pk), self.clock.now
        whole = current_rows(str(self.org.pk), [vehicle], now, include_all_ad_hoc=True)
        return Counter(
            (str(s.obligation.item_id), str(s.obligation.unit_key))
            for s in (evaluate_facts(f, now) for f in whole[vehicle])
        )

    def test_an_item_past_the_bound_is_read_in_parts_of_its_kit_units(self):  # Part D
        items, keys = self.per_item(), self.per_key()
        bound = max(keys.values())
        self.assertTrue(
            any(count > bound for count in items.values()),
            "some item must pass the bound on its own",
        )
        expected = self.rows()
        first, second = self.bound(bound)
        with first, second:
            self.assertEqual(self.rows(), expected)

    def test_without_the_current_projection_an_item_is_read_by_kit_unit(self):  # Part D
        from cya.obligations.projections import ProjectionBoundExceeded

        expected = self.rows()
        no_cache = mock.patch("cya.obligations.current.current_rows", return_value=None)
        for rows in range(1, 500):
            first, second = self.bound(rows)
            with first, second, no_cache:
                try:
                    found = self.rows()
                except ProjectionBoundExceeded:
                    continue
                with self.assertRaises(ProjectionBoundExceeded, msg="the item alone passes it"):
                    self.item_states(frozenset({str(self.kit_item.pk)}))
            break
        else:
            self.fail("no bound below 500 rows fits the history read")
        self.assertEqual(found, expected)

    def test_a_history_read_of_one_kit_unit_is_the_whole_reads_for_it(self):  # Part D
        from cya.obligations.projections import get_vehicle_obligations_as_of

        def states(**kw):
            return list(
                get_vehicle_obligations_as_of(
                    str(self.vehicle.pk),
                    self.clock.now,
                    organization_id=str(self.org.pk),
                    include_all_ad_hoc=True,
                    **kw,
                )
            )

        from cya.obligations.state import NO_KIT

        whole = states()
        keys = self.per_key()
        self.assertGreater(len({unit for item, unit in keys if item == str(self.kit_item.pk)}), 1)
        self.assertIn(str(NO_KIT), {unit for _item, unit in keys})  # and items outside a kit
        for item_id, unit in keys:
            part = states(item_ids=frozenset({item_id}), kit_keys=frozenset({unit}))
            self.assertTrue(part)
            self.assertEqual(
                part,
                [
                    s
                    for s in whole
                    if (str(s.obligation.item_id), str(s.obligation.unit_key)) == (item_id, unit)
                ],
            )

    def test_latest_checks_past_the_bound_are_read_in_parts_of_their_keys(self):  # Part D
        from cya.attention.facts import latest_effective_checks
        from cya.obligations.projections import ProjectionBoundExceeded

        org, vehicle, now = str(self.org.pk), str(self.vehicle.pk), self.clock.now
        keys = list(self.per_key())

        def by_key(facts):
            return sorted(facts, key=lambda f: (f.item_id, f.kit_key))

        whole = by_key(latest_effective_checks(org, vehicle, keys, now))
        self.assertGreater(len(whole), 1)
        for rows in range(1, 200):
            first, second = self.bound(rows)
            with first, second:
                try:
                    found = by_key(latest_effective_checks(org, vehicle, keys, now))
                except ProjectionBoundExceeded:
                    continue
            break
        else:
            self.fail("no bound below 200 rows fits one key's latest checks")
        self.assertEqual(found, whole)
        from cya.attention.facts import _latest_effective_checks

        first, second = self.bound(rows)
        with first, second, self.assertRaises(ProjectionBoundExceeded, msg="the whole read"):
            _latest_effective_checks(org, vehicle, keys, now)  # all keys at once pass it
        first, second = self.bound(rows)
        with (
            first,
            second,
            mock.patch(
                "cya.attention.facts._latest_effective_checks",
                side_effect=ProjectionBoundExceeded("synthetic"),
            ),
            self.assertRaises(ProjectionBoundExceeded),
        ):
            latest_effective_checks(org, vehicle, keys[:1], now)  # one key alone is refused

    def ad_hoc_orders(self, count):
        """Explicit orders for one key (suction, outside a kit), all due later: ad hoc orders
        have no lifetime cap, and the checklist reads every one of them."""
        from cya.obligations.adhoc import request_inspection

        for day in range(count):
            request_inspection(
                vehicle_id=str(self.vehicle.pk),
                due_at=self.clock.now + timedelta(days=10 + day),
                items=[{"item_id": str(self.suction.pk), "kit_instance_id": None}],
                explanation="Synthetic explicit order.",
                **self.context(self.supervisor),
            )

    def smallest_fitting(self, read):
        from cya.obligations.projections import ProjectionBoundExceeded

        for rows in range(1, 500):
            first, second = self.bound(rows)
            with first, second:
                try:
                    return rows, read()
                except ProjectionBoundExceeded:
                    continue
        self.fail("no bound below 500 rows fits")

    def suction_key(self):
        from cya.obligations.state import NO_KIT

        return frozenset({str(self.suction.pk)}), frozenset({str(NO_KIT)})

    def test_an_ad_hoc_key_past_the_bound_is_read_in_due_spans(self):  # Part D
        from cya.obligations.current import current_rows
        from cya.obligations.projections import ProjectionBoundExceeded

        self.ad_hoc_orders(8)
        expected = self.rows()
        rows, found = self.smallest_fitting(self.rows)
        self.assertEqual(found, expected)
        item_ids, kit_keys = self.suction_key()
        first, second = self.bound(rows)
        with first, second, self.assertRaises(ProjectionBoundExceeded, msg="the key alone"):
            current_rows(
                str(self.org.pk),
                [str(self.vehicle.pk)],
                self.clock.now,
                include_all_ad_hoc=True,
                item_ids=item_ids,
                kit_keys=kit_keys,
            )

    def test_without_the_current_projection_an_ad_hoc_key_is_read_in_due_spans(self):
        from cya.obligations.projections import ProjectionBoundExceeded

        self.ad_hoc_orders(8)
        expected = self.rows()
        no_cache = mock.patch("cya.obligations.current.current_rows", return_value=None)
        with no_cache:
            rows, found = self.smallest_fitting(self.rows)
        self.assertEqual(found, expected)
        item_ids, kit_keys = self.suction_key()
        first, second = self.bound(rows)
        with first, second, self.assertRaises(ProjectionBoundExceeded, msg="the key alone"):
            self.item_states(item_ids)  # suction has only the NO_KIT unit

    def test_effective_check_rows_past_the_bound_are_read_in_parts_of_the_keys(self):
        from cya.attention import facts
        from cya.attention.facts import _latest_effective_checks, latest_effective_checks
        from cya.obligations.projections import ProjectionBoundExceeded

        org, vehicle, now = str(self.org.pk), str(self.vehicle.pk), self.clock.now
        keys = list(self.per_key())
        whole = sorted(
            latest_effective_checks(org, vehicle, keys, now), key=lambda f: (f.item_id, f.kit_key)
        )
        for rows in range(1, 200):
            with mock.patch.object(facts, "MAX_ROWS", rows):
                try:
                    found = latest_effective_checks(org, vehicle, keys, now)
                except ProjectionBoundExceeded:
                    continue
                # The roots read fits (its bound is unchanged); the chains and events of all
                # keys at once do not, so the keys were split.
                with self.assertRaises(ProjectionBoundExceeded):
                    _latest_effective_checks(org, vehicle, keys, now)
            break
        else:
            self.fail("no limit below 200 rows fits one key's check rows")
        self.assertEqual(sorted(found, key=lambda f: (f.item_id, f.kit_key)), whole)

    def test_only_one_obligation_alone_past_the_bound_is_still_refused(self):
        from cya.obligations.projections import ProjectionBoundExceeded, read_in_parts

        now, reads = self.clock.now, []

        def read(items, kit_keys, span, ids):
            reads.append((span, ids))
            if ids is not None and len(ids) == 1 and "c" not in ids:
                return ids  # every obligation but "c" fits on its own
            raise ProjectionBoundExceeded("synthetic")

        def units_of(_item):
            return ["unit"]

        def ranges_of(_item, _unit):
            return now, now + timedelta(microseconds=4)

        def ids_of(_item, _unit, span):
            # Pages, as id_pages yields them: here "a", "b" on the first and "c" on the second.
            return iter([["a", "b"], ["c"]]) if span[0] == now else iter([])

        with self.assertRaises(ProjectionBoundExceeded):
            list(read_in_parts(read, ["item"], units_of, ranges_of, ids_of))
        spans = [span for span, _ids in reads if span is not None]
        # The span is halved to one microsecond, then that instant's obligations are read in
        # halves down to one; "a" and "b" are read, and only "c", which alone passes the bound,
        # is refused.
        self.assertIn((now, now + timedelta(microseconds=1)), spans)
        read_ids = [ids for _span, ids in reads]
        self.assertIn(frozenset({"a"}), read_ids)
        self.assertIn(frozenset({"b"}), read_ids)
        self.assertEqual(read_ids[-1], frozenset({"c"}))

    def test_obligation_ids_are_discovered_in_bounded_pages(self):  # Part D
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from cya.obligations.models import Obligation
        from cya.obligations.projections import id_pages

        rows = Obligation.objects.filter(organization_id=str(self.org.pk))
        every = sorted(str(pk) for pk in rows.values_list("pk", flat=True))
        self.assertGreater(len(every), 5)
        with CaptureQueriesContext(connection) as queries:
            pages = list(id_pages(rows, page=2))
        self.assertTrue(all(len(page) <= 2 for page in pages))
        self.assertEqual(sorted(pk for page in pages for pk in page), every)  # each id once
        self.assertEqual(len(queries.captured_queries), len(pages) + 1)  # one per page, + end
        self.assertTrue(all("LIMIT 2" in q["sql"] for q in queries.captured_queries))

    def test_ad_hoc_orders_due_at_one_instant_are_read_in_parts_of_the_ids(self):  # Part D
        from cya.obligations.adhoc import request_inspection
        from cya.obligations.current import current_rows
        from cya.obligations.projections import ProjectionBoundExceeded

        due = self.clock.now + timedelta(days=10)
        for _ in range(8):  # distinct operations, one caller-supplied due instant
            request_inspection(
                vehicle_id=str(self.vehicle.pk),
                due_at=due,
                items=[{"item_id": str(self.suction.pk), "kit_instance_id": None}],
                explanation="Synthetic explicit order.",
                **self.context(self.supervisor),
            )
        expected = self.rows()
        rows, found = self.smallest_fitting(self.rows)
        self.assertEqual(found, expected)
        item_ids, kit_keys = self.suction_key()
        first, second = self.bound(rows)
        with first, second, self.assertRaises(ProjectionBoundExceeded, msg="the instant alone"):
            current_rows(
                str(self.org.pk),
                [str(self.vehicle.pk)],
                self.clock.now,
                include_all_ad_hoc=True,
                item_ids=item_ids,
                kit_keys=kit_keys,
                due_range=(due, due + timedelta(microseconds=1)),
            )
        with mock.patch("cya.obligations.current.current_rows", return_value=None):
            rows, found = self.smallest_fitting(self.rows)  # the history path too
        self.assertEqual(found, expected)

    def test_below_the_bound_the_read_is_not_split(self):
        from cya.obligations import current

        real = current.current_rows
        with mock.patch.object(current, "current_rows", side_effect=real) as read:
            self.rows()
        self.assertEqual(read.call_count, 1)

    def item_states(self, item_ids=None):
        from cya.obligations.projections import get_vehicle_obligations_as_of

        return get_vehicle_obligations_as_of(
            str(self.vehicle.pk),
            self.clock.now,
            organization_id=str(self.org.pk),
            include_all_ad_hoc=True,
            item_ids=item_ids,
        )

    def history_bound(self):
        """The smallest bound every one-item history read fits in, below the whole read's."""
        from cya.obligations.projections import ProjectionBoundExceeded

        items = list(self.per_item())
        bound = 1
        while True:
            first, second = self.bound(bound)
            try:
                with first, second:
                    for item_id in items:
                        self.item_states(frozenset({item_id}))
            except ProjectionBoundExceeded:
                bound += 1
                self.assertLess(bound, 500, "a one-item read should fit a small bound")
                continue
            break
        first, second = self.bound(bound)
        with first, second, self.assertRaises(ProjectionBoundExceeded):
            self.item_states()  # the whole window passes it
        return bound

    def test_a_history_read_of_some_items_is_the_whole_reads_for_them(self):  # Part B
        whole = self.item_states()
        for item_id in self.per_item():
            part = self.item_states(frozenset({item_id}))
            self.assertTrue(part)
            self.assertEqual(list(part), [s for s in whole if str(s.obligation.item_id) == item_id])

    def test_without_the_current_projection_a_vehicle_past_the_bound_reads_in_parts(self):
        expected = self.rows()
        first, second = self.bound(self.history_bound())
        with first, second, mock.patch("cya.obligations.current.current_rows", return_value=None):
            self.assertEqual(self.rows(), expected)

    def test_an_explicit_instant_past_the_bound_reads_in_parts(self):
        instant = self.clock.now
        expected = self.rows(as_of=instant)
        first, second = self.bound(self.history_bound())
        with first, second:
            self.assertEqual(self.rows(as_of=instant), expected)


class AttentionTests(AttentionCase):
    def test_check_adapter_replaces_satisfaction_but_not_stored_attention_evidence(self):
        self.clock.set(self.at(hours=5, minutes=30))
        failed = self.failed(self.suction)
        check_id, deficiency_id = failed.body["check_id"], failed.body["deficiency_ids"][0]

        def query(**kw):
            states = get_vehicle_obligations_as_of(
                str(self.vehicle.pk),
                self.clock.now,
                organization_id=str(self.org.pk),
                start=self.at(hours=6),
                end=self.at(hours=6),
                **kw,
            )
            return next(row for row in states if row.obligation.item_id == str(self.suction.pk))

        stored = query()
        self.assertEqual((stored.state, stored.outcome), (State.SATISFIED, "FAILED"))
        adapter_pass = CheckEvidence(
            "synthetic-adapter-pass",
            str(self.org.pk),
            str(self.vehicle.pk),
            str(self.suction.pk),
            stored.obligation.id,
            self.clock.now,
            "PASSED",
        )
        for evidence, state, outcome in (
            ([], State.CURRENT, None),
            ([adapter_pass], State.SATISFIED, "PASSED"),
        ):
            with self.subTest(outcome=outcome):
                result = query(check_lookup=mock.Mock(return_value=evidence))
                self.assertEqual((result.state, result.outcome), (state, outcome))
                self.assertEqual(result.attention.check_id, check_id)
                self.assertEqual(result.attention.check_outcome, "FAILED")
                self.assertEqual(result.attention.deficiency_ids, (deficiency_id,))

        self.record(self.suction, basis_check_id=check_id)
        result = query(check_lookup=lambda **kw: [])
        self.assertEqual(result.state, State.CURRENT)
        self.assertTrue(result.attention.red)  # stored Pass clears only the check cause
        self.assertIsNone(result.attention.check_id)
        self.assertEqual(result.attention.deficiency_ids, (deficiency_id,))

    def test_a_fresh_vehicle_is_clear_and_lists_every_item_and_kit_once(self):
        rows = self.rows()
        self.assertTrue(all(not r.attention.red for r in rows))
        kit_rows = [r for r in rows if r.item_id == str(self.kit_item.pk)]
        self.assertEqual(sorted(r.kit_id for r in kit_rows), sorted([self.reference, self.kit_b]))
        self.assertEqual(len(rows), len(self.items) - 1 + 2)  # the kit item has two rows

    def test_a_failed_check_is_red_and_its_deficiency_is_listed_beside_the_item(self):
        self.failed(self.suction)
        row = self.row(self.suction)
        self.assertEqual(
            (row.attention.state, row.attention.check_outcome), ("ATTENTION", "FAILED")
        )
        self.assertEqual([d["summary"] for d in row.deficiencies], ["Synthetic summary"])
        self.assertEqual(row.deficiencies[0]["severity_code"], "HIGH")
        self.assertFalse(self.row(self.masks).attention.red)
        self.assertEqual(self.row(self.masks).deficiencies, ())

    def test_a_later_pass_does_not_clear_it_while_the_deficiency_is_unresolved(self):
        failed = self.failed(self.suction)
        self.record(self.suction, actor=self.supervisor, basis_check_id=failed.body["check_id"])
        row = self.row(self.suction)
        self.assertTrue(row.attention.red)
        self.assertIsNone(row.attention.check_id)  # the latest check is a Pass
        self.assertEqual(len(row.attention.deficiency_ids), 1)

    def test_it_clears_once_the_deficiency_is_resolved_and_the_latest_check_passes(self):
        failed = self.failed(self.suction)
        check_id = failed.body["check_id"]
        correct_check(
            check_id=check_id,
            expected_tip_check_id=check_id,
            outcome="PASSED",
            **self.context(self.crew),
        )  # COR-4: the author's Failed to Passed correction reports the deficiency in error
        self.assertFalse(self.row(self.suction).attention.red)
        self.assertEqual(self.row(self.suction).deficiencies, ())

    def test_unable_to_inspect_is_red(self):
        self.failed(self.suction, outcome="UNABLE_TO_INSPECT", explanation="Synthetic reason.")
        self.assertEqual(self.row(self.suction).attention.check_outcome, "UNABLE_TO_INSPECT")

    def test_a_failure_in_one_kit_is_red_for_that_kit_only(self):
        self.failed(self.kit_item, kit_id=self.reference)
        self.assertTrue(self.row(self.kit_item, self.reference).attention.red)
        self.assertFalse(self.row(self.kit_item, self.kit_b).attention.red)
        self.assertEqual(self.row(self.kit_item, self.kit_b).deficiencies, ())
        self.assertEqual(len(self.row(self.kit_item, self.reference).deficiencies), 1)

    def test_two_identical_kits_fail_independently(self):
        self.failed(self.kit_item, kit_id=self.reference)
        self.failed(self.kit_item, kit_id=self.kit_b)
        states = {r.kit_id: r.attention.red for r in self.rows() if r.kit_id}
        self.assertEqual(states, {self.reference: True, self.kit_b: True})

    def test_the_recompute_check_agrees_and_catches_a_stale_projection(self):
        self.failed(self.suction)
        keys = [(str(self.suction.pk), NO_KIT)]
        args = (str(self.org.pk), str(self.vehicle.pk), keys)
        self.assertEqual(verify_attention(*args, self.clock.now), [])
        DeficiencyProjection.objects.update(status="CLOSED_VERIFIED")  # simulated drift
        # The check cause keeps the key red either way, so compare the deficiency evidence.
        mismatch = verify_attention(*args, self.clock.now)
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0]["live"].deficiency_ids, ())
        self.assertEqual(len(mismatch[0]["recomputed"].deficiency_ids), 1)


class ViewTests(AttentionCase):
    def order(self, **kw):
        return [r.display_order for r in self.rows(**kw)]

    def test_normal_follows_the_checklist_order(self):
        order = self.order()
        self.assertEqual(order, sorted(order))
        self.assertEqual(self.order(view="NORMAL"), order)

    def test_priority_puts_attention_first_then_actionable_then_the_rest_in_normal_order(self):
        self.clock.set(self.at(hours=5, minutes=30))  # inside the early window: Current
        self.record(self.masks, quantity=6)  # satisfied and clear
        self.failed(self.siren)  # red
        rows = self.rows(view="PRIORITY")
        self.assertEqual(rows[0].item_id, str(self.siren.pk))
        self.assertEqual(rows[-1].item_id, str(self.masks.pk))
        middle = [r.display_order for r in rows[1:-1]]
        self.assertEqual(middle, sorted(middle))
        self.assertEqual({r.item_id for r in rows}, {r.item_id for r in self.rows()})

    def test_needs_attention_only_before_the_window_keeps_red_rows_only(self):
        self.failed(self.siren)
        rows = self.rows(needs_attention_only=True)
        self.assertEqual([r.item_id for r in rows], [str(self.siren.pk)])

    def test_needs_attention_only_in_the_window_adds_unsatisfied_rows_and_drops_done_ones(self):
        self.clock.set(self.at(hours=5, minutes=30))
        self.record(self.masks, quantity=6)
        ids = {r.item_id for r in self.rows(needs_attention_only=True)}
        self.assertNotIn(str(self.masks.pk), ids)
        self.assertIn(str(self.suction.pk), ids)
        self.assertIn(str(self.kit_item.pk), ids)

    def test_a_satisfied_row_says_when_it_was_satisfied(self):
        # Issue #140: the crew screen compares the newest check with this instant.
        self.clock.set(self.at(hours=5, minutes=30))
        self.assertIsNone(self.row(self.masks).obligation_completed_at)
        recorded_at = self.clock.now
        self.record(self.masks, quantity=6)
        row = self.row(self.masks)
        self.assertEqual(row.obligation_state, "SATISFIED")
        self.assertGreaterEqual(
            row.obligation_completed_at, recorded_at
        )  # the clock ticks per read
        self.assertEqual(row.obligation_completed_at, row.latest_check_at)

    def test_overdue_rows_stay_in_the_filter(self):
        self.clock.set(self.at(hours=9))
        row = self.row(self.suction, needs_attention_only=True)
        self.assertEqual(row.obligation_state, "OVERDUE")

    def test_the_filter_works_in_either_view(self):
        self.failed(self.siren)
        for view in ("NORMAL", "PRIORITY"):
            rows = self.rows(view=view, needs_attention_only=True)
            self.assertEqual([r.item_id for r in rows], [str(self.siren.pk)], view)

    def test_a_suspended_obligation_is_not_actionable_but_stays_in_the_full_list(self):
        self.clock.set(self.at(hours=5, minutes=30))

        def lookup(*, organization_id, vehicle_id, obligation_ids, as_of):
            mine = Obligation.objects.filter(pk__in=obligation_ids, item=self.suction)
            return [
                SuspensionEvidence(str(pk), as_of - timedelta(hours=1))
                for pk in mine.values_list("pk", flat=True)
            ]

        full = {r.item_id: r for r in self.rows(suspension_lookup=lookup)}
        self.assertEqual(full[str(self.suction.pk)].obligation_state, "SUSPENDED")
        only = {r.item_id for r in self.rows(needs_attention_only=True, suspension_lookup=lookup)}
        self.assertNotIn(str(self.suction.pk), only)
        self.assertIn(str(self.siren.pk), only)

    def test_a_suspended_item_with_an_unresolved_deficiency_is_red_but_out_of_the_filter(self):
        self.clock.set(self.at(hours=5, minutes=30))
        self.failed(self.suction)

        def lookup(*, organization_id, vehicle_id, obligation_ids, as_of):
            mine = Obligation.objects.filter(pk__in=obligation_ids, item=self.suction)
            return [
                SuspensionEvidence(str(pk), as_of - timedelta(hours=1))
                for pk in mine.values_list("pk", flat=True)
            ]

        full = {r.item_id: r for r in self.rows(suspension_lookup=lookup)}
        self.assertEqual(full[str(self.suction.pk)].obligation_state, "SUSPENDED")
        self.assertTrue(full[str(self.suction.pk)].attention.red)  # its deficiency stays listed
        # AC-18: a supervisor-suspended check is excluded from Needs Attention Only even while red.
        only = {r.item_id for r in self.rows(needs_attention_only=True, suspension_lookup=lookup)}
        self.assertNotIn(str(self.suction.pk), only)


class AreaOrderTests(KitCase):
    def setUp(self):
        super().setUp()
        self.publish_schedule("test-0600")
        self.record_cutover()
        self.vehicle = self.vehicles[0]
        self.checklist = self.vehicle_checklist(vehicle=self.vehicle)
        self.version_id = self.publish_checklist(self.checklist, self.own_items())
        self.bind(template=self.checklist, reconcile=False)

    def other_item(self, label="Synthetic other item"):
        return Item.objects.create(organization=self.org, label=label)

    def current_compartment(self, compartment):
        return (
            Compartment.objects.filter(
                vehicle=self.vehicle,
                stable_slot_id=compartment.stable_slot_id,
                effective_at__lte=self.clock.now,
            )
            .order_by("-revision")
            .first()
        )

    def add_position(self, kind, label, key, display_order=None):
        result = add_position(
            vehicle_id=str(self.vehicle.pk),
            kind=kind,
            label=label,
            key=key,
            display_order=display_order,
            **self.context(self.supervisor),
        )
        model = Compartment if kind == "COMPARTMENT" else VehicleSystem
        return model.objects.get(pk=result.body["row_id"])

    def add_compartment(self, label, key, display_order=None):
        return self.add_position("COMPARTMENT", label, key, display_order)

    def add_system(self, label, key, display_order=None):
        return self.add_position("SYSTEM", label, key, display_order)

    def revise_compartment(self, compartment, display_order):
        return revise_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            stable_slot_id=str(compartment.stable_slot_id),
            display_order=display_order,
            **self.context(self.supervisor),
        )

    def publish_positioned_items(self, ten, two, *, explicit=False):
        unplaced = self.spec(
            self.other_item("Synthetic unplaced item"), 1, compartment_id=None, system_id=None
        )
        ten_item = self.spec(self.suction, 10, compartment_id=str(ten.pk), system_id=None)
        two_item = self.spec(self.masks, 20, compartment_id=str(two.pk), system_id=None)
        system_item = self.spec(self.siren, 30, compartment_id=None, system_id=str(self.system.pk))
        items = [unplaced, ten_item, two_item, system_item]
        if explicit:
            explicit_item = self.other_item()
            cabinet = self.current_compartment(self.cabinet)
            items.append(self.spec(explicit_item, 15, compartment_id=str(cabinet.pk)))
        self.version_id = self.publish_checklist(self.checklist, items)
        return self.version_id

    def group_keys(self, **kwargs):
        if "session" not in kwargs:
            kwargs["checklist_version_id"] = self.version_id
        result = vehicle_checklist(str(self.org.pk), str(self.vehicle.pk), **kwargs)
        return [group["key"] for group in result.group_progress]

    def test_area_groups_use_effective_position_order_and_put_not_placed_last(self):
        ten = self.add_compartment("Interior 10", "attention-interior-10")
        two = self.add_compartment("Interior 2", "attention-interior-2")
        self.revise_compartment(self.cabinet, 1)
        self.publish_positioned_items(ten, two, explicit=True)

        result = vehicle_checklist(
            str(self.org.pk), str(self.vehicle.pk), checklist_version_id=self.version_id
        )
        self.assertEqual([row.display_order for row in result.rows], [1, 10, 15, 20, 30])
        self.assertEqual(
            [group["key"] for group in result.group_progress],
            [
                f"compartment:{self.current_compartment(self.cabinet).pk}",
                f"compartment:{two.pk}",
                f"compartment:{ten.pk}",
                f"system:{self.system.pk}",
                "not-placed",
            ],
        )
        with CaptureQueriesContext(connection) as queries:
            _effective_position_order(str(self.org.pk), str(self.vehicle.pk), self.clock.now)
        self.assertEqual(len(queries), 1)
        self.assertIn("UNION ALL", queries[0]["sql"].upper())

    def test_alphabetizing_positions_reorders_area_groups(self):
        ten = self.add_compartment("Interior 10", "attention-alphabetize-10", display_order=1)
        two = self.add_compartment("Interior 2", "attention-alphabetize-2", display_order=2)
        self.publish_positioned_items(ten, two)
        self.assertEqual(self.group_keys()[:2], [f"compartment:{ten.pk}", f"compartment:{two.pk}"])

        preview = alphabetize_preview(
            vehicle_id=str(self.vehicle.pk), organization_id=str(self.org.pk), at=self.clock.now
        )
        alphabetize_positions(
            vehicle_id=str(self.vehicle.pk),
            expected_layout_digest=preview["layout_digest"],
            **self.context(self.supervisor),
        )

        current_ten = self.current_compartment(ten)
        current_two = self.current_compartment(two)
        self.assertEqual(
            self.group_keys()[:2],
            [f"compartment:{current_two.pk}", f"compartment:{current_ten.pk}"],
        )

    def test_system_area_groups_use_natural_order_independently(self):
        ten = self.add_system("Electrical 10", "attention-system-10")
        two = self.add_system("Electrical 2", "attention-system-2")
        items = [
            self.spec(self.siren, 10, compartment_id=None, system_id=str(ten.pk)),
            self.spec(
                self.other_item("Synthetic second system item"),
                20,
                compartment_id=None,
                system_id=str(two.pk),
            ),
        ]
        self.version_id = self.publish_checklist(self.checklist, items)

        self.assertEqual(self.group_keys(), [f"system:{two.pk}", f"system:{ten.pk}"])

    def test_session_area_order_uses_position_revisions_at_open_time(self):
        ten = self.add_compartment("Interior 10", "attention-session-10", display_order=1)
        two = self.add_compartment("Interior 2", "attention-session-2", display_order=2)
        self.publish_positioned_items(ten, two)
        opened = inspection_commands.open_or_join_session(
            vehicle_id=str(self.vehicle.pk),
            template_id=str(self.checklist.pk),
            **self.context(self.crew),
        )
        session = InspectionSession.objects.get(pk=opened.body["session_id"])

        self.revise_compartment(ten, 3)
        self.revise_compartment(two, 1)

        self.assertEqual(
            self.group_keys(session=session)[:2],
            [f"compartment:{ten.pk}", f"compartment:{two.pk}"],
        )
        self.assertEqual(
            self.group_keys(as_of=self.clock.now)[:2],
            [
                f"compartment:{self.current_compartment(two).pk}",
                f"compartment:{self.current_compartment(ten).pk}",
            ],
        )
        ranked = _effective_position_order(str(self.org.pk), str(self.vehicle.pk), self.clock.now)
        current_ten = self.current_compartment(ten)
        current_two = self.current_compartment(two)
        self.assertEqual(
            ranked[("COMPARTMENT", str(ten.pk))],
            ranked[("COMPARTMENT", str(current_ten.pk))],
        )
        self.assertEqual(
            ranked[("COMPARTMENT", str(two.pk))],
            ranked[("COMPARTMENT", str(current_two.pk))],
        )


class MissedObligationTests(AttentionCase):
    """An obligation unsatisfied after L = G + w_late no longer decides the row (SCH-2, #66).

    Day 0's suction obligation is due 06:00 with G = 07:00, so L = 19:00 by default (w_late
    12 h); day 1's is due 06:00 the next morning and its window opens at 05:00. The test clock
    advances a microsecond on every read, so exact boundaries are read with an explicit as_of.
    """

    TICK = timedelta(microseconds=1)

    def test_until_the_late_limit_the_row_stays_overdue_and_actionable(self):
        self.clock.set(self.at(days=1))
        for instant in (self.at(hours=7) + self.TICK, self.at(hours=19)):  # just after G, at L
            with self.subTest(instant=instant):
                row = self.row(self.suction, needs_attention_only=True, as_of=instant)
                self.assertEqual((row.obligation_state, row.due_at), ("OVERDUE", self.at(hours=6)))
                self.assertTrue(row.needs_action)

    def test_after_the_late_limit_the_row_shows_the_next_obligation(self):
        self.clock.set(self.at(days=1))
        instant = self.at(hours=19) + self.TICK
        row = self.row(self.suction, as_of=instant)
        self.assertEqual((row.obligation_state, row.due_at), ("UPCOMING", self.at(days=1, hours=6)))
        self.assertFalse(row.needs_action)
        ids = {r.item_id for r in self.rows(needs_attention_only=True, as_of=instant)}
        self.assertNotIn(str(self.suction.pk), ids)

    def test_a_missed_check_does_not_hide_todays_open_window(self):
        self.clock.set(self.at(days=1, hours=5, minutes=30))
        row = self.row(self.suction, needs_attention_only=True)
        self.assertEqual((row.obligation_state, row.due_at), ("CURRENT", self.at(days=1, hours=6)))

    def test_a_missed_check_does_not_hide_todays_completed_one(self):
        self.clock.set(self.at(days=1, hours=5, minutes=30))
        self.record(self.suction)
        row = self.row(self.suction)
        self.assertEqual(row.obligation_state, "SATISFIED")
        self.assertEqual(row.due_at, self.at(days=1, hours=6))
        self.assertFalse(row.needs_action)

    def test_an_earlier_as_of_applies_the_limit_at_that_instant(self):
        self.clock.set(self.at(days=1, hours=5, minutes=30))
        row = self.row(self.suction, as_of=self.at(hours=9))
        self.assertEqual((row.obligation_state, row.due_at), ("OVERDUE", self.at(hours=6)))
        self.assertEqual(self.row(self.suction).obligation_state, "CURRENT")

    def test_the_limit_is_pinned_at_creation_including_no_late_completion(self):
        # SCH-2/SCH-3 (issue #80): day 0 was created with the default 12 h, so changing the
        # setting later does not move its limit; day 2 onwards is created with no late window.
        self.clock.set(self.at(days=1))
        nine = self.at(hours=9)
        for hours in (2, 1, 0):
            with self.subTest(hours=hours), override_settings(CYA_LATE_COMPLETION_HOURS=hours):
                self.assertEqual(self.row(self.suction, as_of=nine).obligation_state, "OVERDUE")
        with override_settings(CYA_LATE_COMPLETION_HOURS=0):
            self.clock.set(self.at(days=1, hours=7))
            self.assertEqual(self.generate().failures, [])  # days 2 and 3 pin 0 h
        self.clock.set(self.at(days=3))
        g = self.at(days=2, hours=7)
        self.assertEqual(self.row(self.suction, as_of=g).obligation_state, "DUE")  # exactly G
        after_g = self.row(self.suction, as_of=g + self.TICK)  # missed: shows day 3 instead
        self.assertEqual(
            (after_g.obligation_state, after_g.due_at), ("UPCOMING", self.at(days=3, hours=6))
        )

    def test_an_unable_check_past_the_limit_leaves_the_row_but_keeps_it_red(self):
        # Assumption recorded on issue #66: an Unable-to-Inspect obligation waits for supervisor
        # completion on its own page (UTI-1/UTI-2), not on the checklist, so it follows SCH-2 too.
        self.clock.set(self.at(hours=9))
        self.failed(self.suction, outcome="UNABLE_TO_INSPECT", explanation="Synthetic reason.")
        self.assertEqual(self.row(self.suction).obligation_state, "OVERDUE")
        self.clock.set(self.at(hours=20))
        row = self.row(self.suction)
        self.assertEqual(row.obligation_state, "UPCOMING")
        self.assertEqual(row.attention.check_outcome, "UNABLE_TO_INSPECT")
        self.assertTrue(row.attention.red)

    def test_history_still_records_the_missed_obligation_as_overdue(self):
        self.clock.set(self.at(days=1, hours=5, minutes=30))
        states = get_vehicle_obligations_as_of(
            str(self.vehicle.pk), self.clock.now, organization_id=str(self.org.pk)
        )
        missed = [
            s
            for s in states
            if s.obligation.item_id == str(self.suction.pk)
            and s.obligation.due_at == self.at(hours=6)
        ]
        self.assertEqual([s.state for s in missed], [State.OVERDUE])


class QueryTests(AttentionCase):
    def test_the_vehicle_status_is_included(self):
        self.assertEqual(vehicle_checklist(*self.args()).vehicle_status["status"], "IN_SERVICE")
        set_vehicle_status(
            vehicle_id=str(self.vehicle.pk),
            status="LIMITED_SERVICE",
            explanation="Synthetic reason.",
            restrictions="Synthetic restriction.",
            **self.context(self.supervisor),
        )
        status = vehicle_checklist(*self.args()).vehicle_status
        self.assertEqual(
            (status["status"], status["restrictions"]),
            ("LIMITED_SERVICE", "Synthetic restriction."),
        )

    def args(self):
        return str(self.org.pk), str(self.vehicle.pk)

    def test_a_re_grade_changes_the_listed_severity_from_its_instant_on_only(self):
        failed = self.failed(self.suction)
        deficiency_id = failed.body["deficiency_ids"][0]
        before = self.clock.now
        expected = DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence")
        result = regrade_severity(
            deficiency_id=deficiency_id,
            severity="LOW",
            explanation="Synthetic reason for the new grade.",
            expected_event_id=expected.pk,
            **self.context(self.supervisor),
        )
        self.assertEqual(result.status, 201)
        after = self.clock.now

        def level(instant=None):
            kw = {} if instant is None else {"as_of": instant}
            return self.row(self.suction, **kw).deficiencies[0]["severity_code"]

        self.assertEqual(level(), "LOW")
        self.assertEqual(level(after), "LOW")
        self.assertEqual(level(before), "HIGH")  # the as-of contract: the past stays as it was
        self.assertNotEqual(
            self.row(self.suction).deficiencies[0]["severity_label"],
            self.row(self.suction, as_of=before).deficiencies[0]["severity_label"],
        )

    def test_an_as_of_query_reproduces_the_past_after_later_events(self):
        before = self.clock.now
        failed = self.failed(self.suction)
        recorded = self.clock.now
        check_id = failed.body["check_id"]
        correct_check(
            check_id=check_id,
            expected_tip_check_id=check_id,
            outcome="PASSED",
            **self.context(self.crew),
        )
        after = self.clock.now

        def red(instant):
            row = [
                r
                for r in vehicle_checklist(*self.args(), as_of=instant).rows
                if r.item_id == str(self.suction.pk)
            ][0]
            return row.attention.red, len(row.deficiencies)

        self.assertEqual(red(before), (False, 0))
        self.assertEqual(red(recorded), (True, 1))
        self.assertEqual(red(after), (False, 0))
        self.assertEqual(red(recorded), (True, 1))  # unchanged by the later correction
        self.assertEqual(
            item_attention(*self.args(), [(str(self.suction.pk), NO_KIT)], recorded)[
                (str(self.suction.pk), NO_KIT)
            ].red,
            True,
        )

    def test_an_invalidated_chain_is_not_the_latest_effective_check(self):
        from cya.checks.commands import invalidate_chain

        first = self.record(self.suction).body["check_id"]
        self.clock.set(self.clock.now + timedelta(minutes=1))
        bad = self.failed(self.suction, deficiency=None, outcome="PASSED")  # a second Pass
        invalidate_chain(
            check_id=bad.body["check_id"],
            explanation="Synthetic reason.",
            **self.context(self.admin),
        )
        self.assertFalse(self.row(self.suction).attention.red)
        self.assertTrue(first)

    def test_bad_input_is_refused(self):
        for kwargs, code in (
            ({"view": "SIDEWAYS"}, "INVALID_VIEW"),
            ({"needs_attention_only": "yes"}, "INVALID_FILTER"),
            ({"as_of": self.clock.now.replace(tzinfo=None)}, "INVALID_AS_OF"),
        ):
            with self.subTest(code=code), self.assertRaises(ChecklistQueryError) as caught:
                vehicle_checklist(*self.args(), **kwargs)
            self.assertEqual(caught.exception.code, code)

    def test_an_unknown_or_foreign_vehicle_is_not_found(self):
        from uuid import uuid4

        with self.assertRaises(ChecklistQueryError) as caught:
            vehicle_checklist(str(self.org.pk), str(uuid4()))
        self.assertEqual((caught.exception.code, caught.exception.status), ("NOT_FOUND", 404))


class BindingAndKitHistoryTests(AttentionCase):
    """Review findings on PR 135 (https://github.com/JustApu/CheckYourAmbulance-archive/pull/135): bound templates only, and kit membership as it was."""

    def second_template(self):
        """A published template with one new item, not bound to any vehicle yet."""
        item = Item.objects.create(organization=self.org, label="Synthetic second-template item")
        template = ChecklistTemplate.objects.create(
            organization=self.org, label="Synthetic second checklist"
        )
        version = checklist_commands.save_template_draft(
            template_id=str(template.pk), items=[self.spec(item, 5)], **self.context(self.admin)
        ).body["version_id"]
        checklist_commands.publish_template_version(
            version_id=version, effective_at=None, **self.context(self.admin)
        )
        return template, item

    def listed(self, item, vehicle=None, **kw):
        vehicle = vehicle or self.vehicle
        rows = vehicle_checklist(str(self.org.pk), str(vehicle.pk), **kw).rows
        return any(r.item_id == str(item.pk) for r in rows)

    def test_a_published_but_unbound_template_adds_nothing_to_the_checklist(self):
        template, item = self.second_template()
        self.assertFalse(self.listed(item))
        self.assertFalse(self.listed(item, self.vehicle_b))

    def test_a_template_bound_to_another_vehicle_does_not_reach_this_one(self):
        template, item = self.second_template()
        self.bind(self.vehicle_b, template=template, reconcile=False)
        self.assertTrue(self.listed(item, self.vehicle_b))
        self.assertFalse(self.listed(item))

    def test_binding_and_unbinding_follow_the_instant(self):
        template, item = self.second_template()
        before = self.clock.now
        self.bind(self.vehicle, template=template, reconcile=False)
        bound = self.clock.now
        self.bind(self.vehicle, template=template, action="UNBIND", reconcile=False)
        self.assertFalse(self.listed(item))
        self.assertTrue(self.listed(item, as_of=bound))  # reproduced after the unbind
        self.assertFalse(self.listed(item, as_of=before))

    def test_a_past_checklist_keeps_the_kits_that_were_there_after_a_move_or_deactivation(self):
        before = self.clock.now
        self.move(self.kit_b, self.vehicle_b)  # kit B leaves vehicle A
        self.deactivate(self.reference)
        self.assertEqual(self.kit_ids(), [])
        self.assertEqual(self.kit_ids(as_of=before), sorted([self.reference, self.kit_b]))

    def test_a_kit_added_later_is_not_in_the_past_checklist(self):
        before = self.clock.now
        added = self.add_kit("Added later").body["kit_id"]
        self.assertIn(added, self.kit_ids())
        self.assertNotIn(added, self.kit_ids(as_of=before))

    def kit_ids(self, **kw):
        rows = vehicle_checklist(str(self.org.pk), str(self.vehicle.pk), **kw).rows
        return sorted(r.kit_id for r in rows if r.item_id == str(self.kit_item.pk))
