"""Ambulance expiration warnings (SPEC 18.0.0 AEX-1 to AEX-4, EXW-4, AC-54 (2)(3); issue #609)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.checklists.models import Vehicle
from cya.core.audit_commands import CommandDenied
from cya.core.expiry_warnings import (
    DEFAULT,
    VEHICLE_CHECKS,
    ExpiryWarningError,
    classify,
    default_days,
    effective_days,
    set_expiry_warnings,
)
from cya.core.models import AuditEvent, ExpiryWarningSetting
from cya.kits.sealable import designate_kit_sealable
from cya.kits.tests.support import KitCase
from cya.notifications import rules
from cya.notifications.models import NotificationOutbox
from cya.obligations.projections import get_vehicle_obligations_as_of
from cya.operations.expiry_notices import (
    EVENT,
    RECEIPT_BATCH,
    _payload,
    notify_expiration_warnings,
)
from cya.routing.modules import INVENTORY, module_is_subscribed
from cya.seals.expiry import _tracked_keys, warnings
from cya.seals.readers import subjects
from cya.seals.reseal import reseal
from cya.shell import home

START_DAY = date(2026, 6, 1)  # KitCase's clock starts on this day (UTC station zone)


class ClassifyTests(KitCase):
    def test_the_smallest_interval_that_holds_the_days_left(self):
        self.assertEqual(classify(10, [30, 7]), 30)
        self.assertEqual(classify(7, [30, 7]), 7)
        self.assertEqual(classify(0, [30, 7]), 7)  # usable on its date (OQ-46)
        self.assertIsNone(classify(31, [30, 7]))
        self.assertIsNone(classify(-1, [30, 7]))  # expired: SEAL-8's, not a warning
        self.assertIsNone(classify(3, []))


class ExpirySettingTests(KitCase):
    def set(self, actor=None, **kwargs):
        return set_expiry_warnings(**kwargs, **self.context(actor or self.admin))

    def test_default_and_override_follow_exw_4(self):
        self.assertEqual(effective_days(str(self.org.pk), VEHICLE_CHECKS), [])
        result = self.set(scope=DEFAULT, days=[7, 30])
        self.assertEqual(result.body["days"], [30, 7])  # largest first
        self.assertEqual(effective_days(str(self.org.pk), VEHICLE_CHECKS), [30, 7])
        self.set(scope=VEHICLE_CHECKS, days=[14])
        self.assertEqual(effective_days(str(self.org.pk), VEHICLE_CHECKS), [14])
        self.assertEqual(default_days(str(self.org.pk)), [30, 7])
        self.set(scope=VEHICLE_CHECKS, use_default=True)
        self.assertEqual(effective_days(str(self.org.pk), VEHICLE_CHECKS), [30, 7])
        self.assertEqual(
            list(
                ExpiryWarningSetting.objects.filter(scope=VEHICLE_CHECKS)
                .order_by("revision")
                .values_list("revision", "use_default")
            ),
            [(1, False), (2, True)],
        )
        audit = AuditEvent.objects.filter(action="EXPIRY_WARNING_SET").order_by("recorded_at")
        self.assertEqual(audit.count(), 3)
        self.assertEqual(audit.last().prior_snapshot["values"]["days"], [14])

    def test_only_an_administrator_may_change_either_scope(self):
        for actor in (self.supervisor, self.crew):
            for scope in (DEFAULT, VEHICLE_CHECKS):
                with self.subTest(actor=actor.pk, scope=scope), self.assertRaises(CommandDenied):
                    self.set(actor=actor, scope=scope, days=[30])
        self.assertFalse(ExpiryWarningSetting.objects.exists())

    def test_invalid_input_writes_nothing(self):
        for kwargs in (
            {"scope": DEFAULT, "days": [0]},
            {"scope": DEFAULT, "days": [366]},
            {"scope": DEFAULT, "days": [30, 30]},
            {"scope": DEFAULT, "days": [1, 2, 3, 4, 5, 6]},
            {"scope": DEFAULT, "days": ["30"]},
            {"scope": DEFAULT, "days": [True]},
            {"scope": DEFAULT, "use_default": True},
            {"scope": VEHICLE_CHECKS, "use_default": True, "days": [7]},
            {"scope": "NOT_A_SCOPE", "days": [7]},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ExpiryWarningError):
                self.set(**kwargs)
        self.assertFalse(ExpiryWarningSetting.objects.exists())

    def test_the_same_setting_is_nothing_to_change(self):
        self.set(scope=DEFAULT, days=[30, 7])
        with self.assertRaises(ExpiryWarningError) as caught:
            self.set(scope=DEFAULT, days=[7, 30])
        self.assertEqual(caught.exception.code, "NO_CHANGE")
        with self.assertRaises(ExpiryWarningError):
            self.set(scope=VEHICLE_CHECKS, use_default=True)  # already uses the default

    def test_the_database_refuses_bad_rows_and_changes(self):
        self.set(scope=DEFAULT, days=[30, 7])
        row = ExpiryWarningSetting.objects.get()
        for sql, params in (
            ("UPDATE expiry_warning_setting SET days='[1]' WHERE id=%s", [row.pk]),
            ("DELETE FROM expiry_warning_setting WHERE id=%s", [row.pk]),
        ):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(sql, params)
        for days in ("[7, 30]", "[0]", "[30, 30]", '["7"]', "[7.5]", "[true]", "[366]", "{}"):
            with self.subTest(days=days), self.assertRaises(DatabaseError), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO expiry_warning_setting (id, organization_id, scope, revision,"
                        " days, use_default, command_id, recorded_at, actor_user_id,"
                        " actor_roles_at_time) SELECT UUID(), organization_id, scope, 2, %s, 0,"
                        " command_id, recorded_at, actor_user_id, actor_roles_at_time"
                        " FROM expiry_warning_setting WHERE id=%s",
                        [days, row.pk],
                    )
        self.assertEqual(ExpiryWarningSetting.objects.count(), 1)
        with connection.cursor() as cursor:  # the same row shape with valid days is accepted
            cursor.execute(
                "INSERT INTO expiry_warning_setting (id, organization_id, scope, revision,"
                " days, use_default, command_id, recorded_at, actor_user_id,"
                " actor_roles_at_time) SELECT UUID(), organization_id, scope, 2, '[30]', 0,"
                " command_id, recorded_at, actor_user_id, actor_roles_at_time"
                " FROM expiry_warning_setting WHERE id=%s",
                [row.pk],
            )
        self.assertEqual(ExpiryWarningSetting.objects.count(), 2)

    def test_concurrent_changes_number_each_scope_consecutively(self):
        meeting = Barrier(3)
        calls = [
            {"scope": DEFAULT, "days": [30]},
            {"scope": DEFAULT, "days": [60, 7]},
            {"scope": VEHICLE_CHECKS, "days": [14]},
        ]
        contexts = [self.context(self.admin) for _ in calls]

        def run(index):
            meeting.wait(timeout=10)
            try:
                return set_expiry_warnings(**calls[index], **contexts[index]).body["revision"]
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=3) as pool:
            revisions = list(pool.map(run, range(3)))
        self.assertEqual(sorted(revisions[:2]), [1, 2])
        self.assertEqual(revisions[2], 1)
        self.assertEqual(
            sorted(ExpiryWarningSetting.objects.values_list("scope", "revision")),
            [(DEFAULT, 1), (DEFAULT, 2), (VEHICLE_CHECKS, 1)],
        )
        self.assertEqual(AuditEvent.objects.filter(action="EXPIRY_WARNING_SET").count(), 3)


class SealedKitCase(KitCase):
    """A sealed kit whose one item recorded an expiration ten days after the start day."""

    def setUp(self):
        super().setUp()
        self.kit_id = self.add_kit("Synthetic kit").body["kit_id"]
        designate_kit_sealable(kit_id=self.kit_id, sealable=True, **self.context(self.supervisor))
        self.publish_schedule("test-0600")
        self.published_version(
            [
                self.spec(
                    self.kit_item,
                    kit_id=self.kit_id,
                    kind="QUANTITY",
                    expected_quantity=2,
                    expiration_tracked=True,
                )
            ]
        )
        self.bind(reconcile=False)
        self.assertEqual(self.generate().failures, [])
        self.clock.set(self.at(hours=5))
        self.expires = START_DAY + timedelta(days=10)
        reseal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            marking="sample",
            inspected_attestation=True,
            written_attestation=True,
            observations=[
                {
                    "item_id": str(self.kit_item.pk),
                    "kit_id": self.kit_id,
                    "outcome": "PASSED",
                    "count": 2,
                    "expiration": self.expires.isoformat(),
                    "measurement": None,
                }
            ],
            **self.context(self.crew),
        )

    def set(self, **kwargs):
        return set_expiry_warnings(**kwargs, **self.context(self.admin))


class ExpiryWarningTests(SealedKitCase):
    def current(self, days=0):
        return warnings(str(self.org.pk), at=self.at(hours=6, days=days))

    def test_no_intervals_means_no_warnings(self):
        self.assertEqual(self.current(), [])

    def test_the_seal_and_its_recorded_item_are_warned(self):
        self.set(scope=DEFAULT, days=[30, 7])
        found = self.current()
        self.assertEqual([e["what"] for e in found], ["seal", "item"])
        self.assertEqual({e["expires_on"] for e in found}, {self.expires})
        self.assertEqual({(e["days_left"], e["interval"]) for e in found}, {(10, 30)})
        self.assertEqual(found[1]["item"], self.kit_item.label)
        self.assertEqual(found[0]["subject_id"], self.kit_id)

    def test_the_ambulance_override_replaces_the_default(self):
        # AC-54 (1), the Ambulance half: default 30 and 7, override 14.
        self.set(scope=DEFAULT, days=[30, 7])
        self.set(scope=VEHICLE_CHECKS, days=[14])
        self.assertEqual({e["interval"] for e in self.current()}, {14})
        self.assertEqual(self.current(days=-5), [])  # 15 days left: outside 14
        self.set(scope=VEHICLE_CHECKS, days=[5])
        self.assertEqual(self.current(), [])

    def test_from_the_day_after_only_the_item_is_shown_as_expired(self):
        # AEX-3: the seal is SEAL-8's to handle then; the item stays until a later date is read.
        self.set(scope=DEFAULT, days=[7])
        self.assertEqual({e["days_left"] for e in self.current(days=10)}, {0})
        self.assertEqual({e["expired"] for e in self.current(days=10)}, {False})
        (entry,) = self.current(days=11)
        self.assertEqual((entry["what"], entry["expired"], entry["days_left"]), ("item", True, -1))
        self.assertEqual((entry["kit_id"], entry["seal_id"]), (self.kit_id, None))
        self.assertEqual(entry["subject"], "Synthetic kit")

    def test_an_expired_item_is_shown_without_any_interval(self):
        self.assertEqual(self.current(days=10), [])
        self.assertEqual([e["expired"] for e in self.current(days=11)], [True])

    def test_an_item_whose_kit_left_the_vehicle_is_not_warned(self):
        self.deactivate(self.kit_id)
        self.assertEqual(self.current(days=11), [])

    def test_more_stock_than_one_pass_may_hold_is_refused_and_never_cut(self):
        # The checklist names the item for every kit, so the second kit is a second stock.
        self.add_kit("Synthetic second kit")
        self.assertEqual(len(self.current(days=11)), 1)
        with patch("cya.seals.expiry.MAX_STOCKS", 2):
            self.assertEqual(len(self.current(days=11)), 1)
        for bound in (1, 0):
            with (
                self.subTest(bound=bound),
                patch("cya.seals.expiry.MAX_STOCKS", bound),
                self.assertRaisesMessage(ValueError, "exceed their supported size"),
            ):
                self.current(days=11)

    def test_every_read_that_builds_the_stocks_stops_at_the_bound(self):
        with (
            patch("cya.seals.expiry.MAX_STOCKS", 40),
            patch("cya.seals.expiry.has_cutover", return_value=False),
            patch("cya.seals.expiry.KitInstanceDefinition.objects.filter") as of_kits,
            CaptureQueriesContext(connection) as queries,
        ):
            of_kits.return_value.values_list.return_value = [(self.kit_id, new_id())]
            _tracked_keys(str(self.org.pk), [str(self.vehicle.pk)], self.at(hours=6))
        limits = [
            (table, query["sql"].rstrip().endswith("LIMIT 41"))
            for query in queries
            for table in (
                "vehicle_item_requirement_version",
                "checklist_item_def",
                "kit_instance",
                "kit_definition_item",
            )
            if f"FROM `{table}`" in query["sql"].split("WHERE")[0]
        ]
        # The checklists are read twice: for loose items and for items in kits.
        self.assertEqual(
            sorted(limits),
            [
                ("checklist_item_def", True),
                ("checklist_item_def", True),
                ("kit_definition_item", True),
                ("kit_instance", True),
                ("vehicle_item_requirement_version", True),
            ],
        )

    def test_the_items_of_the_seals_are_read_to_twice_the_bound(self):
        with (
            patch("cya.seals.expiry.MAX_STOCKS", 40),
            CaptureQueriesContext(connection) as queries,
        ):
            self.current(days=1)
        read = [
            query["sql"]
            for query in queries
            if query["sql"].rstrip().endswith("LIMIT 81")
            and "FROM `seal_inspection_item`" in query["sql"]
        ]
        self.assertEqual(len(read), 1)

    def test_beyond_the_bound_home_and_the_notice_job_say_so(self):
        output, errors = StringIO(), StringIO()
        with patch("cya.seals.expiry.MAX_STOCKS", 0):
            section = home._guarded(
                "expiring", lambda: home.expiring(self.crew, self.at(hours=6, days=11))
            )
            call_command("notify_expiration_warnings", stdout=output, stderr=errors)
        self.assertIsInstance(section, home.Unavailable)
        self.assertIn(f"{self.org.pk}: expiration warnings unavailable", errors.getvalue())
        self.assertNotIn(str(self.org.pk), output.getvalue())
        self.assertFalse(NotificationOutbox.objects.filter(event_type=EVENT).exists())

    def test_an_item_is_not_warned_once_nothing_requires_it(self):
        self.published_version([self.spec(self.suction)])
        self.assertEqual(self.current(days=11), [])

    def test_one_notice_when_an_item_expires(self):
        # AEX-4: the seal's notices covered the item while the seal counted.
        report = notify_expiration_warnings(str(self.org.pk), now=self.at(hours=6, days=11))
        self.assertEqual(report.notified, 1)
        again = notify_expiration_warnings(str(self.org.pk), now=self.at(hours=6, days=12))
        self.assertEqual((again.notified, again.already), (0, 1))
        payload = NotificationOutbox.objects.filter(event_type=EVENT).first().payload
        self.assertEqual((payload["expired"], payload["item_id"]), (True, str(self.kit_item.pk)))
        self.assertNotIn(self.kit_item.label, str(payload))
        self.assertNotIn("interval_days", payload)

    def test_the_notice_of_a_loose_item_leaves_out_what_it_does_not_have(self):
        entry = {
            "what": "item",
            "vehicle_id": "v",
            "seal_id": None,
            "subject_kind": "place",
            "subject_id": None,
            "expires_on": date(2026, 6, 10),
            "interval": None,
            "item_id": "i",
            "expired": True,
        }
        self.assertEqual(
            rules.payload(_payload(entry)),
            {
                "vehicle_id": "v",
                "subject_kind": "place",
                "expires_on": "2026-06-10",
                "item_id": "i",
                "expired": True,
            },
        )

    def loose_items(self, count, since):
        return [
            {
                "what": "item",
                "vehicle_id": str(self.vehicle.pk),
                "seal_id": None,
                "subject_kind": "place",
                "subject_id": None,
                "kit_id": None,
                "item_requirement_id": None,
                "expires_on": date(2026, 6, 10),
                "interval": None,
                "item_id": f"synthetic-{n}",
                "expired": True,
                "since": since,
            }
            for n in range(count)
        ]

    def test_receipts_are_read_in_batches_and_only_as_far_as_the_limit(self):
        now = self.at(hours=6, days=11)
        entries = self.loose_items(5, now)

        def one_pass(limit):
            with (
                patch("cya.operations.expiry_notices.RECEIPT_BATCH", 2),
                patch("cya.operations.expiry_notices.warnings", return_value=entries),
                CaptureQueriesContext(connection) as queries,
            ):
                report = notify_expiration_warnings(str(self.org.pk), now=now, limit=limit)
            lookups = [q for q in queries if "`operation_id` IN (" in q["sql"]]
            return report.notified, report.already, len(lookups)

        # One is sent; the other in its batch is not looked up again.
        self.assertEqual(one_pass(1), (1, 0, 1))
        self.assertEqual(one_pass(2), (2, 1, 2))
        self.assertEqual(one_pass(50), (2, 3, 3))
        self.assertEqual(one_pass(50), (0, 5, 3))

    def test_no_receipt_lookup_names_more_than_one_batch(self):
        now = self.at(hours=6, days=11)
        entries = self.loose_items(2 * RECEIPT_BATCH + 1, now)
        with (
            patch("cya.operations.expiry_notices.warnings", return_value=entries),
            patch("cya.operations.expiry_notices._notify_one") as sent,
            CaptureQueriesContext(connection) as queries,
        ):
            sent.return_value.replayed = False
            report = notify_expiration_warnings(str(self.org.pk), now=now, limit=500)
        lookups = [q["sql"] for q in queries if "`operation_id` IN (" in q["sql"]]
        named = [
            sql.split("`operation_id` IN (")[1].split(")")[0].count(",") + 1 for sql in lookups
        ]
        self.assertEqual(named, [RECEIPT_BATCH, RECEIPT_BATCH, 1])
        self.assertEqual((report.notified, sent.call_count), (len(entries), len(entries)))

    def test_a_warning_changes_no_seal_obligation_or_readiness(self):
        # AEX-3, EXW-5, AC-54 (3).
        def picture(days):
            at = self.at(hours=6, days=days)
            seal = [
                (row["state"], row["seal_id"])
                for row in subjects(str(self.org.pk), str(self.vehicle.pk), at=at)
            ]
            states = sorted(
                (str(row.obligation.id), row.state)
                for row in get_vehicle_obligations_as_of(
                    str(self.vehicle.pk), at, organization_id=str(self.org.pk)
                )
            )
            return seal, states

        before = [picture(days) for days in (3, 10, 11)]
        self.set(scope=DEFAULT, days=[30, 7])
        self.assertTrue(self.current(days=3))
        self.assertEqual([picture(days) for days in (3, 10, 11)], before)
        self.assertEqual(before[1][0][0][0], "SEALED")  # usable on its expiration date
        self.assertEqual(before[2][0][0][0], "EXPIRED")  # SEAL-8, unchanged by any warning

    def test_warnings_work_without_inventory(self):
        # AEX-2, AC-54 (2).
        self.assertFalse(module_is_subscribed(INVENTORY))
        self.set(scope=DEFAULT, days=[30])
        self.assertTrue(self.current())

    def test_another_organizations_settings_and_seals_stay_apart(self):
        self.set(scope=DEFAULT, days=[30])
        other = Organization.objects.create(name="Synthetic other org", station_zone="UTC")
        self.assertEqual(warnings(str(other.pk), at=self.at(hours=6)), [])
        self.assertEqual(effective_days(str(other.pk), VEHICLE_CHECKS), [])

    def test_one_notice_per_seal_expiration_and_interval(self):
        self.set(scope=DEFAULT, days=[30, 7])
        first = notify_expiration_warnings(str(self.org.pk), now=self.at(hours=6))
        self.assertEqual(first.notified, 1)
        again = notify_expiration_warnings(str(self.org.pk), now=self.at(hours=7))
        self.assertEqual((again.notified, again.already), (0, 1))
        later = notify_expiration_warnings(str(self.org.pk), now=self.at(hours=6, days=4))
        self.assertEqual(later.notified, 1)  # 6 days left: the 7-day interval
        notices = NotificationOutbox.objects.filter(event_type=EVENT)
        self.assertTrue(notices.exists())
        recipients = set(notices.values_list("recipient_user_id", flat=True))
        self.assertIn(self.supervisor.pk, recipients)
        payload = notices.first().payload
        self.assertEqual(payload["expires_on"], self.expires.isoformat())
        self.assertNotIn(self.kit_item.label, str(payload))  # ids and dates only (NOT-4)

    def test_no_notice_for_an_interval_entered_while_the_module_was_off(self):
        # The seal existed and was inside 30 days before the module came back on day 2.
        self.set(scope=DEFAULT, days=[30])
        report = notify_expiration_warnings(
            str(self.org.pk), now=self.at(hours=6, days=1), not_before=self.at(hours=5, days=1)
        )
        self.assertEqual((report.notified, report.skipped), (0, 1))
        self.assertFalse(NotificationOutbox.objects.filter(event_type=EVENT).exists())

    def test_no_notice_for_an_interval_begun_at_midnight_before_a_same_day_return(self):
        # 9 days left from day 2: the 9-day interval began at station midnight on day 2, while
        # the module was off; it came back at 03:00 the same day. Comparing days would notify.
        self.set(scope=DEFAULT, days=[9])
        report = notify_expiration_warnings(
            str(self.org.pk), now=self.at(hours=6, days=1), not_before=self.at(hours=3, days=1)
        )
        self.assertEqual((report.notified, report.skipped), (0, 1))
        self.assertFalse(NotificationOutbox.objects.filter(event_type=EVENT).exists())

    def test_no_notice_for_a_seal_made_before_a_same_day_return(self):
        # Sealed at 05:00 on day 1, inside 30 days; the module came back at 05:30 that day.
        self.set(scope=DEFAULT, days=[30])
        report = notify_expiration_warnings(
            str(self.org.pk), now=self.at(hours=6), not_before=self.at(hours=5, minutes=30)
        )
        self.assertEqual((report.notified, report.skipped), (0, 1))

    def test_a_seal_made_after_the_module_came_back_gets_its_notice(self):
        # Sealed at 05:00 on day 1, after the module came back at 01:00: no time was missed.
        self.set(scope=DEFAULT, days=[30])
        report = notify_expiration_warnings(
            str(self.org.pk), now=self.at(hours=6), not_before=self.at(hours=1)
        )
        self.assertEqual((report.notified, report.skipped), (1, 0))

    def test_the_reader_costs_the_same_whatever_the_fleet_size(self):
        self.set(scope=DEFAULT, days=[30])

        def queries():
            with CaptureQueriesContext(connection) as captured:
                self.assertTrue(self.current())
            return len(captured)

        before = queries()
        for n in range(5):
            Vehicle.objects.create(organization=self.org, display_name=f"Synthetic extra {n}")
        self.assertEqual(queries(), before)

    def test_home_lists_what_is_expiring_soon(self):
        self.set(scope=DEFAULT, days=[30])
        section = home.expiring(self.crew, self.at(hours=6))
        self.assertEqual(section["total"], 2)
        self.assertEqual(section["rows"][0]["vehicle"], self.vehicle.display_name)
        self.assertTrue(section["rows"][0]["seal"])
