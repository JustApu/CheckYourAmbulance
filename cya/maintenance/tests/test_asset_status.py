"""An asset's status and its scheduled checks (SPEC EQC-12 to EQC-14, AC-76, AC-77, issue #841)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import re
from datetime import date, datetime, timedelta
from html import unescape
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import RequestFactory, SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.checks.models import CheckObligationLink
from cya.conditions import asset_uti
from cya.conditions.uti import UnableCompletionError
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.equipment_maintenance import asset_pages, check_pages
from cya.equipment_maintenance.facade import still_visible
from cya.maintenance import asset_status, assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.grants import set_role_groups
from cya.maintenance.tests.test_asset_obligation_commands import AssetOwedCase
from cya.notifications.models import NotificationOutbox
from cya.obligations import asset_due
from cya.obligations.models import ObligationSelection
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import open_equipment_checks
from cya.vehicle_checks import facade as vehicle_checks
from cya.vehicle_checks.facade import CheckConflict, CheckError

OUT, IN = "OUT_OF_SERVICE", "IN_SERVICE"


def changes(*rows):
    start = datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC"))
    return [
        SimpleNamespace(id=str(hour), recorded_at=start + timedelta(hours=hour), status=status)
        for hour, status in rows
    ], (lambda hour: start + timedelta(hours=hour))


class HistoryTests(SimpleTestCase):
    def test_a_pause_begins_when_the_asset_was_last_in_service(self):
        rows, at = changes(
            (0, IN),
            (1, OUT),
            (2, "PERMANENTLY_ISSUED"),
            (3, "RETIRED"),
            (4, OUT),
            (5, IN),
            (6, OUT),
        )
        found = asset_status.pauses(rows)
        self.assertEqual(
            [(p.recorded_at, p.ended_at, p.began_at) for p in found],
            [
                (at(1), at(2), at(1)),
                (at(2), at(3), at(1)),
                (at(4), at(5), at(1)),
                (at(6), None, at(6)),
            ],
        )
        for hour, status in ((0, None), (1, OUT), (2, "PERMANENTLY_ISSUED"), (3, None), (5, None)):
            pause = asset_status.paused_at(rows, at(hour))
            self.assertEqual(pause and pause.status, status)

    def test_what_a_retirement_ends(self):
        rows, at = changes((0, IN), (2, "RETIRED"), (4, IN), (6, "WRITTEN_OFF"))
        for due, as_of, ended in (
            (1, None, 2),
            (3, None, 2),
            (4, None, 6),  # due as it is restored: owed again, until the next retirement
            (4, 5, None),
            (5, 3, 2),  # nobody knows yet that it will be restored
            (5, 5, None),
            (1, 1.5, None),
            (7, None, 6),
        ):
            with self.subTest(due=due, as_of=as_of):
                self.assertEqual(
                    asset_status.closed_at(rows, at(due), as_of and at(as_of)), ended and at(ended)
                )


class StatusCase(AssetOwedCase):
    """The monitor is due every day at 07:00, an hour each side."""

    def setUp(self):
        super().setUp()
        self.set_schedule(0)

    def record_now(self):
        return assets.asset_contexts(self.admin, [self.asset_id])[self.asset_id]

    def history(self, organization_id=None):
        """All of it, the first status first."""
        rows = assets.status_page(
            organization_id or str(self.org.pk), self.asset_id, offset=0, limit=100
        )
        return rows.changes[::-1]

    def change(self, command, *when, actor=None, reason="Synthetic", **values):
        revision = self.record_now().revision
        with self.at(*when):
            return command(
                **{"asset_id": self.asset_id, "revision": revision, "reason": reason, **values},
                **self.context(actor or self.admin),
            )

    def out(self, *when, **values):
        return self.change(assets.set_equipment_asset_status, *when, status=OUT, **values)

    def back(self, *when, **values):
        return self.change(assets.set_equipment_asset_status, *when, status=IN, **values)

    def retired(self, *when):
        return self.change(assets.retire_equipment_asset, *when)

    def restored(self, *when):
        return self.change(assets.restore_equipment_asset, *when)

    def passed(self, *when, pin=None):
        with self.at(*when):
            return self.passes(pin)

    def states(self, due, *when):
        """{item: state} at that moment of what is due at 07:00 on that day; {} if nothing is."""
        due_at = self.when(due, 7)
        found = asset_due.due_times(
            self.org.pk, self.asset_id, self.when(*when), since=due_at, until=due_at
        )
        return {i: state for each in found for i, state in each.states.items()}

    def state(self, due, *when, pin=None):
        found = self.states(due, *when).get(str((pin or self.power)["asset_item_id"]))
        return found and str(found.state)

    def refused(self, code, call):
        before = self.record_now()
        with self.assertRaises(CommandRefused) as caught:
            call()
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(self.record_now(), before)


class ExemptTests(StatusCase):
    def test_a_due_time_while_it_is_out_is_exempt_and_stays_so(self):
        self.out(0, 5)
        for when in ((0, 5, 30), (0, 6, 30), (0, 7), (0, 9), (1, 6, 30)):
            self.assertEqual(self.state(0, *when), "EXEMPT", when)
        self.back(1, 5)
        self.assertEqual(self.state(0, 1, 5, 30), "EXEMPT")
        self.assertEqual(self.state(1, 1, 7), "DUE")
        [due] = asset_due.due_times(
            self.org.pk, self.asset_id, self.when(0, 9), since=self.when(0), until=self.when(0, 9)
        )
        self.assertEqual((len(due.exempt), due.left, due.missed, due.checked), (2, (), (), False))
        self.assertTrue(due.paused)
        text = next(iter(due.states.values())).display_text
        self.assertEqual(text, "Exempt — out of service")

    def test_the_status_at_the_due_time_decides(self):
        self.out(0, 6)
        self.back(0, 7)  # back at the due time itself
        self.assertEqual(self.state(0, 0, 6, 30), "EXEMPT")
        self.assertEqual(self.state(0, 0, 7), "DUE")
        self.out(1, 7)  # out at the due time itself
        self.assertEqual(self.state(1, 1, 8), "EXEMPT")

    def test_one_satisfied_before_stays_satisfied(self):
        self.passed(0, 6, 10)
        self.out(0, 6, 30)
        self.assertEqual(self.state(0, 0, 9), "SATISFIED")
        self.assertEqual(self.state(0, 0, 9, pin=self.leads), "EXEMPT")

    def test_at_the_very_same_time_the_status_applies_first(self):
        """Whichever was saved first: a status holds from its own moment on."""
        self.passed(0, 6, 10)
        self.out(0, 6, 10)
        self.assertEqual(self.state(0, 0, 9), "EXEMPT")
        self.back(1, 5)
        self.out(1, 6, 10)
        self.passed(1, 6, 10)
        self.assertEqual(self.state(1, 1, 9), "EXEMPT")

    def test_retired_at_the_very_due_time_it_is_no_longer_owed(self):
        """A retirement holds from its own moment on, so only what was due before it is Missed."""
        self.retired(0, 7)
        self.assertEqual(self.states(0, 0, 9), {})
        self.restored(1, 5)
        self.retired(1, 7, 1)
        self.assertEqual(self.state(1, 1, 9), "MISSED")

    def test_a_check_while_it_is_out_counts_only_if_it_is_back_by_the_due_time(self):
        self.out(0, 5)
        self.passed(0, 6, 10)
        self.assertEqual(self.state(0, 0, 6, 20), "EXEMPT")
        self.back(0, 6, 30)
        self.assertEqual(self.state(0, 0, 9), "SATISFIED")
        self.out(1, 5)
        self.passed(1, 6, 10)
        self.back(1, 7, 10)
        self.assertEqual(self.state(1, 1, 9), "EXEMPT")

    def test_a_check_after_an_exempt_due_time_stands_on_its_own(self):
        self.out(0, 5)
        self.passed(0, 7, 10)
        self.back(0, 7, 20)
        self.passed(0, 7, 30, pin=self.leads)
        self.assertFalse(CheckObligationLink.objects.exists())
        self.assertEqual(self.state(0, 0, 9), "EXEMPT")
        self.assertEqual(self.state(0, 0, 9, pin=self.leads), "EXEMPT")

    def test_one_already_due_can_still_be_done_late(self):
        self.out(0, 7, 30)
        self.assertEqual(self.state(0, 0, 9), "OVERDUE")
        due = asset_due.due_times(self.org.pk, self.asset_id, self.when(0, 9))[0]
        self.assertTrue(due.paused)
        self.assertEqual(len(due.left), 2)
        self.passed(0, 9)
        self.assertEqual(self.state(0, 0, 10), "SATISFIED")
        # The next window ends it, though that one is exempt itself (EQC-9).
        self.assertEqual(self.state(0, 1, 6, pin=self.leads), "MISSED")
        self.assertEqual(self.state(1, 1, 8, pin=self.leads), "EXEMPT")

    def test_going_back_creates_nothing(self):
        self.out(0, 5)
        rows = ObligationSelection.all_subjects.count()
        self.back(0, 9)
        self.assertEqual(ObligationSelection.all_subjects.count(), rows)

    def test_an_exempt_due_time_is_not_completed_by_a_manager(self):
        self.out(0, 5)
        with self.at(0, 6, 10):
            values = {"outcome": "UNABLE_TO_INSPECT", "explanation": "Synthetic"}
            check = self.fails(**values)["check_id"]
        obligation = self.row(0, 7).pk

        def complete(*when):
            with self.at(*when):
                asset_uti.complete_unable_asset_obligation(
                    obligation_id=str(obligation),
                    check_id=check,
                    explanation="Synthetic",
                    **self.context(self.admin),
                )

        with self.assertRaisesRegex(UnableCompletionError, "INELIGIBLE_OBLIGATION"):
            complete(0, 7, 10)
        self.assertEqual(self.state(0, 0, 9), "EXEMPT")

    def test_a_replaced_or_ended_due_time_is_not_exempt(self):
        self.out(0, 5)
        with self.at(0, 6, 30):
            self.end_checklist()
        self.assertEqual(self.states(0, 0, 9), {})

    def test_another_agency_and_the_past_see_their_own(self):
        self.out(0, 6, 30)
        self.assertEqual(self.state(0, 0, 6, 20), "CURRENT")
        self.assertEqual(self.history(str(uuid4())), ())

    def test_what_is_read_from_a_moment_on_decides_as_the_whole_history(self):
        """NFR-6: only what matters from then on is read, and no answer differs for it."""
        self.out(1, 12)
        self.back(2, 12)
        self.out(3, 12)
        self.retired(4, 12)
        self.restored(5, 12)
        self.retired(6, 12)
        self.restored(7, 12)
        self.back(8, 12)
        self.out(9, 12)
        whole, organization_id = self.history(), str(self.org.pk)
        moments = [self.when(day, hour) for day in range(0, 12) for hour in (7, 12, 20)]
        for since in moments:
            part = asset_status.history(organization_id, self.asset_id, since)
            self.assertEqual(part, whole[len(whole) - len(part) :])
            self.assertEqual(
                asset_status.paused_until(organization_id, self.asset_id, since),
                max(
                    (
                        min(since, p.ended_at or since)
                        for p in asset_status.pauses(whole)
                        if p.recorded_at <= since
                    ),
                    default=None,
                ),
            )
            for due_at in moments:
                if due_at < since:
                    continue
                with self.subTest(since=since, due_at=due_at):
                    self.assertEqual(
                        asset_status.paused_at(part, due_at), asset_status.paused_at(whole, due_at)
                    )
                    for at in (None, *(moment for moment in moments if moment >= since)):
                        self.assertEqual(
                            asset_status.closed_at(part, due_at, at),
                            asset_status.closed_at(whole, due_at, at),
                        )
        self.assertEqual(len(asset_status.history(organization_id, self.asset_id, moments[-1])), 2)

    def test_a_history_over_the_limit_is_refused_and_not_cut(self):
        self.out(0, 5)
        self.back(0, 9)
        organization_id = str(self.org.pk)
        with patch("cya.inventory.shared_assets.STATUS_ROWS", 3):
            self.assertEqual(
                len(asset_status.history(organization_id, self.asset_id, self.when(0, 1))), 3
            )
            self.assertEqual(self.state(0, 0, 10), "EXEMPT")
        with patch("cya.inventory.shared_assets.STATUS_ROWS", 2):
            with self.assertRaisesRegex(RuntimeError, "too many changes of status"):
                self.state(0, 0, 10)
            # From the return to service on, only that one change is read.
            changes = asset_status.history(organization_id, self.asset_id, self.when(0, 10))
            self.assertEqual([change.status for change in changes], [IN])

    def test_moves_are_not_read_with_the_status(self):
        self.out(0, 5)
        for number in range(3):
            revision = self.record_now().revision
            with self.at(0, 6, number):
                assets.move_equipment_asset(
                    asset_id=self.asset_id,
                    revision=revision,
                    place_kind="NAMED",
                    place_name=f"Synthetic shelf {number}",
                    **self.context(self.admin),
                )
        self.assertEqual([change.status for change in self.history()], [IN, OUT])


class CheckingPageTests(StatusCase):
    """The page for checks while the asset is out of service, from its real obligations (EQC-12)."""

    def checking(self, *when):
        request = RequestFactory().get(f"/equipment-maintenance/assets/{self.asset_id}/check/")
        request.cya_user = self.crew
        with self.at(*when):
            page = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(page.status_code, 200)
        text = page.content.decode()
        return text, re.findall(r"<strong>Status</strong> ([^<]*)</p>", text)

    def test_what_was_already_due_is_paused_and_can_still_be_done(self):
        self.assertEqual(self.checking(0, 9)[1], ["Overdue", "Overdue"])
        self.out(0, 7, 30)
        text, shown = self.checking(0, 9)
        self.assertEqual(shown, ["Scheduled check paused"] * 2)
        self.assertEqual(text.count("It can be completed late until"), 2)
        self.assertIn("It is exempt if the asset is still out of service then.", text)
        self.assertNotIn("Overdue", text)
        self.assertNotIn("Latest open due time", text)
        self.passed(0, 9)
        text, shown = self.checking(0, 10)
        self.assertEqual(sorted(shown), ["Done", "Scheduled check paused"])
        self.assertEqual(text.count("It can be completed late until"), 1)

    def test_the_next_due_time_does_not_hide_the_one_that_is_open(self):
        """Obligations are stored ahead; one whose window is not open yet is not the item's state."""
        for when, word in (((0, 7), "Due"), ((0, 9), "Overdue"), ((1, 5, 59), "Overdue")):
            text, shown = self.checking(*when)
            self.assertEqual(shown, [word] * 2, when)
            self.assertIn("2 items remain", text)
        self.passed(0, 9)
        self.assertEqual(sorted(self.checking(0, 10)[1]), ["Done", "Overdue"])

    def test_no_state_is_shown_as_its_code(self):
        self.out(1, 5)
        for when in ((0, 5), (0, 6, 30), (0, 7), (0, 9), (1, 5, 30), (1, 6, 30), (1, 9)):
            for shown in self.checking(*when)[1]:
                self.assertNotRegex(shown, r"^[A-Z_]+$", when)

    def test_an_exempt_due_time_is_named_and_offers_nothing_late(self):
        self.out(0, 5)
        text, shown = self.checking(0, 9)
        self.assertEqual(shown, ["Exempt — out of service"] * 2)
        self.assertIn("Exempt for this due time:", text)
        self.assertNotIn("It can be completed late until", text)

    def test_after_the_return_the_next_due_time_is_shown_as_usual(self):
        self.out(0, 5)
        self.back(1, 5)
        text, shown = self.checking(1, 9)
        self.assertEqual(shown, ["Overdue", "Overdue"])
        self.assertNotIn("Scheduled checks are paused", text)


