"""Emails about contracts (SPEC 19.0.0 MAL-1 to MAL-4, AC-62(3), AC-62(4); issue #813)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from django.db import DatabaseError, transaction
from django.utils import timezone

from cya.core.expiry_warnings import DEFAULT, EQUIPMENT_MAINTENANCE, set_expiry_warnings
from cya.maintenance import contract_alerts
from cya.maintenance.alerts import AlertReport, still_visible_many
from cya.maintenance.contracts import CoverChange, TermChange
from cya.maintenance.models import MaintenanceContractAlert, MaintenanceContractAlertEvent
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.tests.test_contracts import ContractCase
from cya.notifications.models import NotificationOutbox
from cya.routing.modules import VEHICLE_MAINTENANCE


def at(day):
    """An evening: the job's own clock is an argument, and is after what a test wrote that day."""
    return datetime(day.year, day.month, day.day, 18, tzinfo=UTC)


class ContractAlertTests(ContractCase):
    def setUp(self):
        super().setUp()
        set_expiry_warnings(scope=DEFAULT, days=[30, 7], **self.context())
        self.today = timezone.now().date()
        self.end_on = self.today + timedelta(days=60)
        self.term = TermChange(date(2025, 1, 1), self.end_on)

    def run_job(self, day, scope=VEHICLE_SCOPE, **values):
        report = AlertReport()
        contract_alerts.notify_contract_alerts(
            str(self.org.pk), scope, report, now=at(day), **values
        )
        self.assertEqual(report.errors, 0)
        return report

    def before(self, days):
        return self.end_on - timedelta(days=days)

    def told(self):
        return [
            (alert.recipient_user.display_name, alert.event.days)
            for alert in MaintenanceContractAlert.objects.select_related(
                "recipient_user", "event"
            ).order_by("event__recorded_at", "recipient_user__display_name")
        ]

    def test_each_interval_and_the_end_are_told_once_to_who_has_contracts(self):
        self.create(terms=(self.term,))
        self.assertEqual(self.run_job(self.before(31)).transitions, 0)
        people = ["Synthetic admin", "User both", "User nocosts", "User vehicles"]
        for day, days in ((30, 30), (29, None), (7, 7), (0, None), (-1, 0), (-2, None)):
            with self.subTest(day=day):
                report = self.run_job(self.before(day))
                self.assertEqual(report.notifications, 0 if days is None else len(people))
        self.assertEqual(sorted(self.told()), sorted((p, d) for p in people for d in (30, 7, 0)))
        rows = NotificationOutbox.objects.filter(source_event_type=contract_alerts.SOURCE)
        self.assertEqual(
            sorted({row.payload["state"] for row in rows}),
            ["expired", "expires within 30 days", "expires within 7 days"],
        )
        self.assertFalse(rows.exclude(channel="EMAIL", digest_due_at__isnull=False).exists())

    def test_a_person_with_both_modules_is_told_once_and_each_email_names_its_own(self):
        contract_id = self.create(
            terms=(TermChange(self.term.start_on, self.term.end_on, cost=Decimal("4321")),),
            cover=(CoverChange("vehicle", (str(self.medic1.pk), str(self.medic2.pk))),),
        )
        self.share(contract_id)
        self.run_job(self.before(30))
        self.run_job(self.before(30), ASSET_SCOPE)
        self.assertEqual(
            sorted(name for name, _days in self.told()),
            ["Synthetic admin", "User assets", "User both", "User nocosts", "User vehicles"],
        )
        emails = {
            row.recipient_user.display_name: row
            for row in NotificationOutbox.objects.filter(source_event_type=contract_alerts.SOURCE)
        }
        first = min(self.medic1.display_name, self.medic2.display_name)
        vehicle, asset = emails["User vehicles"], emails["User assets"]
        self.assertEqual(vehicle.payload["vehicle_name"], f"{first} and 1 more")
        self.assertEqual(asset.payload["asset_name"], "SYN-1 — Synthetic monitor")
        self.assertNotIn("monitor", str(vehicle.payload))
        self.assertNotIn(first, str(asset.payload))
        self.assertNotIn("4321", str(vehicle.payload) + str(asset.payload))

    def test_each_module_warns_by_its_own_days(self):
        set_expiry_warnings(scope=EQUIPMENT_MAINTENANCE, days=[50], **self.context())
        contract_id = self.create(terms=(self.term,))
        self.share(contract_id)
        self.assertEqual(self.run_job(self.before(50)).transitions, 0)
        self.assertEqual(self.run_job(self.before(50), ASSET_SCOPE).transitions, 1)

    def test_a_renewal_stops_the_warning_and_starts_a_new_cycle(self):
        contract_id = self.create(terms=(self.term,))
        self.run_job(self.before(30))
        renewed = self.end_on + timedelta(days=365)
        self.terms(contract_id, TermChange(self.end_on + timedelta(days=1), renewed))
        self.assertEqual(self.run_job(self.before(7)).transitions, 0)
        self.assertEqual(self.run_job(renewed - timedelta(days=7)).transitions, 1)

    def test_a_contract_that_had_expired_when_it_was_entered_is_not_told(self):
        self.create(terms=(TermChange(date(2025, 1, 1), self.today - timedelta(days=1)),))
        report = self.run_job(self.today)
        self.assertEqual((report.backdated, report.notifications), (1, 0))

    def test_what_happened_while_the_module_was_off_is_not_told(self):
        """AC-62(4)."""
        self.create(terms=(self.term,))
        resumed_at = at(self.before(20))
        report = self.run_job(self.before(19), resumed_at=resumed_at)
        self.assertEqual((report.baselined, report.notifications), (1, 0))
        report = self.run_job(self.before(7), resumed_at=resumed_at)
        self.assertEqual((report.baselined, report.transitions), (0, 1))

    def test_an_ended_contract_and_a_module_without_a_subject_say_nothing(self):
        self.end(self.create(terms=(self.term,)))
        moved = self.create(terms=(self.term,))
        self.share(moved)
        self.cover(moved, CoverChange("vehicle", remove=(str(self.medic1.pk),)))
        self.assertEqual(self.run_job(self.before(7)).transitions, 0)
        self.assertEqual(self.run_job(self.before(7), ASSET_SCOPE).transitions, 1)

    def test_a_held_email_is_checked_again_before_it_is_sent(self):
        """NOT-5: also once the person may no longer see it, or it is no longer so."""
        soon = self.today + timedelta(days=5)
        contract_id = self.create(terms=(TermChange(date(2025, 1, 1), soon),))
        self.run_job(self.today)

        def visible(user):
            row = NotificationOutbox.objects.get(
                source_event_type=contract_alerts.SOURCE, recipient_user=user
            )
            return still_visible_many([row], user)[row.pk]

        self.assertTrue(visible(self.vehicles_only))
        self.assertTrue(visible(self.both))
        self.set_groups(VEHICLE_MAINTENANCE, self.role_of["vehicles"], "view")
        self.assertFalse(visible(self.vehicles_only))
        self.terms(
            contract_id,
            TermChange(date(2025, 1, 1), soon + timedelta(days=90), number=1, revision=1),
        )
        self.assertFalse(visible(self.both))

    def test_the_database_refuses_an_event_no_job_wrote(self):
        self.create(terms=(self.term,))
        self.run_job(self.before(30))
        event = MaintenanceContractAlertEvent.objects.get()
        changes = (
            {"days": 3, "end_on": self.today},
            {"days": 3, "module": "equipment_maintenance"},
        )
        for changed in changes:
            event.pk, event._state.adding = None, True
            event.id = str(contract_alerts.uuid5(contract_alerts.NAMESPACE_URL, str(changed)))
            for name, value in changed.items():
                setattr(event, name, value)
            with self.subTest(changed), self.assertRaises(DatabaseError), transaction.atomic():
                event.save(force_insert=True)
        with self.assertRaises(DatabaseError), transaction.atomic():
            MaintenanceContractAlertEvent.objects.update(days=1)
