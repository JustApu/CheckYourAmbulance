"""One working draft, compare, restore and discard (SPEC 23.4.0 CHK-2a to CHK-2c, AC-81, issue #885)."""

import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.db import DatabaseError, connection, transaction
from django.test import override_settings
from django.utils import timezone

from cya.checklists.commands import (
    discard_template_draft,
    publish_template_version,
    restore_template_version,
    save_template_draft,
)
from cya.checklists.drafts import CHECKLISTS, restorable, restore_token, version_specs
from cya.checklists.models import (
    ChecklistDraftDiscard,
    ChecklistItemDef,
    ChecklistPublication,
    ChecklistVersion,
    Item,
)
from cya.checklists.validation import ChecklistValidationError
from cya.core.models import AuditEvent
from cya.kits import positions
from cya.kits.definitions import (
    KitDefinitionError,
    create_kit_definition,
    discard_kit_definition_draft,
    publish_kit_definition_version,
    restore_kit_definition_version,
    save_kit_definition_draft,
    set_kit_definition_active,
)
from cya.kits.drafts import KIT_DEFINITIONS
from cya.kits.drafts import restorable as kit_restorable
from cya.kits.models import KitDefinition, KitDefinitionDraftDiscard, KitDefinitionPublication
from cya.kits.tests.support import KitCase
from cya.kits.views import _definitions
from cya.operations import draft_pages
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

CHECKLIST_URL = "/administration/checklists/"
KIT_URL = "/administration/kit-definitions/"


class Checklists:
    """The commands of a vehicle checklist, under the names both kinds of test share."""

    history, error, discards = CHECKLISTS, ChecklistValidationError, ChecklistDraftDiscard
    publications = ChecklistPublication

    def make_owner(self):
        self.record_cutover()
        self.owner = self.vehicle_checklist()
        self.url = f"{CHECKLIST_URL}{self.owner.pk}/"

    def items(self, quantity=6, count=3):
        return [
            {**spec, "expected_quantity": quantity} if spec["kind"] == "QUANTITY" else spec
            for spec in self.own_items()
        ][:count]

    def save(self, items, **kw):
        return save_template_draft(
            template_id=str(self.owner.pk), items=items, **kw, **self.context()
        ).body["version_id"]

    def publish_it(self, version_id, effective_at=None):
        publish_template_version(version_id=version_id, effective_at=effective_at, **self.context())

    def discard(self, version_id, **context):
        return discard_template_draft(version_id=version_id, **{**self.context(), **context})

    def token(self, version):
        content = list(restorable(str(self.org.pk), self.owner, version))
        return restore_token(version, CHECKLISTS.base(self.owner), content)

    def restore(self, version_id, token=None, **context):
        version = ChecklistVersion.objects.get(pk=version_id)
        return restore_template_version(
            version_id=version_id,
            token=token or self.token(version),
            **{**self.context(), **context},
        )

    def content(self, version):
        return version_specs(version)


class KitDefinitions:
    history, error, discards = KIT_DEFINITIONS, KitDefinitionError, KitDefinitionDraftDiscard
    publications = KitDefinitionPublication

    def make_owner(self):
        body = create_kit_definition(key="jump-kit", label="Synthetic jump kit", **self.context())
        self.owner = KitDefinition.objects.get(pk=body.body["definition_id"])
        self.url = f"{KIT_URL}{self.owner.pk}/"

    def items(self, quantity=6, count=3):
        return [
            {
                "item_id": str(item.pk),
                "display_order": order,
                "kind": "QUANTITY",
                "expected_quantity": quantity if item == self.masks else 1,
                "allowed_outcomes": ["PASSED", "FAILED"],
            }
            for order, item in ((10, self.suction), (20, self.masks), (30, self.siren))
        ][:count]

    def save(self, items, **kw):
        return save_kit_definition_draft(
            definition_id=str(self.owner.pk), contents=items, **kw, **self.context()
        ).body["version_id"]

    def publish_it(self, version_id, effective_at=None):
        publish_kit_definition_version(
            version_id=version_id, effective_at=effective_at, **self.context()
        )

    def discard(self, version_id, **context):
        return discard_kit_definition_draft(version_id=version_id, **{**self.context(), **context})

    def token(self, version):
        content = list(kit_restorable(str(self.org.pk), version))
        return restore_token(version, KIT_DEFINITIONS.base(self.owner), content)

    def restore(self, version_id, token=None, **context):
        version = KIT_DEFINITIONS.versions.objects.get(pk=version_id)
        return restore_kit_definition_version(
            version_id=version_id,
            token=token or self.token(version),
            **{**self.context(), **context},
        )

    def content(self, version):
        from cya.kits.drafts import version_contents

        return version_contents(version)


