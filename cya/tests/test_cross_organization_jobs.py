"""The scheduled jobs that process every organization keep each one's work inside it (issue #333).

`deliver_notifications`, `notify_check_due`, `notify_expiration_warnings`, `notify_overdue`,
`close_inactive_sessions` and `select_kit_audits` run from timers over every active organization.
Each test builds the job's own fixture for agency A, adds a second agency B whose one user holds
every role (so B's user would be a recipient if a job chose people across organizations), runs
the real management command, and checks that:
- the job did its work for A (the test is not vacuous);
- no notice, email or other row of A's work reaches B's user or B's relay;
- B's rows are unchanged when B has nothing due.
"""

from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from cya.accounts.models import User
from cya.checklists.tests.support import ids
from cya.core.audit_commands import Plan
from cya.deficiencies.commands import set_deadline
from cya.deficiencies.tests.test_notices import NoticeCase
from cya.inspections.tests.test_session_deadline import DeadlineCase
from cya.notifications import commands as notification_commands
from cya.notifications.commands import configure_mail_relay
from cya.notifications.enqueue import enqueue
from cya.notifications.models import NotificationOutbox
from cya.notifications.tests.support import NotificationCase
from cya.notifications.tests.test_mail_relay import KEY, STUB, StubTransport, settings_for
from cya.obligations.models import Obligation
from cya.operations.tests.test_vehicle_assignment import AssignmentCase
from cya.seals.models import KitAuditSelection
from cya.seals.tests.test_audit_selection import SelectionCase
from cya.seals.tests.test_expiry import SealedKitCase
from cya.testing.agency_case import other_agency
from cya.tests.test_cross_organization_isolation import organization_rows


def run(command):
    out = StringIO()
    call_command(command, stdout=out, stderr=StringIO())
    return out.getvalue()


class TwoAgencies:
    """Adds agency B to a job's own fixture, and the checks every job test shares."""

    def add_other_agency(self):
        self.other_org, self.other_user = other_agency()
        from cya.routing.modules import VEHICLE_CHECKS, test_agency_modules

        self.enterContext(test_agency_modules({VEHICLE_CHECKS}, agency_id=str(self.other_org.pk)))
        self.other_before = organization_rows(self.other_org.pk)

    def assert_every_notice_stays_in_its_organization(self):
        notices = list(
            NotificationOutbox.objects.values_list("organization_id", "recipient_user_id")
        )
        self.assertTrue(notices, "the job produced notices (the check is not vacuous)")
        homes = dict(
            User.objects.filter(pk__in={r for _o, r in notices}).values_list(
                "pk", "organization_id"
            )
        )
        self.assertEqual([(o, r) for o, r in notices if homes[r] != o], [])
        self.assertFalse(
            NotificationOutbox.objects.filter(
                organization_id=self.org.pk, recipient_user_id=self.other_user.pk
            ).exists(),
            "B's user received none of A's notices",
        )

    def assert_other_agency_unchanged(self):
        self.assertEqual(organization_rows(self.other_org.pk), self.other_before)


class CheckDueAcrossAgenciesTests(TwoAgencies, AssignmentCase):
    def test_check_due_notices_go_only_to_the_vehicles_own_crew(self):
        self.clock.set(self.at(hours=-1))
        self.published_version()
        self.publish_schedule("test-0600")
        self.bind(vehicle=self.a)
        self.generate()
        first = Obligation.objects.filter(vehicle=self.a).order_by("due_at").first()
        self.assign(self.crew, self.a, hours=8)
        self.add_other_agency()
        self.clock.set(first.early_at + timedelta(minutes=5))
        output = run("notify_check_due")
        self.assertIn(f"{self.org.pk}: notified=1", output)
        self.assertIn(f"{self.other_org.pk}: notified=0", output)
        told = set(
            NotificationOutbox.objects.filter(event_type="vehicle.check_due").values_list(
                "recipient_user_id", flat=True
            )
        )
        self.assertEqual(told, {self.crew.pk})
        self.assert_every_notice_stays_in_its_organization()
        self.assert_other_agency_unchanged()


class ExpiryWarningsAcrossAgenciesTests(TwoAgencies, SealedKitCase):
    def test_expiration_warnings_go_only_to_this_agencys_people(self):
        self.set(scope="DEFAULT", days=[30])
        self.add_other_agency()
        output = run("notify_expiration_warnings")
        self.assertIn(f"{self.org.pk}: notified=1", output)
        self.assertIn(f"{self.other_org.pk}: notified=0", output)
        self.assert_every_notice_stays_in_its_organization()
        self.assert_other_agency_unchanged()