class CheckingPageLiveTests(StatusCase):
    """A second person looking at the page is told of each change to a check (EQC-7)."""

    def setUp(self):
        super().setUp()
        self.sent = []

        async def group_send(_group, message):
            self.sent.append(message)

        self.enterContext(
            patch(
                "cya.live_updates.publish.get_channel_layer",
                return_value=SimpleNamespace(group_send=group_send),
            )
        )

    def told(self, call):
        """What the call answered, and the checks' messages it sent."""
        self.sent.clear()
        answer = call()
        return answer, [m for m in self.sent if m["kind"].startswith("check.")]

    def test_a_recorded_corrected_and_invalidated_check_is_announced_once(self):
        with self.at(0, 6, 30):
            check, recorded = self.told(self.fails)
        with self.at(0, 6, 40):
            _, corrected = self.told(
                lambda: self.correct_check(check["check_id"], outcome="PASSED")
            )
        with self.at(0, 6, 50):
            _, invalidated = self.told(lambda: self.invalidate(check["check_id"]))
        for kind, messages in (
            ("check.recorded", recorded),
            ("check.corrected", corrected),
            ("check.invalidated", invalidated),
        ):
            with self.subTest(kind=kind):
                self.assertEqual([message["kind"] for message in messages], [kind])
                self.assertEqual(
                    set(messages[0]), {"type", "organization_id", "asset_id", "event_id", "kind"}
                )
                self.assertEqual(messages[0]["organization_id"], str(self.org.pk))
                self.assertEqual(messages[0]["asset_id"], self.asset_id)
        self.assertEqual(recorded[0]["event_id"], check["check_id"])

    def test_a_repeated_and_a_refused_check_are_not_announced(self):
        context = self.context(self.crew)
        with self.at(0, 6, 30):
            first, sent = self.told(lambda: self.record(context=context, outcome="PASSED"))
            self.assertEqual(len(sent), 1)
            again, sent = self.told(lambda: self.record(context=context, outcome="PASSED"))
            self.assertEqual((again["check_id"], sent), (first["check_id"], []))

            def conflict():
                with self.assertRaises(CheckConflict):
                    self.passes(actor=self.partner)

            self.assertEqual(self.told(conflict)[1], [])
            wrong = lambda: self.correct_check(first["check_id"], actor=self.partner)  # noqa: E731

            def denied():
                with self.assertRaises((CommandDenied, CheckError)):
                    wrong()

            self.assertEqual(self.told(denied)[1], [])


