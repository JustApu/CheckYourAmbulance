"""An item's alternate names (SPEC 15.4.0 §4.9 LOC-3, §3.3, AUD-1; issue #203)."""

import re
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from cya.accounts.models import Organization
from cya.checklists import aliases
from cya.checklists.aliases import AliasError, change_item_alias, fold, names_in_force
from cya.checklists.models import Item, ItemAlias
from cya.checklists.tests.support import ChecklistCase, ids
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.tests.test_cross_organization_isolation import signed_in_client

TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class AliasCase(ChecklistCase):
    def change(self, name, action="ADD", item=None, actor=None, **extra):
        return change_item_alias(
            item_id=str((item or self.masks).pk),
            name=name,
            action=action,
            **{**self.context(actor), **extra},
        )

    def names(self, item=None):
        return names_in_force(str(self.org.pk), [(item or self.masks).pk]).get(
            str((item or self.masks).pk), []
        )

    def refused(self, code, *args, **kwargs):
        before = ItemAlias.objects.count()
        with self.assertRaises(AliasError) as caught:
            self.change(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(ItemAlias.objects.count(), before)
        return caught.exception


class FoldTests(ChecklistCase):
    def test_fold_ignores_case_accents_and_extra_space(self):
        self.assertEqual(fold("  Bäg-Valve   MASK "), "bag-valve mask")
        self.assertEqual(fold("Épinéphrine"), fold("EPINEPHRINE"))
        self.assertNotEqual(fold("BVM"), fold("BVN"))


class ItemAliasCommandTests(AliasCase):
    def test_an_administrator_adds_and_removes_names_and_history_is_kept(self):
        result = self.change("BVM")
        self.assertEqual(result.body["names"], ["BVM"])
        self.change("Ambu bag")
        self.assertEqual(self.names(), ["BVM", "Ambu bag"])
        self.change("bvm", "REMOVE")  # any case removes the stored spelling
        self.assertEqual(self.names(), ["Ambu bag"])
        rows = list(ItemAlias.objects.order_by("recorded_at").values_list("action", "name"))
        self.assertEqual(rows, [("ADD", "BVM"), ("ADD", "Ambu bag"), ("REMOVE", "BVM")])
        self.change("BVM")  # a removed name may be added again
        self.assertEqual(self.names(), ["Ambu bag", "BVM"])
        self.assertEqual(len(aliases.history(str(self.org.pk), self.masks.pk)), 4)

    def test_each_change_is_audited_with_the_actor_and_roles(self):
        self.change("BVM")
        row = ItemAlias.objects.get()
        receipt = CommandReceipt.objects.get(pk=row.command_id)
        self.assertEqual(receipt.command_type, "ITEM_ALIAS_CHANGE")
        self.assertEqual((row.actor_user_id, row.recorded_at), (self.admin.pk, receipt.recorded_at))
        self.assertIn("ADMINISTRATOR", row.actor_roles_at_time)
        event = AuditEvent.objects.get(action="ITEM_ALIAS_CHANGE", outcome="SUCCEEDED")
        self.assertEqual(event.new_snapshot["values"]["names"], ["BVM"])

    def test_names_are_cleaned_and_names_apply_to_the_item_only(self):
        self.change("  Ambu \t bag ")
        self.assertEqual(self.names(), ["Ambu bag"])
        self.assertEqual(self.names(self.suction), [])

    def test_the_rules_on_a_name(self):
        self.change("BVM")
        self.refused("DUPLICATE_NAME", "bvm")
        self.refused("SAME_AS_ITEM_NAME", "SYNTHETIC   MÄSKS")
        self.refused("INVALID_NAME", "x" * 61)
        self.refused("INVALID_NAME", "   ")
        self.refused("INVALID_NAME", "bad\u0007name")
        self.change("y" * 60)
        self.refused("UNKNOWN_NAME", "never added", "REMOVE")
        self.assertEqual(self.refused("MALFORMED_REQUEST", "BVM", "RENAME").status, 400)

    def test_an_item_has_at_most_ten_names(self):
        for number in range(10):
            self.change(f"Name {number}")
        error = self.refused("TOO_MANY_NAMES", "Eleventh")
        self.assertEqual(error.status, 422)
        self.change("Name 0", "REMOVE")
        self.change("Eleventh")
        self.assertEqual(len(self.names()), 10)

    def test_an_unknown_or_foreign_item_is_refused_alike(self):
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        foreign = Item.objects.create(organization=other, label="Synthetic foreign item")
        self.refused("UNKNOWN_ITEM", "BVM", item=foreign)
        with self.assertRaises(AliasError) as caught:
            change_item_alias(item_id=str(uuid4()), name="BVM", action="ADD", **self.context())
        self.assertEqual(caught.exception.code, "UNKNOWN_ITEM")

    def test_only_administrators_may_change_names_and_a_refusal_is_audited(self):
        supply = self.make_user("supply")
        self.grant(supply, "SUPPLY_OFFICER")
        for actor in (self.crew, self.supervisor, supply):
            with self.subTest(actor=actor.email), self.assertRaises(CommandDenied):
                self.change("BVM", actor=actor)
        self.assertEqual(ItemAlias.objects.count(), 0)
        self.assertEqual(
            AuditEvent.objects.filter(action="ITEM_ALIAS_CHANGE", outcome="DENIED").count(), 3
        )

    def test_a_repeated_operation_applies_once(self):
        fixed = ids()
        first = self.change("BVM", **fixed)
        again = self.change("BVM", **fixed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(ItemAlias.objects.count(), 1)


class ItemAliasDatabaseTests(AliasCase):
    def test_rows_are_append_only_and_need_a_matching_receipt(self):
        self.change("BVM")
        row = ItemAlias.objects.get()
        for statement in (
            "UPDATE item_alias SET name='Other' WHERE id=%s",
            "DELETE FROM item_alias WHERE id=%s",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(statement, [str(row.pk)])
        with self.assertRaises(DatabaseError), transaction.atomic():
            ItemAlias.objects.create(
                organization=self.org,
                item=self.masks,
                name="Forged",
                action="ADD",
                sequence=2,
                command_id=row.command_id,  # the receipt's instant does not match
                recorded_at=row.recorded_at + timedelta(seconds=1),
                actor_user=self.admin,
                actor_roles_at_time=["ADMINISTRATOR"],
            )
        self.assertEqual(ItemAlias.objects.count(), 1)

    def test_changes_at_the_same_instant_replay_in_the_order_they_were_made(self):
        # An ADD and then its REMOVE share one recorded_at, and the REMOVE's random id sorts
        # first: the order made (sequence) decides, not the instant and the id (#525 review).
        instant = timezone.now()
        ids = iter(["ffffffff-ffff-4fff-bfff-ffffffffffff", "00000000-0000-4000-8000-000000000000"])
        with (
            mock.patch("cya.core.audit_repository.timezone.now", return_value=instant),
            mock.patch.object(aliases, "new_id", side_effect=lambda: next(ids)),
        ):
            self.change("BVM")
            self.change("BVM", "REMOVE")
        rows = ItemAlias.objects.order_by("sequence")
        self.assertEqual(
            [(r.action, r.sequence, r.recorded_at) for r in rows],
            [("ADD", 1, instant), ("REMOVE", 2, instant)],
        )
        self.assertEqual(self.names(), [])
        history = aliases.history(str(self.org.pk), self.masks.pk)
        self.assertEqual([r.action for r in history], ["REMOVE", "ADD"])
        self.change("BVM")  # the next change takes the next place
        self.assertEqual(ItemAlias.objects.order_by("-sequence").first().sequence, 3)
        self.assertEqual(self.names(), ["BVM"])

    def test_two_changes_cannot_share_a_place_in_an_items_stream(self):
        self.change("BVM")
        self.change("Ambu bag")
        self.assertEqual(
            list(ItemAlias.objects.order_by("sequence").values_list("sequence", flat=True)), [1, 2]
        )
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("UPDATE item_alias SET sequence=0 WHERE sequence=1")  # also append-only
        row = ItemAlias.objects.get(sequence=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ItemAlias.objects.create(
                organization=self.org,
                item=self.masks,
                name="Third",
                action="ADD",
                sequence=2,  # already taken
                command_id=row.command_id,
                recorded_at=row.recorded_at,
                actor_user=self.admin,
                actor_roles_at_time=["ADMINISTRATOR"],
            )


class ItemAliasPageTests(AliasCase):
    def test_an_administrator_finds_an_item_and_adds_and_removes_a_name(self):
        admin = signed_in_client(self.admin)
        listing = admin.get(reverse("item-alternate-names"), {"q": "masks"})
        self.assertContains(listing, "Synthetic masks")
        self.assertNotContains(listing, "Synthetic suction")
        self.assertContains(admin.get(reverse("administration")), "Item alternate names")
        url = reverse("item-alternate-name-detail", args=[self.masks.pk])
        page = admin.get(url)
        token = TOKEN.search(page.content.decode()).group(1)

        def post(action, name):
            return admin.post(
                url,
                {
                    "csrfmiddlewaretoken": token,
                    "operation_id": str(uuid4()),
                    "action": action,
                    "name": name,
                },
            )

        added = post("ADD", "BVM")
        self.assertEqual(added["Location"], url + "?saved=ADD")
        shown = admin.get(added["Location"])
        self.assertContains(shown, "Alternate name added.")
        self.assertContains(shown, "Remove the alternate name BVM")
        self.assertContains(post("ADD", "bvm"), "already has that alternate name", status_code=409)
        self.assertEqual(post("REMOVE", "BVM")["Location"], url + "?saved=REMOVE")
        self.assertEqual(self.names(), [])
        self.assertContains(admin.get(url), "Removed")

    def test_other_roles_are_refused_the_pages(self):
        crew = signed_in_client(self.crew)
        self.assertEqual(crew.get(reverse("item-alternate-names")).status_code, 403)
        detail = reverse("item-alternate-name-detail", args=[self.masks.pk])
        self.assertEqual(crew.get(detail).status_code, 403)
        admin = signed_in_client(self.admin)
        missing = reverse("item-alternate-name-detail", args=[str(uuid4())])
        self.assertEqual(admin.get(missing).status_code, 404)
