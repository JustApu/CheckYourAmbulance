"""Starting and cancelling an agency's offboarding (SPEC 14.0.0 TEN-14, AC-44; issue #335, part A).

Part A: an offboarding agency is refused everywhere an ACTIVE agency is required. Read-only access
for its Administrators (part B), the warnings and the drop (part C) have their own tests.
"""

from datetime import timedelta

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.db import DatabaseError, connections, transaction
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone
from django.utils.html import escape

from cya.accounts.fields import new_id
from cya.live_updates import auth as live_auth
from cya.routing import domains, domains_views, offboarding, offboarding_views
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, Selection
from cya.routing.management.commands.for_agencies import selected_agencies
from cya.routing.middleware import SESSION_AGENCY_KEY, agency_for_session
from cya.routing.models import (
    OFFBOARDING_DAYS,
    Agency,
    AgencyDomain,
    AgencyDrop,
    AgencyDropConfirmed,
    AgencyOffboarding,
    AgencyOffboardingEnd,
    AppendOnly,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
)
from cya.routing.test_domains import make_admin, make_agency
from cya.routing.tests import RoutingAuditCleanup

REASON = "The agency's subscription ended on 2026-12-31."


class OffboardingCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()

    def start(self, agency=None, *, operation_id=None, reason=REASON, actor=None, now=None):
        return offboarding.start_offboarding(
            str((agency or self.agency).pk),
            actor_id=str((actor or self.admin).pk),
            operation_id=operation_id or new_id(),
            reason=reason,
            now=now,
        )

    def cancel(self, agency=None, *, operation_id=None, reason=REASON, actor=None):
        return offboarding.cancel_offboarding(
            str((agency or self.agency).pk),
            actor_id=str((actor or self.admin).pk),
            operation_id=operation_id or new_id(),
            reason=reason,
        )

    def state(self, agency=None):
        return Agency.objects.using(ROUTING_ALIAS).get(pk=(agency or self.agency).pk).state

    def events(self, action=None):
        rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).order_by("recorded_at", "id")
        return list(rows.filter(action=action) if action else rows)

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(offboarding.OffboardingRefused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.args[0], code)

    def audited(self, action, target_id, record, *, actor=None):
        """Save an offboarding record as the service does: its audit event and outbox copy first."""
        with transaction.atomic(using=ROUTING_ALIAS):
            self._record(action, target_id, record, actor)

    def _record(self, action, target_id, record, actor):
        record_change(
            operation_id=str(record.operation_id),
            actor=RoutingActor.system_admin(str((actor or self.admin).pk)),
            action=action,
            target=("agency_offboarding", str(target_id)),
            prior=None,
            new={},
            apply=lambda: record.save(using=ROUTING_ALIAS),
            agency=str(self.agency.pk),
        )

    def set_state_directly(self, state, agency=None):
        """As the schema owner, bypassing the service: only the trigger stands in the way."""
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "UPDATE routing_agency SET state = %s WHERE id = %s",
                [state, str((agency or self.agency).pk)],
            )


