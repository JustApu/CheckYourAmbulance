"""Recipient directory (SPEC 10.13 PROP-4, IAZ-2 directory; issue #612). Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import recipients
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import Recipient, RecipientEvent
from cya.inventory.recipient_views import recipient_detail, recipient_list
from cya.inventory.suppliers import name_key
from cya.inventory.tests.test_catalog import CatalogCase
from cya.routing.modules import INVENTORY, test_agency_modules

OUTSIDE = {
    "name": "Synthetic Outside Clinic",
    "kind": "ORGANIZATION",
    "external": True,
    "email": "desk@clinic.example.test",
    "phone": "555-0110",
    "address": "2 Example Road\nSample Town",
}
MEMBER = {"name": "Synthetic Volunteer", "kind": "PERSON", "external": False}


class RecipientCase(CatalogCase):
    def create(self, actor=None, user_id=None, confirm_similar=False, **overrides):
        return self.invoke(
            recipients.create_recipient,
            actor,
            values={**OUTSIDE, **overrides},
            user_id=user_id,
            confirm_similar=confirm_similar,
        ).body["recipient_id"]

    def member_values(self, **overrides):
        return {"email": "", "phone": "", "address": "", **MEMBER, **overrides}


class RecipientCommandTests(RecipientCase):
    def test_recipients_keep_complete_history_and_are_never_deleted(self):
        recipient_id = self.create()
        self.invoke(
            recipients.update_recipient,
            recipient_id=recipient_id,
            revision=1,
            values={**OUTSIDE, "phone": "555-0199"},
        )
        self.invoke(
            recipients.set_recipient_active, recipient_id=recipient_id, revision=2, active=False
        )

        row = Recipient.objects.get(pk=recipient_id)
        self.assertEqual((row.phone, row.active, row.revision), ("555-0199", False, 3))
        events = list(RecipientEvent.objects.filter(recipient=row).order_by("sequence"))
        self.assertEqual(
            [event.event_type for event in events], ["CREATED", "UPDATED", "DEACTIVATED"]
        )
        self.assertEqual(events[0].snapshot["address"], "2 Example Road\nSample Town")
        self.assertEqual(events[0].snapshot["kind"], "ORGANIZATION")
        self.assertIsNone(events[0].snapshot["user_id"])
        self.assertEqual(events[1].snapshot["phone"], "555-0199")
        self.assertEqual(events[0].command.command_type, "RECIPIENT_CREATE")
        audit = AuditEvent.objects.get(command=events[0].command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("RECIPIENT", recipient_id))

        with self.assertRaises(DatabaseError):
            RecipientEvent.objects.filter(pk=events[0].pk).update(event_type="UPDATED")
        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM recipient WHERE id=%s", [recipient_id])
        self.assertTrue(Recipient.objects.filter(pk=recipient_id).exists())
        # An inactive recipient can be made active again with its history intact.
        self.invoke(
            recipients.set_recipient_active, recipient_id=recipient_id, revision=3, active=True
        )
        self.assertEqual(RecipientEvent.objects.filter(recipient=row).count(), 4)

    def test_only_a_name_and_kind_are_required(self):
        recipient_id = self.create(name="  Minimal   Outside ", email="", phone="", address="")
        row = Recipient.objects.get(pk=recipient_id)
        self.assertEqual((row.name, row.email, row.email_key), ("Minimal Outside", "", None))
        # Without an email, any number of entries may have none.
        self.create(name="Another Outside", email="")

    def test_an_existing_user_gets_one_entry(self):
        crew_id = str(self.crew.pk)
        recipient_id = self.create(user_id=crew_id, **self.member_values(name="Crew Member"))
        self.assertEqual(str(Recipient.objects.get(pk=recipient_id).user_id), crew_id)
        self.assertEqual(
            self.refusal(
                recipients.create_recipient,
                values=self.member_values(name="Crew Again"),
                user_id=crew_id,
            ),
            "USER_HAS_RECIPIENT",
        )
        # Only an agency member person can be a user's entry.
        for kind, external in (("PERSON", True), ("ORGANIZATION", False)):
            with self.subTest(kind=kind, external=external):
                self.assertEqual(
                    self.refusal(
                        recipients.create_recipient,
                        values=self.member_values(name="Wrong", kind=kind, external=external),
                        user_id=str(self.supervisor.pk),
                    ),
                    "INVALID_RECIPIENT_KIND",
                )
        # A user of another agency, or an inactive user, is not found.
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other, email="stranger@example.test", display_name="Stranger"
        )
        User.objects.filter(pk=self.supervisor.pk).update(active=False)
        for user_id in (str(stranger.pk), str(self.supervisor.pk), str(uuid4())):
            with self.subTest(user_id=user_id):
                self.assertEqual(
                    self.refusal(
                        recipients.create_recipient,
                        values=self.member_values(name="Nobody"),
                        user_id=user_id,
                    ),
                    "USER_NOT_FOUND",
                )

    def test_a_non_user_entry_is_linked_once_and_stays_linked(self):
        recipient_id = self.create(**self.member_values())
        self.invoke(
            recipients.link_recipient_user,
            recipient_id=recipient_id,
            revision=1,
            user_id=str(self.crew.pk),
        )
        row = Recipient.objects.get(pk=recipient_id)
        self.assertEqual((row.user_id, row.revision), (self.crew.pk, 2))
        event = RecipientEvent.objects.get(recipient=row, event_type="LINKED")
        self.assertEqual(event.snapshot["user_id"], str(self.crew.pk))
        self.assertEqual(event.command.command_type, "RECIPIENT_LINK_USER")
        self.assertEqual(
            self.refusal(
                recipients.link_recipient_user,
                recipient_id=recipient_id,
                revision=2,
                user_id=str(self.supervisor.pk),
            ),
            "RECIPIENT_ALREADY_LINKED",
        )
        # The crew member now has an entry, so another cannot be linked to them.
        other = self.create(**self.member_values(name="Second Volunteer"))
        self.assertEqual(
            self.refusal(
                recipients.link_recipient_user,
                recipient_id=other,
                revision=1,
                user_id=str(self.crew.pk),
            ),
            "USER_HAS_RECIPIENT",
        )
        # Outside recipients are never linked to an account.
        outside = self.create(name="Outside Person", kind="PERSON", email="")
        self.assertEqual(
            self.refusal(
                recipients.link_recipient_user,
                recipient_id=outside,
                revision=1,
                user_id=str(self.supervisor.pk),
            ),
            "INVALID_RECIPIENT_KIND",
        )
        # A linked entry cannot be changed to an outside or organization entry.
        self.assertEqual(
            self.refusal(
                recipients.update_recipient,
                recipient_id=recipient_id,
                revision=2,
                values=self.member_values(external=True),
            ),
            "INVALID_RECIPIENT_KIND",
        )

    def test_the_database_keeps_a_link_and_one_entry_per_user(self):
        recipient_id = self.create(user_id=str(self.crew.pk), **self.member_values())
        for change in ({"user_id": self.supervisor.pk}, {"user_id": None}):
            with (
                self.subTest(change=change),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                Recipient.objects.filter(pk=recipient_id).update(**change)
        with transaction.atomic(), self.assertRaises(DatabaseError):
            Recipient.objects.create(
                organization=self.org,
                kind="PERSON",
                user=self.crew,
                name="Duplicate",
                name_key="duplicate",
            )
        # A user's entry must be a member person, and an email needs its key.
        for values in (
            {"kind": "ORGANIZATION", "user": self.supervisor},
            {"kind": "PERSON", "external": True, "user": self.supervisor},
            {"kind": "PERSON", "email": "x@example.test"},
            {"kind": "TEAM"},
        ):
            with (
                self.subTest(values=values),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                Recipient.objects.create(
                    organization=self.org, name="Direct", name_key="direct", **values
                )
        # A user of another agency cannot be linked directly.
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other, email="stranger@example.test", display_name="Stranger"
        )
        with transaction.atomic(), self.assertRaises(DatabaseError):
            Recipient.objects.create(
                organization=self.org,
                kind="PERSON",
                user=stranger,
                name="Stranger",
                name_key="stranger",
            )

    def test_an_email_already_in_the_directory_is_refused(self):
        first = self.create()
        self.assertEqual(
            self.refusal(
                recipients.create_recipient,
                values={**OUTSIDE, "name": "Other Clinic", "email": "DESK@Clinic.Example.Test"},
            ),
            "RECIPIENT_EMAIL_EXISTS",
        )
        second = self.create(name="Other Clinic", email="other@clinic.example.test")
        self.assertEqual(
            self.refusal(
                recipients.update_recipient,
                recipient_id=second,
                revision=1,
                values={**OUTSIDE, "name": "Other Clinic"},
            ),
            "RECIPIENT_EMAIL_EXISTS",
        )
        # Keeping one's own email is not a conflict.
        self.invoke(
            recipients.update_recipient,
            recipient_id=first,
            revision=1,
            values={**OUTSIDE, "phone": "555-0111"},
        )
        with transaction.atomic(), self.assertRaises(DatabaseError):
            Recipient.objects.create(
                organization=self.org,
                kind="PERSON",
                external=True,
                name="Direct",
                name_key="direct",
                email="desk@clinic.example.test",
                email_key="desk@clinic.example.test",
            )

    def test_a_likely_duplicate_name_is_flagged_until_confirmed(self):
        self.create()
        self.assertEqual(
            self.refusal(
                recipients.create_recipient,
                values={**OUTSIDE, "name": "synthetic  OUTSIDE clinic", "email": ""},
            ),
            "RECIPIENT_POSSIBLE_DUPLICATE",
        )
        self.assertEqual(Recipient.objects.count(), 1)
        self.create(name="synthetic  OUTSIDE clinic", email="", confirm_similar=True)
        self.assertCountEqual(
            [row.name for row in recipients.similar_recipients(self.org.pk, OUTSIDE["name"])],
            ["Synthetic Outside Clinic", "synthetic OUTSIDE clinic"],
        )
        # An inactive entry is still flagged.
        Recipient.objects.update(active=False)
        self.assertEqual(
            self.refusal(
                recipients.create_recipient,
                values={**OUTSIDE, "name": OUTSIDE["name"], "email": ""},
            ),
            "RECIPIENT_POSSIBLE_DUPLICATE",
        )

    def test_invalid_input_is_refused_with_a_reason(self):
        cases = {
            "INVALID_RECIPIENT_NAME": {"name": "   "},
            "INVALID_RECIPIENT_EMAIL": {"email": "not-an-email"},
            "INVALID_RECIPIENT_PHONE": {"phone": "5" * 41},
            "INVALID_RECIPIENT_ADDRESS": {"address": "a\x00b"},
            "INVALID_RECIPIENT_KIND": {"kind": "TEAM"},
        }
        for reason, change in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(
                    self.refusal(recipients.create_recipient, values={**OUTSIDE, **change}),
                    reason,
                )
        self.assertEqual(
            self.refusal(recipients.create_recipient, values={**OUTSIDE, "external": "yes"}),
            "INVALID_RECIPIENT_KIND",
        )
        self.assertEqual(
            self.refusal(recipients.create_recipient, values={**OUTSIDE, "notes": "HR record"}),
            "INVALID_RECIPIENT",
        )
        self.assertEqual(
            self.refusal(
                recipients.create_recipient, values={**OUTSIDE, "name": "Single\nline only"}
            ),
            "INVALID_RECIPIENT_NAME",
        )
        self.assertFalse(Recipient.objects.exists())

    def test_stale_revisions_and_empty_changes_are_refused(self):
        recipient_id = self.create()
        self.assertEqual(
            self.refusal(
                recipients.update_recipient,
                recipient_id=recipient_id,
                revision=1,
                values=OUTSIDE,
            ),
            "NO_CHANGE",
        )
        self.invoke(
            recipients.update_recipient,
            recipient_id=recipient_id,
            revision=1,
            values={**OUTSIDE, "phone": "555-0120"},
        )
        self.assertEqual(
            self.refusal(
                recipients.set_recipient_active,
                recipient_id=recipient_id,
                revision=1,
                active=False,
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                recipients.set_recipient_active,
                recipient_id=recipient_id,
                revision=2,
                active=True,
            ),
            "NO_CHANGE",
        )
        for revision, active in ((0, False), (True, False), (2, "no")):
            with self.subTest(revision=revision, active=active):
                reason = self.refusal(
                    recipients.set_recipient_active,
                    recipient_id=recipient_id,
                    revision=revision,
                    active=active,
                )
                self.assertIn(reason, {"INVALID_REVISION", "INVALID_ACTIVE_STATE"})

    def test_the_directory_needs_its_own_grant_at_the_agency_root(self):
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="RECIPIENT_CREATE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        # The catalog grant is a different permission and does not open the directory.
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="catalog",
                location_id=None,
                effect="ALLOW",
                **self.context(self.admin),
            )
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor)
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="directory",
                location_id=None,
                effect="ALLOW",
                **self.context(self.admin),
            )
        recipient_id = self.create(actor=self.supervisor)
        self.invoke(
            recipients.set_recipient_active,
            self.supervisor,
            recipient_id=recipient_id,
            revision=1,
            active=False,
        )

    def test_recipient_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()), self.assertRaises(CommandDenied):
            recipients.create_recipient(values=OUTSIDE, **self.context(self.admin))
        self.assertFalse(Recipient.objects.exists())

    def test_another_agencys_recipient_is_not_found_and_emails_are_per_agency(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Recipient.objects.create(
            organization=other,
            kind="ORGANIZATION",
            external=True,
            name=OUTSIDE["name"],
            name_key=name_key(OUTSIDE["name"]),
            email=OUTSIDE["email"],
            email_key=recipients.email_key(OUTSIDE["email"]),
        )
        # The same name and email in another agency neither conflict nor flag a duplicate.
        self.create()
        for command, extra in (
            (recipients.update_recipient, {"values": {**OUTSIDE, "phone": "1"}}),
            (recipients.set_recipient_active, {"active": False}),
            (recipients.link_recipient_user, {"user_id": str(self.crew.pk)}),
        ):
            with self.subTest(command=command.__name__):
                self.assertEqual(
                    self.refusal(command, recipient_id=str(foreign.pk), revision=1, **extra),
                    "RECIPIENT_NOT_FOUND",
                )
        self.assertFalse(RecipientEvent.objects.filter(recipient=foreign).exists())

    def test_concurrent_creates_with_one_email_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def create(actor):
            try:
                return self.create(actor=actor, name=f"Clinic {actor.pk}")
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        self.assertEqual(Recipient.objects.count(), 1)

    def test_concurrent_unconfirmed_adds_of_one_name_flag_the_later_one(self):
        # The name flag is not a database key (a confirmed duplicate is allowed), so it rests on
        # the agency row lock taken before the check: the later request sees the earlier row.
        self.grant(self.supervisor, "ADMINISTRATOR")
        names = {
            self.admin.pk: "Synthetic  Twin Clinic",
            self.supervisor.pk: "synthetic twin CLINIC",
        }

        def create(actor):
            try:
                return self.create(
                    actor=actor, name=names[actor.pk], email=f"twin-{actor.pk}@example.test"
                )
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        (refused,) = [result for result in results if not isinstance(result, str)]
        self.assertEqual(getattr(refused, "reason_code", None), "RECIPIENT_POSSIBLE_DUPLICATE")
        self.assertEqual(Recipient.objects.count(), 1)
        self.assertEqual(RecipientEvent.objects.count(), 1)

    def test_concurrent_entries_for_one_user_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        crew_id = str(self.crew.pk)
        unlinked = self.create(**self.member_values(name="Unlinked"))

        def add():
            try:
                return self.create(
                    actor=self.admin, user_id=crew_id, **self.member_values(name="Crew A")
                )
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        def link():
            try:
                return self.invoke(
                    recipients.link_recipient_user,
                    self.supervisor,
                    recipient_id=unlinked,
                    revision=1,
                    user_id=crew_id,
                )
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result() for future in (pool.submit(add), pool.submit(link))]
        self.assertEqual(sum(not isinstance(result, Exception) for result in results), 1)
        self.assertEqual(Recipient.objects.filter(user=self.crew).count(), 1)


class RecipientPageTests(RecipientCase):
    def call(self, view, user, method="get", data=None, path="/inventory/recipients/", **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def post_outside(self, user=None, **extra):
        data = {
            "action": "add",
            "name": OUTSIDE["name"],
            "kind": "external_organization",
            "email": OUTSIDE["email"],
            "phone": OUTSIDE["phone"],
            "address": OUTSIDE["address"],
            **extra,
        }
        return self.call(recipient_list, user or self.admin, "post", data)

    def test_list_add_edit_and_history(self):
        response = self.post_outside()
        recipient = Recipient.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"/inventory/recipients/{recipient.pk}/?saved=1")
        self.assertEqual((recipient.kind, recipient.external), ("ORGANIZATION", True))
        self.assertContains(
            self.post_outside(),
            "Another recipient already has that email address.",
            status_code=409,
        )
        listing = self.call(recipient_list, self.admin)
        self.assertContains(listing, OUTSIDE["name"])
        self.assertContains(listing, "Outside organization")
        path = f"/inventory/recipients/{recipient.pk}/"
        self.call(
            recipient_detail,
            self.admin,
            "post",
            {
                "action": "update",
                "revision": "1",
                "name": OUTSIDE["name"],
                "kind": "external_organization",
                "email": OUTSIDE["email"],
                "phone": "555-0130",
                "address": "",
            },
            path=path,
            recipient_id=str(recipient.pk),
        )
        self.call(
            recipient_detail,
            self.admin,
            "post",
            {"action": "set_active", "revision": "2", "active": "0"},
            path=path,
            recipient_id=str(recipient.pk),
        )
        self.assertNotContains(self.call(recipient_list, self.admin), OUTSIDE["name"])
        self.assertContains(
            self.call(recipient_list, self.admin, data={"inactive": "1", "q": "clinic.example"}),
            OUTSIDE["name"],
        )
        page = self.call(recipient_detail, self.admin, path=path, recipient_id=str(recipient.pk))
        self.assertContains(page, "Recipient made inactive")
        self.assertContains(page, "Make recipient active")
        self.assertContains(page, "<dd>555-0110</dd>", html=False)
        self.assertContains(page, "<dd>Outside organization</dd>", html=False)

    def test_a_likely_duplicate_is_shown_and_can_be_confirmed(self):
        self.post_outside()
        response = self.post_outside(email="", name="synthetic outside CLINIC")
        self.assertContains(response, "A recipient with this name is already", status_code=409)
        self.assertContains(response, "Recipients with the same name", status_code=409)
        self.assertContains(response, 'name="confirm_similar"', status_code=409)
        self.assertEqual(Recipient.objects.count(), 1)
        response = self.post_outside(email="", name="synthetic outside CLINIC", confirm_similar="1")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Recipient.objects.count(), 2)

    def test_adding_a_user_and_linking_one_later(self):
        users = self.call(recipient_list, self.admin)
        self.assertContains(users, self.crew.display_name)
        response = self.call(
            recipient_list, self.admin, "post", {"action": "add_user", "user_id": str(self.crew.pk)}
        )
        self.assertEqual(response.status_code, 302)
        entry = Recipient.objects.get(user=self.crew)
        self.assertEqual(
            (entry.name, entry.kind, entry.external), (self.crew.display_name, "PERSON", False)
        )
        self.assertContains(
            self.call(
                recipient_list,
                self.admin,
                "post",
                {"action": "add_user", "user_id": str(self.crew.pk)},
            ),
            "That user already has an entry in the directory.",
            status_code=409,
        )
        self.call(
            recipient_list,
            self.admin,
            "post",
            {"action": "add", "name": "Synthetic Member", "kind": "member"},
        )
        member = Recipient.objects.get(name="Synthetic Member")
        path = f"/inventory/recipients/{member.pk}/"
        page = self.call(recipient_detail, self.admin, path=path, recipient_id=str(member.pk))
        self.assertContains(page, "Link to a user account")
        self.assertNotContains(page, f'value="{self.crew.pk}"')
        response = self.call(
            recipient_detail,
            self.admin,
            "post",
            {"action": "link_user", "revision": "1", "user_id": str(self.supervisor.pk)},
            path=path,
            recipient_id=str(member.pk),
        )
        self.assertEqual(response.status_code, 302)
        page = self.call(recipient_detail, self.admin, path=path, recipient_id=str(member.pk))
        self.assertContains(page, "Linked to a user account")
        self.assertNotContains(page, "Link user account")
        self.assertContains(page, f"<dd>{self.supervisor.display_name}</dd>", html=False)

    def test_malformed_requests_are_bad_requests(self):
        self.post_outside()
        recipient = Recipient.objects.get()
        path = f"/inventory/recipients/{recipient.pk}/"
        for data in (
            {"action": "set_active", "revision": "1"},
            {"action": "set_active", "revision": "1", "active": "no"},
            {"action": "unknown", "revision": "1", "active": "0"},
            {"action": "link_user", "revision": "1", "user_id": "not-a-uuid"},
        ):
            with self.subTest(data=data):
                response = self.call(
                    recipient_detail,
                    self.admin,
                    "post",
                    data,
                    path=path,
                    recipient_id=str(recipient.pk),
                )
                self.assertEqual(response.status_code, 400)
        for data in ({"action": "unknown"}, {"action": "add_user", "user_id": "x"}):
            with self.subTest(data=data):
                self.assertEqual(
                    self.call(recipient_list, self.admin, "post", data).status_code, 400
                )
        recipient.refresh_from_db()
        self.assertEqual((recipient.active, recipient.revision), (True, 1))

    def test_pages_without_the_grant_are_denied_and_audited(self):
        self.assertEqual(self.call(recipient_list, self.crew).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_RECIPIENTS", outcome="DENIED", actor_user=self.crew
            ).exists()
        )

    def test_another_agencys_recipient_page_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Recipient.objects.create(
            organization=other, kind="ORGANIZATION", external=True, name="Other", name_key="other"
        )
        with self.assertRaises(Http404):
            self.call(
                recipient_detail,
                self.admin,
                path=f"/inventory/recipients/{foreign.pk}/",
                recipient_id=str(foreign.pk),
            )