class CommandRules:
    def setUp(self):
        super().setUp()
        self.make_owner()

    def start(self):
        found = self.history.start(self.owner)
        return str(found.pk) if found else None

    def version(self, pk):
        return self.history.versions.objects.get(pk=pk)

    def frozen(self):
        """Every revision's content and every publication, to compare before and after."""
        return (
            {str(v.pk): self.content(v) for v in self.history.of(self.owner)},
            sorted(map(str, self.publications.objects.values_list("pk", "effective_at"))),
        )

    def test_only_the_newest_save_is_the_working_draft_and_can_be_published(self):  # CHK-2a
        first, second = self.save(self.items(1)), self.save(self.items(2))
        self.assertEqual(str(self.history.working_draft(self.owner).pk), second)
        self.assertEqual(self.version(second).saved_by, self.admin)
        with self.assertRaisesMessage(self.error, "earlier save, not the working draft"):
            self.publish_it(first)
        with self.assertRaisesMessage(self.error, "earlier save, not the working draft"):
            self.discard(first)
        self.publish_it(second)
        self.assertIsNone(self.history.working_draft(self.owner))

    def test_discard_returns_to_the_scheduled_then_the_in_force_version(self):  # CHK-2c
        in_force = self.save(self.items(1))
        self.publish_it(in_force)
        draft = self.save(self.items(2))
        before = self.frozen()
        self.discard(draft)
        self.assertEqual(self.start(), in_force)
        self.assertEqual(self.frozen(), before)
        scheduled = self.save(self.items(3))
        self.publish_it(scheduled, timezone.now() + timedelta(days=2))
        self.discard(self.save(self.items(4)))
        self.assertEqual(self.start(), scheduled)
        row = self.discards.objects.order_by("recorded_at").first()
        self.assertEqual(row.actor_user, self.admin)

    def test_discard_with_nothing_published_leaves_an_empty_list(self):
        self.discard(self.save(self.items()))
        self.assertIsNone(self.start())
        self.assertEqual(self.history.base(self.owner), (1, None))
        self.save(self.items(), base_revision=1, base_version_id=None)
        self.assertEqual(self.history.newest(self.owner).revision, 2)

    def test_a_discarded_or_published_revision_is_neither_published_nor_discarded_again(self):
        draft = self.save(self.items())
        self.discard(draft)
        for command in (self.publish_it, self.discard):
            with self.assertRaisesMessage(self.error, "was discarded; restore it first"):
                command(draft)
        published = self.save(self.items())
        self.publish_it(published)
        with self.assertRaisesMessage(self.error, "a published version cannot be discarded"):
            self.discard(published)
        self.assertEqual(self.discards.objects.count(), 1)

    def test_restore_copies_a_draft_and_a_published_version_into_one_draft(self):  # CHK-2b
        published = self.save(self.items(1))
        self.publish_it(published)
        early, late = self.save(self.items(2, count=2)), self.save(self.items(3))
        self.discard(late)
        before = self.frozen()
        for source in (early, published, late):
            with self.subTest(source=source):
                made = self.restore(source).body["version_id"]
                self.assertEqual(self.start(), made)
                self.assertEqual(
                    self.content(self.version(made)), self.content(self.version(source))
                )
        contents, publications = self.frozen()
        self.assertEqual({pk: contents[pk] for pk in before[0]}, before[0])
        self.assertEqual(publications, before[1])
        with self.assertRaisesMessage(self.error, "is the working draft already"):
            self.restore(self.start())

    def test_a_stale_preview_edit_or_repeat_writes_nothing(self):
        first = self.save(self.items(1))
        second = self.save(self.items(2))
        token = self.token(self.version(first))
        self.save(self.items(3))
        with self.assertRaisesMessage(self.error, "changed since this preview"):
            self.restore(first, token=token)
        third = self.start()
        self.discard(third)
        # The newest revision number is unchanged, but the list the edit started from is gone.
        with self.assertRaisesMessage(self.error, "changed since this edit started"):
            self.save(self.items(4), base_revision=3, base_version_id=third)
        again = {"operation_id": str(uuid.uuid4())}
        token = self.token(self.version(second))
        made = self.restore(second, token=token, **again)
        self.assertEqual(self.restore(second, token=token, **again).body, made.body)
        self.assertEqual(self.history.newest(self.owner).revision, 4)

    def race(self, *calls):
        """Run the calls at once; how many were refused."""

        def run(call):
            try:
                call()
            except self.error:
                return 1
            finally:
                connection.close()
            return 0

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            return sum(pool.map(run, calls))

    def test_of_two_changes_at_once_only_one_is_written(self):
        first = self.save(self.items(1))
        draft = self.save(self.items(2))
        token = self.token(self.version(first))
        refused = self.race(
            lambda: self.discard(draft),
            lambda: self.save(self.items(3), base_revision=2, base_version_id=draft),
            lambda: self.restore(first, token=token),
        )
        self.assertEqual(refused, 2)
        added = self.history.of(self.owner).count() - 2
        self.assertEqual(added + self.discards.objects.count(), 1)

    def test_an_inactive_item_is_left_out_and_changes_the_preview(self):
        source = self.save(self.items())
        self.save(self.items(1))
        token = self.token(self.version(source))
        Item.objects.filter(pk=self.masks.pk).update(active=False)
        with self.assertRaisesMessage(self.error, "changed since this preview"):
            self.restore(source, token=token)
        made = self.restore(source).body["version_id"]
        kept = {row["item_id"] for row in self.content(self.version(made))}
        self.assertEqual(kept, {str(self.suction.pk), str(self.siren.pk)})
        Item.objects.filter(pk__in=kept).update(active=False)
        with self.assertRaisesMessage(self.error, "can be used any more"):
            self.restore(source)

    def test_the_database_keeps_discards_and_refuses_what_the_commands_refuse(self):
        first = self.save(self.items(1))
        draft = self.save(self.items(2))
        self.discard(draft)
        row = self.discards.objects.get()
        table = self.discards._meta.db_table
        for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET recorded_at=recorded_at"):
            with self.subTest(sql), self.assertRaisesMessage(DatabaseError, "append-only"):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql)
        values = {
            "organization_id": row.organization_id,
            "command": row.command,
            "recorded_at": row.recorded_at,
            "actor_user": row.actor_user,
            "actor_roles_at_time": row.actor_roles_at_time,
        }
        with self.assertRaisesMessage(DatabaseError, "only the newest revision"):
            with transaction.atomic():
                self.discards.objects.create(**values, **{f"{self.history.link}_id": first})
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.publications.objects.create(
                **values, effective_at=row.recorded_at, **{f"{self.history.link}_id": draft}
            )