class OverdueAcrossAgenciesTests(TwoAgencies, NoticeCase):
    def test_overdue_notices_go_only_to_this_agencys_assignee_and_supervisors(self):
        self.assign(self.fixer)
        set_deadline(deadline=timezone.now() + timedelta(hours=1), **self.args())
        self.add_other_agency()
        later = timezone.now() + timedelta(hours=2)
        with mock.patch("django.utils.timezone.now", return_value=later):
            output = run("notify_overdue")
        self.assertIn(f"{self.org.pk}: notified=1", output)
        self.assertIn(f"{self.other_org.pk}: notified=0", output)
        told = set(
            NotificationOutbox.objects.filter(event_type="deficiency.deadline_overdue").values_list(
                "recipient_user_id", flat=True
            )
        )
        # B's user is a Supervisor of B; the job's supervisors are A's only.
        self.assertEqual(told, {self.fixer.pk, self.supervisor.pk})
        self.assert_every_notice_stays_in_its_organization()
        self.assert_other_agency_unchanged()


class SessionCloseAcrossAgenciesTests(TwoAgencies, DeadlineCase):
    def test_closing_inactive_sessions_touches_only_their_own_organization(self):
        self.add_other_agency()
        self.advance(hours=6, minutes=1)
        output = run("close_inactive_sessions")
        self.assertIn("closed=1", output)
        self.assertEqual(self.session().organization_id, self.org.pk)
        self.assertEqual(self.events()[-1].event_type, "AUTO_INCOMPLETE")
        self.assert_other_agency_unchanged()


@override_settings(
    CYA_MAIL_RELAY_KEY=KEY, CYA_MAIL_RELAY_TRANSPORT=STUB, CYA_NOTIFICATION_SENDER=""
)
class DeliveryAcrossAgenciesTests(TwoAgencies, NotificationCase):
    def emit_for_other_agency(self):
        """One email notice for B's own user, enqueued by a command in B's organization."""

        def build(current):
            def apply(receipt, current_actor):
                enqueue(
                    receipt,
                    source_event_type="TEST_EVENT",
                    source_event_id=str(uuid4()),
                    event_type="vehicle.status_changed",
                    template_key="test.template",
                    payload={"title": "Synthetic update", "vehicle": "Synthetic 2"},
                    deep_link="/status/vehicles/synthetic/",
                    user_ids=[str(self.other_user.pk)],
                )

            return Plan(response_body={"code": "SAVED"}, apply=apply)

        notification_commands._execute(
            command_type="NOTIFICATION_TEST_EMIT",
            request={"source": "other-agency"},
            build=build,
            organization_id=str(self.other_org.pk),
            actor_id=str(self.other_user.pk),
            **ids(),
        )

    def test_each_agencys_email_goes_through_its_own_relay_to_its_own_people(self):
        StubTransport.sent, StubTransport.fail = [], None
        self.emit(user_ids=[str(self.crew.pk)])
        configure_mail_relay(**settings_for(host="relay-a.example.test"), **self.context())
        self.add_other_agency()
        configure_mail_relay(
            **settings_for(host="relay-b.example.test"),
            organization_id=str(self.other_org.pk),
            actor_id=str(self.other_user.pk),
            **ids(),
        )
        self.emit_for_other_agency()
        output = run("deliver_notifications")
        self.assertIn(f"{self.org.pk}: sent=1", output)
        self.assertIn(f"{self.other_org.pk}: sent=1", output)
        sent = sorted((m["host"], tuple(m["to"])) for m in StubTransport.sent)
        self.assertEqual(
            sent,
            [
                ("relay-a.example.test", (self.crew.email,)),
                ("relay-b.example.test", (self.other_user.email,)),
            ],
        )
        self.assert_every_notice_stays_in_its_organization()


class KitAuditsAcrossAgenciesTests(TwoAgencies, SelectionCase):
    def test_audit_selection_stays_in_each_agency(self):
        # Issue #608: the hourly select_kit_audits job runs over every active organization.
        kit_id = self.sealed_kit("Selected", days_ago=40)
        self.program()
        self.add_other_agency()
        output = run("select_kit_audits")
        self.assertIn(f"{self.org.pk}: selected=1 requested=1", output)
        self.assertIn(f"{self.other_org.pk}: selected=0 requested=0", output)
        selection = KitAuditSelection.objects.get()
        self.assertEqual(selection.organization_id, self.org.pk)
        self.assertEqual([c["id"] for c in selection.candidates], [kit_id])
        self.assert_every_notice_stays_in_its_organization()
        self.assert_other_agency_unchanged()