class CheckingPageBoundTests(StatusCase):
    """The page costs the same however long the asset has been checked (NFR-6)."""

    def page(self, *when, query=""):
        path = f"/equipment-maintenance/assets/{self.asset_id}/check/{query}"
        request = RequestFactory().get(path)
        request.cya_user = self.crew
        with self.at(*when), CaptureQueriesContext(connection) as queries:
            page = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(page.status_code, 200)
        return page.content.decode(), len(queries)

    def session(self, *when, end=True):
        with self.at(*when):
            opened = self.open()["session_id"]
            if end:
                self.close(opened)
        return opened

    def test_the_sessions_are_the_open_one_and_the_last_few(self):
        for day in range(2):
            self.session(day, 6)
        before = self.page(2, 5)[1]
        for day in range(2, 8):
            self.session(day, 6)
        text, after = self.page(8, 5)
        self.assertEqual(text.count("Resume check from"), 5)
        self.assertLessEqual(after - before, 6)  # one state read (2 queries) for each of 3 more
        current = self.session(8, 6, end=False)
        rows = vehicle_checks.asset_check_page_sessions(
            str(self.org.pk), self.asset_id, str(self.crew.pk)
        )
        self.assertEqual(len(rows), 5)
        self.assertEqual((rows[0]["id"], rows[0]["state"]), (current, "OPEN"))

    def test_the_history_has_pages_and_the_first_costs_the_same(self):
        with self.at(0, 6):
            old = self.fails()["check_id"]
        self.passed(1, 6)
        before = self.page(1, 7)[1]
        for day in range(2, 14):
            self.passed(day, 6)
        with self.at(14, 6):
            self.correct_check(old, outcome="PASSED")
        item = str(self.power["asset_item_id"])
        rows = vehicle_checks.asset_check_page_history(str(self.org.pk), self.asset_id, [item])
        self.assertEqual(len(rows[item]), 10)
        self.assertNotIn(old, [row["id"] for row in rows[item]])
        self.assertEqual(rows[item][-1]["predecessor_check_id"], old)

        text, after = self.page(14, 7)
        self.assertLessEqual(after, before + 1)
        seen = text
        for _ in range(3):
            link = re.search(r'<a [^>]*href="([^"]+)"[^>]*>Older checks', text)
            if link is None:
                break
            text = self.page(14, 7, query="?" + unescape(link[1]).split("?", 1)[1].split("#")[0])[0]
            seen += text
        self.assertIn(self.when(1, 6).strftime("%Y-%m-%d"), seen)  # the second check ever
        # The first one was corrected on a newer page: the older page must not offer it again.
        self.assertNotIn(f'name="expected_tip_check_id" value="{old}"', seen)