class StartTests(OffboardingCase):
    def test_starting_moves_an_active_agency_to_offboarding_for_90_days(self):
        now = timezone.now().replace(microsecond=0)
        row = self.start(now=now)
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        self.assertEqual(row.prior_state, Agency.ACTIVE)
        self.assertEqual(row.started_at, now)
        self.assertEqual(row.drop_due_at, now + timedelta(days=OFFBOARDING_DAYS))
        self.assertEqual(OFFBOARDING_DAYS, 90)
        self.assertEqual(row.reason, REASON)
        self.assertEqual(offboarding.open_offboarding(str(self.agency.pk)), row)

    def test_starting_is_recorded_with_an_outbox_copy_for_the_agency(self):
        row = self.start()
        (event,) = self.events(offboarding.START_ACTION)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual(event.agency_id, str(self.agency.pk))
        self.assertEqual((event.target_type, event.target_id), ("agency_offboarding", str(row.pk)))
        self.assertEqual(event.prior_snapshot["state"], Agency.ACTIVE)
        self.assertEqual(event.new_snapshot["state"], Agency.OFFBOARDING)
        self.assertEqual(event.new_snapshot["drop_due_at"], row.drop_due_at.isoformat())
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )

    def test_a_suspended_agency_can_start_and_returns_to_suspended_when_cancelled(self):
        agency = make_agency(Agency.SUSPENDED)
        self.assertEqual(self.start(agency).prior_state, Agency.SUSPENDED)
        self.assertEqual(self.state(agency), Agency.OFFBOARDING)
        self.cancel(agency)
        self.assertEqual(self.state(agency), Agency.SUSPENDED)

    def test_an_offboarding_or_closed_agency_cannot_start(self):
        self.start()
        self.refused("agency_not_startable", self.start)
        self.refused("agency_not_startable", self.start, make_agency(Agency.CLOSED))
        self.assertEqual(len(self.events(offboarding.START_ACTION)), 1)

    def test_an_inactive_administrator_cannot_start(self):
        self.refused("system_admin_actor_inactive", self.start, actor=make_admin(active=False))
        self.assertEqual(self.state(), Agency.ACTIVE)
        self.assertEqual(self.events(), [])

    def test_the_reason_must_be_10_to_500_characters(self):
        for reason in ("too short", "x" * 501, None, "          "):
            self.refused("invalid_reason", self.start, reason=reason)
        self.assertEqual(self.start(reason="  ten chars \n ok ").reason, "ten chars ok")

    def test_malformed_ids_are_refused(self):
        self.refused("invalid_operation", self.start, operation_id="not-a-uuid")
        self.refused(
            "invalid_operation",
            offboarding.start_offboarding,
            "AGENCY",
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            reason=REASON,
        )
        self.refused(
            "agency_not_found",
            offboarding.start_offboarding,
            new_id(),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            reason=REASON,
        )

    def test_a_retried_form_post_returns_the_first_start(self):
        operation_id = new_id()
        first = self.start(operation_id=operation_id)
        self.assertEqual(self.start(operation_id=operation_id), first)
        self.assertEqual(len(self.events(offboarding.START_ACTION)), 1)
        self.refused(
            "operation_id_conflict",
            self.start,
            operation_id=operation_id,
            reason="A different reason for the same form.",
        )


class CancelTests(OffboardingCase):
    def test_cancelling_restores_the_prior_state_and_is_recorded(self):
        started = self.start()
        end = self.cancel()
        self.assertEqual(self.state(), Agency.ACTIVE)
        self.assertEqual(end.offboarding, started)
        self.assertEqual(end.outcome, AgencyOffboardingEnd.CANCELLED)
        self.assertEqual(end.administrator_id, self.admin.pk)
        self.assertIsNone(offboarding.open_offboarding(str(self.agency.pk)))
        (event,) = self.events(offboarding.CANCEL_ACTION)
        self.assertEqual(event.target_id, str(started.pk))
        self.assertEqual(event.new_snapshot["state"], Agency.ACTIVE)
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )

    def test_only_an_offboarding_agency_can_be_cancelled(self):
        self.refused("agency_not_offboarding", self.cancel)
        self.start()
        self.cancel()
        self.refused("agency_not_offboarding", self.cancel)

    def test_a_retried_cancellation_returns_the_first_end(self):
        self.start()
        operation_id = new_id()
        first = self.cancel(operation_id=operation_id)
        self.assertEqual(self.cancel(operation_id=operation_id), first)
        self.assertEqual(len(self.events(offboarding.CANCEL_ACTION)), 1)

    def test_offboarding_can_start_again_after_a_cancellation(self):
        self.start()
        self.cancel()
        again = self.start()
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        self.assertEqual(offboarding.open_offboarding(str(self.agency.pk)), again)
        self.cancel()
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_an_inactive_administrator_cannot_cancel(self):
        self.start()
        self.refused("system_admin_actor_inactive", self.cancel, actor=make_admin(active=False))
        self.assertEqual(self.state(), Agency.OFFBOARDING)