class ChecklistDraftTests(Checklists, CommandRules, KitCase):
    def test_a_retired_position_is_restored_as_not_placed(self):  # CHK-2b
        source = self.save(self.items())
        self.save([self.items()[2]])
        row = self.own_row(self.cabinet, self.vehicles[0])
        positions.revise_position(
            vehicle_id=str(self.vehicles[0].pk),
            kind="COMPARTMENT",
            stable_slot_id=str(row.stable_slot_id),
            retired=True,
            **self.context(),
        )
        _specs, _placements, notes = restorable(str(self.org.pk), self.owner, self.version(source))
        self.assertEqual(
            {(n["label"], n["text"]) for n in draft_pages.note_rows(notes)},
            {
                (item.label, draft_pages.NOTE_TEXT["NOT_PLACED"])
                for item in (self.suction, self.masks)
            },
        )
        made = self.restore(source).body["version_id"]
        rows = ChecklistItemDef.objects.filter(checklist_version=made)
        self.assertEqual(rows.count(), 3)
        self.assertEqual(
            set(
                rows.filter(compartment__isnull=True, system__isnull=True).values_list(
                    "item_id", flat=True
                )
            ),
            {self.suction.pk, self.masks.pk, self.siren.pk},  # the siren had no place before
        )

    def test_an_inactive_kit_definition_is_left_out(self):
        kit = create_kit_definition(
            key="jump-kit", label="Synthetic jump kit", **self.context()
        ).body["definition_id"]
        source = self.save(self.items(), placements=[{"definition_id": kit, "display_order": 1}])
        self.save(self.items())
        set_kit_definition_active(definition_id=kit, active=False, **self.context())
        _specs, placements, notes = restorable(str(self.org.pk), self.owner, self.version(source))
        self.assertEqual((placements, notes), ([], [("KIT_LEFT_OUT", kit)]))
        self.restore(source)