class RetiredTests(StatusCase):
    def test_due_and_undone_is_missed_and_later_ones_are_not_owed(self):
        self.passed(0, 6, 10)
        self.retired(0, 7, 30)
        self.assertEqual(self.state(0, 0, 8), "SATISFIED")
        self.assertEqual(self.state(0, 0, 8, pin=self.leads), "MISSED")
        self.assertEqual(self.states(1, 1, 8), {})

    def test_not_yet_due_is_not_owed_and_applies_again_when_restored_in_time(self):
        self.retired(0, 6, 20)
        self.assertEqual(self.states(0, 0, 6, 30), {})
        self.restored(0, 6, 40)
        self.assertEqual(self.states(0, 0, 6, 30), {})
        self.assertEqual(self.state(0, 0, 6, 50), "CURRENT")
        self.passed(0, 6, 50)
        self.assertEqual(self.state(0, 0, 9), "SATISFIED")

    def test_nothing_is_owed_for_the_time_between(self):
        self.retired(0, 6, 20)
        self.reconcile(0, 12)
        self.restored(2, 5)
        self.reconcile(2, 5)
        for day in (0, 1):
            self.assertEqual(self.states(day, 2, 5, 30), {})
        self.assertEqual(self.state(2, 2, 7), "DUE")

    def test_what_the_retirement_ended_takes_no_late_check(self):
        self.retired(0, 7, 30)
        self.restored(0, 7, 40)
        self.assertEqual(self.state(0, 0, 7, 50), "MISSED")
        self.passed(0, 7, 50)
        self.assertFalse(CheckObligationLink.objects.exists())
        self.assertEqual(self.state(0, 0, 9), "MISSED")

    def test_an_exempt_one_stays_exempt(self):
        self.out(0, 5)
        self.retired(0, 8)
        self.assertEqual(self.state(0, 0, 9), "EXEMPT")