class StateTriggerTests(OffboardingCase):
    """The routing_agency trigger of migration 0014, whoever updates the row."""

    def assert_trigger_refuses(self, state, agency=None):
        with self.assertRaises(DatabaseError):
            self.set_state_directly(state, agency)

    def test_entering_offboarding_needs_an_open_record(self):
        self.assert_trigger_refuses(Agency.OFFBOARDING)
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_leaving_offboarding_needs_a_cancellation(self):
        self.start()
        for state in (Agency.ACTIVE, Agency.SUSPENDED, Agency.CLOSED):
            self.assert_trigger_refuses(state)
        self.assertEqual(self.state(), Agency.OFFBOARDING)

    def test_a_cancellation_record_returns_the_agency_to_its_prior_state(self):
        self.start()
        end_id = new_id()
        offboarding_row = offboarding.open_offboarding(str(self.agency.pk))
        end = AgencyOffboardingEnd(
            id=end_id,
            offboarding=offboarding_row,
            outcome=AgencyOffboardingEnd.CANCELLED,
            administrator=self.admin,
            reason=REASON,
            ended_at=timezone.now(),
            operation_id=new_id(),
        )
        self.audited(offboarding.CANCEL_ACTION, offboarding_row.pk, end)
        # The cancellation's own trigger returned the agency to the start's prior state.
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_an_older_cancellation_does_not_let_a_newer_offboarding_end(self):
        self.start()
        self.cancel()
        self.start()
        self.assert_trigger_refuses(Agency.ACTIVE)

    def test_the_latest_of_two_offboardings_started_at_one_instant_is_the_greater_id(self):
        """Like the service, the trigger orders offboardings by started_at, then id."""
        at = timezone.now()

        def offboarding_row(row_id, prior_state):
            row = AgencyOffboarding(
                id=row_id,
                agency=self.agency,
                administrator=self.admin,
                prior_state=prior_state,
                reason=REASON,
                started_at=at,
                drop_due_at=at + timedelta(days=OFFBOARDING_DAYS),
                operation_id=new_id(),
            )
            self.audited(offboarding.START_ACTION, row.pk, row)  # its trigger moves the state
            return row

        def end_row(row, outcome):
            cancelled = outcome == AgencyOffboardingEnd.CANCELLED
            end = AgencyOffboardingEnd(
                id=new_id(),
                offboarding=row,
                outcome=outcome,
                administrator=self.admin if cancelled else None,
                reason=REASON if cancelled else "",
                ended_at=at,
                operation_id=new_id(),
            )
            if cancelled:
                self.audited(offboarding.CANCEL_ACTION, row.pk, end)
            else:
                end.save(using=ROUTING_ALIAS)

        earlier = offboarding_row("00000000-0000-7000-8000-000000000001", Agency.ACTIVE)
        end_row(earlier, AgencyOffboardingEnd.CANCELLED)
        self.assertEqual(self.state(), Agency.ACTIVE)
        latest = offboarding_row("ffffffff-ffff-7fff-bfff-ffffffffffff", Agency.ACTIVE)
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        # Part C: a DROPPED end needs a begun and confirmed drop.
        drop = AgencyDrop(
            offboarding=latest,
            database_name=self.agency.database_name,
            dropped_at=at,
            operation_id=new_id(),
        )
        drop.save(using=ROUTING_ALIAS)
        AgencyDropConfirmed(drop=drop, confirmed_at=at).save(using=ROUTING_ALIAS)
        end_row(latest, AgencyOffboardingEnd.DROPPED)
        # The latest offboarding (the greater id at the same instant) was not cancelled, so the
        # earlier cancellation does not let the agency leave OFFBOARDING.
        self.assert_trigger_refuses(Agency.ACTIVE)
        self.assertEqual(self.state(), Agency.OFFBOARDING)

    def unaudited_start(self):
        now = timezone.now()
        return AgencyOffboarding(
            agency=self.agency,
            administrator=self.admin,
            prior_state=Agency.ACTIVE,
            reason=REASON,
            started_at=now,
            drop_due_at=now + timedelta(days=OFFBOARDING_DAYS),
            operation_id=new_id(),
        )

    def test_a_start_record_without_its_audit_event_changes_nothing(self):
        """Inserting a record directly, past the service, is refused (Codex, PR #460)."""
        with self.assertRaises(DatabaseError):
            self.unaudited_start().save(using=ROUTING_ALIAS)
        self.assertEqual(self.state(), Agency.ACTIVE)
        self.assertFalse(AgencyOffboarding.objects.using(ROUTING_ALIAS).exists())

    def test_a_start_record_with_another_actions_event_changes_nothing(self):
        row = self.unaudited_start()
        with self.assertRaises(DatabaseError):
            self.audited(offboarding.CANCEL_ACTION, row.pk, row)
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_a_cancellation_record_without_its_audit_event_changes_nothing(self):
        self.start()
        record = offboarding.open_offboarding(str(self.agency.pk))
        with self.assertRaises(DatabaseError):
            AgencyOffboardingEnd(
                offboarding=record,
                outcome=AgencyOffboardingEnd.CANCELLED,
                administrator=self.admin,
                reason=REASON,
                ended_at=timezone.now(),
                operation_id=new_id(),
            ).save(using=ROUTING_ALIAS)
        self.assertEqual(self.state(), Agency.OFFBOARDING)

    def test_an_inactive_administrators_record_changes_nothing(self):
        inactive = make_admin()
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=inactive.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        row = self.unaudited_start()
        row.administrator = inactive
        with self.assertRaises(DatabaseError):
            self.audited(offboarding.START_ACTION, row.pk, row, actor=inactive)
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_a_closed_agency_never_changes_state(self):
        closed = make_agency(Agency.CLOSED)
        for state in (Agency.ACTIVE, Agency.SUSPENDED, Agency.OFFBOARDING):
            self.assert_trigger_refuses(state, closed)

    def test_other_moves_are_unchanged(self):
        self.set_state_directly(Agency.SUSPENDED)
        self.set_state_directly(Agency.ACTIVE)
        self.set_state_directly(Agency.CLOSED)
        self.assertEqual(self.state(), Agency.CLOSED)