class KitDefinitionDraftTests(KitDefinitions, CommandRules, KitCase):
    def test_the_kit_library_never_shows_a_discarded_draft_as_the_latest(self):  # CHK-2c
        def latest():
            (row,) = _definitions(str(self.org.pk))
            return row["latest_revision"]

        first = self.save(self.items(1))
        self.publish_it(first)
        second = self.save(self.items(2))
        self.assertEqual(latest(), 2)
        self.discard(second)
        self.assertEqual(latest(), 1)

    def test_an_inactive_definition_is_not_changed(self):
        first = self.save(self.items(1))
        second = self.save(self.items(2))
        set_kit_definition_active(definition_id=str(self.owner.pk), active=False, **self.context())
        for call in (lambda: self.restore(first), lambda: self.discard(second)):
            with self.assertRaisesMessage(KitDefinitionError, "is inactive"):
                call()


class PageRules:
    def setUp(self):
        super().setUp()
        self.make_owner()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client_, self.user = self.harness.sign_in("supervisor")

    def page(self, query=""):
        found = self.client_.get(self.url + query)
        self.assertEqual(found.status_code, 200)
        return found.content.decode()

    def post(self, page, **fields):
        names = ("csrfmiddlewaretoken", "token", "version_id", "operation_id")
        hidden = {
            name: match.group(1)
            for name in names
            if (match := re.search(rf'name="{name}" value="([^"]+)"', page))
        }
        return self.client_.post(self.url, {**hidden, **fields})

    def section(self, page, heading):
        start = page.index(f'id="{heading}"')
        return page[start : page.index("</section>", start)]

    def list_rows(self, page):
        return page.split('class="draft-rows"')[1].split("</ul>")[0].count("<li>")

    def test_a_long_list_is_shown_once_and_says_which_it_is(self):  # the owner's 29 items
        items = [
            {
                **self.items()[0],
                "item_id": str(
                    Item.objects.create(organization=self.org, label=f"Synthetic {n}").pk
                ),
                "display_order": n,
            }
            for n in range(29)
        ]
        self.publish_it(self.save(items))
        self.publish_it(self.save(items), timezone.now() + timedelta(days=2))
        self.save(items)
        page = self.page()
        self.assertEqual(page.count('class="draft-rows"'), 1)
        self.assertEqual(self.list_rows(page), 29)
        self.assertIn("29 items,", page)
        for text in (
            "Working draft</span> Revision 3",
            "based on revision 2 (scheduled)",
            f"by {self.admin.display_name}",
            "Scheduled: revision 2",
            "In force: revision 1",
            'aria-label="Edit Synthetic 7"',
            'aria-label="Remove Synthetic 7"',
            'data-pending-label="Removing Synthetic 7…"',  # the button itself has no text
        ):
            self.assertIn(text, page)
        for revision, state in ((1, "In force"), (2, "Scheduled")):
            page = self.page(f"?view={revision}")
            self.assertIn(f"{state}</span> Revision {revision}", page)
            self.assertEqual(self.list_rows(page), 29)
            self.assertNotIn('value="remove"', page)
            self.assertNotIn("Publish the draft", page)

    def test_compare_names_every_changed_field(self):
        self.save(self.items(6, count=2))
        changed = [dict(row) for row in self.items(4)[1:]]
        changed[0].update(
            instructions="Look twice.", expiration_tracked=True, allowed_outcomes=["PASSED"]
        )
        self.save(changed)
        found = self.section(self.page("?compare=1&with=2"), "compare-heading")
        for text in (
            f"Added: {self.siren.label}",
            f"Removed: {self.suction.label}",
            f"Changed: {self.masks.label}",
            "Quantity: 6 → 4",
            "→ Look twice.",
            "Expiration: not tracked → tracked",
            "→ passed",
        ):
            self.assertIn(text, found)
        back = self.section(self.page("?compare=2&with=1"), "compare-heading")
        self.assertIn(f"Added: {self.suction.label}", back)
        self.assertIn(
            "There is no difference",
            self.section(self.page("?compare=2&with=2"), "compare-heading"),
        )

    def test_restore_is_previewed_then_done(self):
        source = self.save(self.items(6))
        self.save(self.items(4, count=2))
        Item.objects.filter(pk=self.siren.pk).update(active=False)
        page = self.page("?restore=1")
        found = self.section(page, "restore-heading")
        self.assertIn(f"{self.siren.label}: left out", found)
        self.assertIn("Quantity: 4 → 6", found)
        self.assertEqual(self.history.newest(self.owner).revision, 2)
        done = self.post(found + page, stage="restore")
        self.assertEqual(done.status_code, 302)
        self.assertEqual(self.history.newest(self.owner).revision, 3)
        self.assertEqual(self.history.newest(self.owner).saved_by, self.user)
        stale = self.post(found + page, stage="restore", operation_id=str(uuid.uuid4()))
        self.assertContains(stale, "changed since this preview", status_code=400)
        self.assertEqual(self.history.newest(self.owner).revision, 3)
        self.assertNotEqual(self.start_id(), source)

    def start_id(self):
        return str(self.history.start(self.owner).pk)

    def test_discard_is_confirmed_and_shows_the_baseline(self):
        published = self.save(self.items(6))
        self.publish_it(published)
        self.save(self.items(4))
        page = self.page("?discard=1")
        found = self.section(page, "discard-heading")
        self.assertIn("then shows revision 1 (in force)", found)
        self.assertFalse(self.discards.objects.exists())
        done = self.post(found + page, stage="discard")
        self.assertEqual(done.status_code, 302)
        page = self.page()
        self.assertIn("In force</span> Revision 1", page)
        self.assertIn("A change starts one from this revision", page)
        self.assertIn("Discarded draft", page)
        self.assertEqual(self.start_id(), published)
        again = self.post(found + page, stage="discard", operation_id=str(uuid.uuid4()))
        self.assertContains(again, "was discarded; restore it first", status_code=400)

    def test_an_edit_after_a_discard_starts_from_the_baseline(self):
        self.publish_it(self.save(self.items(6)))
        draft = self.save(self.items(4))
        before = self.page()
        self.discard(draft)
        fields = {"stage": "remove", "item_id": str(self.suction.pk), "base_revision": "2"}
        stale = self.post(before, **fields, base_version=draft, operation_id=str(uuid.uuid4()))
        self.assertContains(stale, "changed since this edit started", status_code=400)
        done = self.post(
            self.page(), **fields, base_version=self.start_id(), operation_id=str(uuid.uuid4())
        )
        self.assertEqual(done.status_code, 302)
        rows = {r["item_id"]: r for r in self.content(self.history.newest(self.owner))}
        self.assertEqual(set(rows), {str(self.masks.pk), str(self.siren.pk)})
        self.assertEqual(rows[str(self.masks.pk)]["expected_quantity"], 6)

    def test_unknown_revisions_are_not_found(self):
        self.save(self.items())
        for query in ("?view=9", "?view=x", "?compare=1&with=9", "?compare=1", "?restore=9"):
            with self.subTest(query):
                self.assertEqual(self.client_.get(self.url + query).status_code, 404)

    def test_an_emt_and_a_supply_officer_are_refused(self):
        source = self.save(self.items(6))
        draft = self.save(self.items(4))
        for sub in ("crew", "officer"):
            client, user = self.harness.sign_in(sub)
            page = client.get("/")
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())
            self.assertIsNotNone(token)
            for stage, version in (("restore", source), ("discard", draft)):
                with self.subTest(role=sub, stage=stage):
                    self.assertEqual(client.get(f"{self.url}?{stage}=1").status_code, 403)
                    refused = client.post(
                        self.url,
                        {
                            "csrfmiddlewaretoken": token.group(1),
                            "stage": stage,
                            "version_id": version,
                            "operation_id": str(uuid.uuid4()),
                        },
                    )
                    self.assertEqual(refused.status_code, 403)
            self.assertTrue(AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists())
        self.assertEqual(self.start_id(), draft)


@override_settings(**real_collaborator_settings())
class ChecklistDraftPageTests(Checklists, PageRules, KitCase):
    pass


@override_settings(**real_collaborator_settings())
class KitDefinitionDraftPageTests(KitDefinitions, PageRules, KitCase):
    pass