class CommandTests(StatusCase):
    def test_manage_checks_changes_it_with_a_reason_and_one_event(self):
        result = self.out(0, 5, reason=" Battery  fault ")
        event = self.history()[-1]
        self.assertEqual(
            (self.record_now().status, event.status, event.reason), (OUT, OUT, "Battery fault")
        )
        self.assertEqual(event.recorded_at, self.when(0, 5))
        self.assertEqual(result.body["status"], OUT)

    def test_it_is_refused(self):
        self.refused("REASON_REQUIRED", lambda: self.out(0, 5, reason=" "))
        self.refused("INVALID_REASON", lambda: self.out(0, 5, reason="x" * 2001))
        self.refused("NO_CHANGE", lambda: self.back(0, 5))
        self.refused("STALE_REVISION", lambda: self.out(0, 5, revision=99))
        self.refused("ASSET_NOT_FOUND", lambda: self.out(0, 5, asset_id=str(uuid4())))
        for status in ("RETIRED", "PERMANENTLY_ISSUED", "", None):
            self.refused(
                "STATUS_NOT_AVAILABLE",
                lambda status=status: self.change(
                    assets.set_equipment_asset_status, 0, 5, status=status
                ),
            )
        self.retired(0, 5)
        self.refused("ASSET_CLOSED", lambda: self.out(0, 6))

    def test_who_may_only_check_is_denied_and_it_is_audited(self):
        for closed in (False, True):
            if closed:
                self.enterContext(open_equipment_checks(False))
            before = AuditEvent.objects.filter(outcome="DENIED").count()
            with self.assertRaises(CommandDenied):
                self.out(0, 5, actor=self.admin if closed else self.crew)
            self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), before + 1)

    def told(self):
        rows = NotificationOutbox.objects.filter(
            event_type="equipment_asset.status_changed", channel="IN_APP"
        )
        return {row.recipient_user_id: row for row in rows}

    def test_those_who_manage_checks_are_told_and_no_crew(self):
        """NOT-9; never the person who did it."""
        self.out(0, 5)
        told = self.told()
        self.assertEqual(set(told), {self.supervisor.pk})
        row = told[self.supervisor.pk]
        self.assertEqual(row.payload, {"asset_id": self.asset_id, "status": OUT})
        self.assertEqual(row.deep_link, f"/equipment-maintenance/assets/{self.asset_id}/")
        self.assertTrue(still_visible(row, self.supervisor))
        self.supervisor.active = False
        self.assertFalse(still_visible(row, self.supervisor))
        self.back(0, 6, actor=self.supervisor)
        self.assertIn(self.admin.pk, self.told())

    def test_status_change_publishes_an_identifier_only_asset_update(self):
        with patch("cya.live_updates.publish.publish_asset_update") as publish:
            self.out(0, 5)
        publish.assert_called_once()
        values = publish.call_args.kwargs
        self.assertEqual(values["organization_id"], str(self.org.pk))
        self.assertEqual(values["asset_id"], self.asset_id)
        self.assertEqual(values["kind"], "status.changed")
        self.assertTrue(values["event_id"])

    def test_it_stays_among_the_assets_in_use(self):
        """Its maintenance rules stay listed (MDUE-6); those of a retired asset do not."""
        self.out(0, 5)
        self.assertTrue(self.record_now().active)
        self.retired(0, 6)
        self.assertFalse(self.record_now().active)

    def test_a_move_and_the_change_at_once(self):
        """The one that comes second was made on an old page and is refused."""
        revision = self.record_now().revision

        def attempt(command, **values):
            def run():
                try:
                    command(
                        asset_id=self.asset_id,
                        revision=revision,
                        **values,
                        **self.context(self.admin),
                    )
                except CommandRefused as refusal:
                    return refusal.reason_code
                return "DONE"

            return run

        found = self.at_once(
            attempt(assets.set_equipment_asset_status, status=OUT, reason="Synthetic"),
            attempt(assets.move_equipment_asset, place_kind="NAMED", place_name="Bench"),
        )
        self.assertEqual(sorted(found), ["DONE", "STALE_REVISION"])
        self.assertEqual(self.record_now().revision, revision + 1)

    def test_a_repeated_operation_changes_it_once(self):
        context = self.context(self.admin)
        revision = self.record_now().revision
        values = {"asset_id": self.asset_id, "revision": revision, "status": OUT}
        first = assets.set_equipment_asset_status(**values, reason="Synthetic", **context)
        again = assets.set_equipment_asset_status(**values, reason="Synthetic", **context)
        self.assertEqual(first.body, again.body)
        self.assertEqual(len(self.history()), 2)
        other = assets.set_equipment_asset_status(**values, reason="Another", **context)
        self.assertTrue(other.operation_reused)
        self.assertEqual(self.history()[-1].reason, "Synthetic")

    def test_without_the_module_it_is_denied(self):
        with test_agency_modules({VEHICLE_CHECKS}), self.assertRaises(CommandDenied):
            self.out(0, 5)

    def test_another_agency_does_not_find_it(self):
        other, admin = other_agency()
        self.enterContext(
            test_agency_modules({EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS}, agency_id=str(other.pk))
        )
        bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
        self.assertEqual(self.history(str(other.pk)), ())
        context = {**self.context(admin), "organization_id": str(other.pk)}
        self.refused(
            "ASSET_NOT_FOUND",
            lambda: assets.set_equipment_asset_status(
                asset_id=self.asset_id, revision=1, status=OUT, reason="Synthetic", **context
            ),
        )

    def test_a_check_and_the_change_at_once(self):
        """The check is wholly before or after the change, and both are kept."""

        def out():
            try:
                return assets.set_equipment_asset_status(
                    asset_id=self.asset_id,
                    revision=revision,
                    status=OUT,
                    reason="Synthetic",
                    **self.context(self.admin),
                ).body["status"]
            except CommandRefused as refusal:
                return refusal.reason_code

        revision = self.record_now().revision
        check, status, second = self.at_once(self.passes, out, out)
        self.assertIn("check_id", check)
        self.assertEqual({status, second}, {OUT, "STALE_REVISION"})