class AppendOnlyTests(OffboardingCase):
    def test_records_are_append_only_in_the_model_and_the_database(self):
        row = self.start()
        end = self.cancel()
        for record in (row, end):
            with self.assertRaises(AppendOnly):
                record.save(using=ROUTING_ALIAS)
            with self.assertRaises(AppendOnly):
                record.delete()
        for table, record in (
            ("routing_agency_offboarding", row),
            ("routing_agency_offboarding_end", end),
        ):
            with self.assertRaises(DatabaseError), connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute(
                    f"UPDATE `{table}` SET reason = 'changed reason text' WHERE id = %s",
                    [str(record.pk)],
                )
            with self.assertRaises(DatabaseError), connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute(f"DELETE FROM `{table}` WHERE id = %s", [str(record.pk)])


class RefusedWhileOffboardingTests(OffboardingCase):
    """Outside its Administrators' read-only access (part B, cya.view_as.test_offboarding), an
    offboarding agency is refused wherever an active agency is required."""

    def test_a_session_naming_the_agency_is_selected_read_only_until_the_drop_is_due(self):
        session = SessionStore()
        session[SESSION_AGENCY_KEY] = str(self.agency.pk)
        selection, refused = agency_for_session(session)
        self.assertEqual((selection.offboarding_id, refused), (None, False))
        record = self.start()
        selection, refused = agency_for_session(session)
        self.assertEqual((selection.offboarding_id, refused), (str(record.pk), False))

    def test_a_session_naming_the_agency_is_refused_once_the_drop_is_due(self):
        session = SessionStore()
        session[SESSION_AGENCY_KEY] = str(self.agency.pk)
        self.start(now=timezone.now() - timedelta(days=OFFBOARDING_DAYS + 1))
        self.assertEqual(agency_for_session(session), (None, True))

    def test_sign_in_finds_no_agency_for_its_verified_domain(self):
        AgencyDomain.objects.using(ROUTING_ALIAS).create(
            id=new_id(),
            agency=self.agency,
            domain="offboarding.example.test",
            verification_token="t" * 43,
            verified_at=timezone.now(),
        )
        self.assertEqual(
            domains.verified_agency_for_domain("offboarding.example.test"), self.agency
        )
        self.start()
        self.assertIsNone(domains.verified_agency_for_domain("offboarding.example.test"))

    def test_recurring_jobs_skip_it_and_maintenance_includes_it(self):
        self.start()
        jobs = selected_agencies(None, True, False)
        maintenance = selected_agencies(None, True, True)
        self.assertNotIn(self.agency.pk, [row.pk for row in jobs])
        self.assertIn(self.agency.pk, [row.pk for row in maintenance])

    def test_open_live_update_sockets_close_at_their_next_recheck(self):
        selection = Selection(str(self.agency.pk), self.agency.database_name, routed=True)
        self.start()
        with live_auth._agency_work(selection) as open_:
            self.assertFalse(open_)