class PageTests(StatusCase):
    def page(self, *when, user=None, query="", **post):
        factory, url = RequestFactory(), "/equipment-maintenance/assets/x/" + query
        request = factory.post(url, post) if post else factory.get(url)
        request.cya_user = user or self.admin
        with self.at(*when), timezone.override(ZoneInfo("UTC")):
            return asset_pages.asset_detail(request, self.asset_id)

    def form(self, status=OUT, **values):
        return {
            "action": "set_status",
            "operation_id": str(uuid4()),
            "revision": str(self.record_now().revision),
            "status": status,
            "reason": "Stored <b>away</b>",
            **values,
        }

    def test_it_is_changed_and_the_page_says_what_was_exempt(self):
        self.assertIn("Mark out of service", self.page(0, 5).content.decode())
        self.assertEqual(self.page(0, 5, **self.form()).status_code, 302)
        page = self.page(0, 9).content.decode()
        for words in (
            "Put back in service",
            "Exempt — out of service (2 items)",
            "still out of service then",
            "Stored &lt;b&gt;away&lt;/b&gt;",
        ):
            self.assertIn(words, page)
        self.assertEqual(self.page(0, 9, **self.form(IN)).status_code, 302)
        page = self.page(0, 10).content.decode()
        self.assertIn("This asset is in service.", page)
        self.assertIn("Exempt — out of service (2 items)", page)
        self.assertNotIn("then.", page.split("Next due:")[1].split("</p>")[0])

    def follow(self, page, words):
        """The query of the page's link with these words, or None."""
        found = re.search(rf'<a href="(\?[^"#]*)#[\w-]+">{words}</a>', page)
        return found and unescape(found[1])

    def exempt_days(self, *when):
        """The days of the exempt due times on the page and on each earlier one, page by page."""
        found, query = [], ""
        while query is not None:
            page = self.page(*when, query=query).content.decode()
            shown = page.split('aria-labelledby="exempt-due">')[1:]
            dates = re.findall(r"<li>(\d{4}-\d\d-\d\d) 07:00: Exempt", shown[0]) if shown else []
            found.append([(date.fromisoformat(day) - self.first_day).days for day in dates])
            query = self.follow(page, "Show earlier exempt due times")
        return found

    def test_every_exempt_due_time_can_be_reached(self):
        """EQC-12 names them without a limit; each page has at most 31 days of them (NFR-6)."""
        self.passed(0, 7)
        self.out(0, 12)
        for day in range(0, 71):
            self.reconcile(day, 13)
        while_out = self.exempt_days(70, 9)
        self.assertEqual([day for page in while_out for day in page], list(range(70, 0, -1)))
        self.assertEqual([len(page) for page in while_out], [31, 31, 8])
        self.back(70, 12)
        # The first page has the newest ones, however long ago that was.
        self.assertEqual(
            [day for page in self.exempt_days(300, 9) for day in page], list(range(70, 0, -1))
        )

    def test_the_time_between_two_pauses_is_passed_over(self):
        self.out(0, 6)
        self.reconcile(0, 6, 30)
        self.back(0, 12)
        self.out(200, 6)
        self.reconcile(200, 6, 30)
        self.assertEqual(self.exempt_days(200, 9), [[200], [0]])
        latest = self.page(200, 9, query="?exempt=2000-01-01T00:00:00%2B00:00&saved=1")
        self.assertNotIn('id="exempt-due"', latest.content.decode())
        for value in (
            "x",
            "2026-13-01",
            "2026-12-30T07:00:00",
            "9999-01-01T00:00:00Z",
            "0001-01-01T00:00:00%2B14:00",
        ):
            query = f"?exempt={value}"
            page = self.page(200, 9, query=query).content.decode()
            self.assertEqual(page.count("07:00: Exempt"), 1, query)

    def test_the_history_has_pages(self):
        """NFR-6: 20 changes at a time, and all of them can be reached."""
        for number in range(1, 46):
            self.change(
                assets.set_equipment_asset_status,
                *(0, 9, number),
                status=OUT if number % 2 else IN,
                reason=f"Synthetic {number:02}.",
            )
        seen, query, sizes = [], "", []
        while query is not None:
            page = self.page(0, 12, query=query).content.decode()
            rows = re.findall(r"<li>[^<]*</li>", page.split('aria-labelledby="status-history">')[1])
            sizes.append(len([row for row in rows if "service" in row]))
            seen += re.findall(r"Synthetic (\d\d)\.", page)
            query = self.follow(page, "Show older changes of status")
        self.assertEqual(sizes, [20, 20, 6])  # with the first status, which has no reason
        self.assertEqual([int(number) for number in seen], list(range(45, 0, -1)))
        self.assertEqual(self.follow(page, "Show newer changes of status"), "?history=20")
        self.assertIn('<ol start="41"', page)
        for query in ("?history=x", "?history=-5"):
            self.assertIn("Synthetic 45.", self.page(0, 12, query=query).content.decode())
        # Past the end, however far: the oldest change, and no link to anything older.
        for past in (45, 46, 1_000_000, int("9" * 30)):
            page = self.page(0, 12, query=f"?history={past}").content.decode()
            self.assertIn('<ol start="46"', page)
            self.assertIsNone(self.follow(page, "Show older changes of status"))
            self.assertEqual(self.follow(page, "Show newer changes of status"), "?history=25")

    def test_a_refusal_keeps_what_was_entered(self):
        page = self.page(0, 5, **self.form(revision="99", reason="Battery"))
        self.assertEqual(page.status_code, 409)
        self.assertIn('value="Battery"', page.content.decode())
        self.assertEqual(self.page(0, 5, **self.form(reason="")).status_code, 400)

    def let_crew_view(self):
        """The asset page itself needs *view*, which crew starts without."""
        set_role_groups(
            module=EQUIPMENT_MAINTENANCE,
            role_id="CREW",
            expected_groups={"check_equipment"},
            groups={"view", "check_equipment"},
            **self.context(self.admin),
        )

    def test_who_may_only_check_reads_it(self):
        self.let_crew_view()
        page = self.page(0, 5, user=self.crew)
        self.assertIn("This asset is in service.", page.content.decode())
        self.assertNotIn("Mark out of service", page.content.decode())
        self.assertEqual(self.page(0, 5, user=self.crew, **self.form()).status_code, 403)

    def test_while_checks_are_closed_nothing_of_it_is_there(self):
        self.enterContext(open_equipment_checks(False))
        self.assertNotIn("service-status", self.page(0, 5).content.decode())
        self.assertEqual(self.page(0, 5, **self.form()).status_code, 400)
        self.assertEqual(self.record_now().status, IN)