class ConsoleTests(OffboardingCase):
    def request(self, path, data=None):
        factory = RequestFactory()
        request = factory.get(path) if data is None else factory.post(path, data)
        request.cya_system_admin = self.admin
        return request

    def agency_page(self, query=""):
        path = f"/system-admin/agencies/{self.agency.pk}/{query}"
        response = domains_views.agency(self.request(path), str(self.agency.pk))
        return response.content.decode()

    def post(self, view, data):
        path = f"/system-admin/agencies/{self.agency.pk}/offboarding/"
        return view(self.request(path, data), str(self.agency.pk))

    def test_the_agencies_page_offers_start_then_cancel(self):
        body = self.agency_page()
        name = escape(self.agency.name)
        # The full name is in aria-label: a leading space inside a visually hidden span is dropped
        # from the accessible name ("Start offboardingof ...", heard in NVDA on #444).
        self.assertIn(f'aria-label="Start offboarding of {name}">Start offboarding</button>', body)
        self.assertNotIn("Cancel offboarding", body)
        self.start()
        body = self.agency_page()
        self.assertIn(
            f'aria-label="Cancel offboarding of {name}">Cancel offboarding</button>', body
        )
        self.assertIn("Offboarding since", body)

    def test_starting_and_cancelling_through_the_console(self):
        response = self.post(offboarding_views.start, {"operation_id": new_id(), "reason": REASON})
        self.assertEqual(
            (response.status_code, response["Location"]),
            (302, f"{domains_views.agency_url(self.agency.pk)}?saved=offboarding_started"),
        )
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        response = self.post(offboarding_views.cancel, {"operation_id": new_id(), "reason": REASON})
        self.assertEqual(
            (response.status_code, response["Location"]),
            (302, f"{domains_views.agency_url(self.agency.pk)}?saved=offboarding_cancelled"),
        )
        self.assertEqual(self.state(), Agency.ACTIVE)

    def test_the_page_confirms_a_start_and_a_cancel(self):
        for saved, text in (
            ("offboarding_started", "Offboarding started."),
            ("offboarding_cancelled", "Offboarding cancelled."),
        ):
            with self.subTest(saved=saved):
                body = self.agency_page(f"?saved={saved}")
                self.assertIn(text, body)

    def test_refusals_are_shown_on_the_page(self):
        response = self.post(offboarding_views.start, {"operation_id": new_id(), "reason": "no"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("Give a reason of 10 to 500 characters.", response.content.decode())
        response = self.post(offboarding_views.cancel, {"operation_id": new_id(), "reason": REASON})
        self.assertEqual(response.status_code, 409)
        self.assertIn("That agency is not offboarding.", response.content.decode())
        response = self.post(offboarding_views.start, {"operation_id": "x", "reason": REASON})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(AgencyOffboarding.objects.using(ROUTING_ALIAS).count(), 0)

    def test_only_post_is_accepted(self):
        path = f"/system-admin/agencies/{self.agency.pk}/offboarding/start/"
        response = offboarding_views.start(self.request(path), str(self.agency.pk))
        self.assertEqual(response.status_code, 405)
