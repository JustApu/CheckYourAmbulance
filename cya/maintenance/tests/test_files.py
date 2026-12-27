"""Photos and documents of maintenance work (SPEC 19.0.0 PHO-11, AC-60(5), §17.10; issue #809)."""

import hashlib
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.test import override_settings

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies.photo_lifecycle import archive_pending_photos
from cya.deficiencies.photo_processing import PhotoScanUnavailable
from cya.deficiencies.photo_purge import (
    _outbox_owner,
    apply_photo_purges_before_restore_release,
)
from cya.deficiencies.photo_purge_spool import write_record
from cya.deficiencies.photo_store import write_file
from cya.deficiencies.stored_file_owners import (
    registered_restore_jobs,
    registered_retention_jobs,
)
from cya.maintenance import files, work
from cya.maintenance.access import module_groups
from cya.maintenance.models import (
    MAX_FILES,
    MaintenanceFile,
    MaintenanceFileEvent,
    MaintenanceWorkDraft,
)
from cya.maintenance.tests.test_readings import day
from cya.maintenance.tests.test_work import WorkCase
from cya.maintenance.tests.test_work_pages import WorkPageCase
from cya.maintenance.work import WorkRefused
from cya.routing.modules import VEHICLE_MAINTENANCE, test_agency_modules
from cya.routing.schema import FENCE_MANUAL
from cya.stored_files.models import PhotoPurgeOutbox, StoredFile, StoredFileEvent
from cya.testing.agency_case import ids
from cya.testing.role_http import real_collaborator_settings

JPEG = b"\xff\xd8\xffsynthetic processed photo\xff\xd9"
PDF = b"%PDF-1.7\nsynthetic invoice\n%%EOF\n"


class FileStore:
    """A private file store, with the scanner and the photo decoder stubbed."""

    def setUp(self):
        super().setUp()
        roots = {}
        for name in ("STORE", "PURGE_SPOOL", "RESTORE_STATE"):
            folder = tempfile.TemporaryDirectory(prefix="cya-maintenance-files-")
            self.addCleanup(folder.cleanup)
            roots[f"CYA_PHOTO_{name}_ROOT"] = folder.name
        self.store_root = roots["CYA_PHOTO_STORE_ROOT"]
        self.spool_root = roots["CYA_PHOTO_PURGE_SPOOL_ROOT"]
        settings = override_settings(
            CYA_CLAMD_SOCKET="clamd",
            CYA_PHOTO_DECODE_SOCKET="decoder",
            CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
            **roots,
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.org_id = str(self.org.pk)
        for name, target, value in (
            ("decode", "cya.deficiencies.record_uploads.process_upload", (JPEG, 640, 480)),
            ("scan", "cya.deficiencies.photo_scan.scan_upload", None),
            ("archive", "cya.deficiencies.photo_lifecycle.archive_file", None),
        ):
            patcher = mock.patch(target, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def uploaded(self, *, kind="PDF", invoice=False, **owner):
        """What a page gives add_file() once it has written the content to the store."""
        content = PDF if kind == "PDF" else JPEG
        stored_file_id = str(uuid4())
        content_hash, size = write_file(
            self.store_root, self.org.pk, stored_file_id, content, kind=kind
        )
        return {
            "stored_file_id": stored_file_id,
            "kind": kind,
            "original_sha256": hashlib.sha256(content).hexdigest(),
            "content_hash": content_hash,
            "size_bytes": size,
            "invoice": invoice,
            **({} if kind == "PDF" else {"width": 640, "height": 480}),
            **owner,
        }

    def attach(self, actor=None, **values):
        return self.do(files.add_file, actor=actor, **self.uploaded(**values))["file_id"]

    def drafted(self):
        return self.do(
            work.save_draft, vehicle_id=str(self.medic1.pk), text=work.WorkText("REPAIR")
        )["draft_id"]

    def remove(self, file_id, actor=None, reason="Wrong vehicle"):
        self.do(files.remove_file, actor=actor, file_id=file_id, reason=reason)

    def purge(self, file_id, actor=None, reason="Shows a patient"):
        actor = actor or self.admin
        self.do(files.purge_file, actor=actor, file_id=file_id, reason=reason)

    def mark(self, file_id, invoice, actor=None):
        self.do(files.mark_file, actor=actor, file_id=file_id, invoice=invoice)

    def state(self, file_id):
        return files.file_state(self.org_id, file_id)

    def stored(self):
        return sorted(path.name for path in Path(self.store_root).rglob("*") if path.is_file())


class FileCase(FileStore, WorkCase):
    def fails(self, code, call, *args, **values):
        before = CommandReceipt.objects.count(), StoredFile.objects.count()
        with self.assertRaises(WorkRefused) as caught:
            call(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual((CommandReceipt.objects.count(), StoredFile.objects.count()), before)

    def denied(self, call, *args, **values):
        with self.assertRaises(CommandDenied):
            call(*args, **values)

    def posted_draft(self, draft_id):
        return self.post(
            draft_id=draft_id,
            expected_revision=MaintenanceWorkDraft.objects.get(pk=draft_id).revision,
        )["work_id"]


class CommandTests(FileCase):
    def test_work_has_its_own_files_and_those_of_its_draft(self):
        draft_id = self.drafted()
        first = self.attach(draft_id=draft_id)
        self.assertEqual(len(files.file_states(self.org_id, draft_id=draft_id)), 1)
        work_id = self.posted_draft(draft_id)
        second = self.attach(work_id=work_id, kind="JPEG")
        self.assertEqual(
            [
                (str(state.row.pk), state.row.sequence)
                for state in files.file_states(self.org_id, work_id=work_id)
            ],
            [(first, 1), (second, 2)],
        )
        self.fails("DRAFT_CLOSED", self.attach, draft_id=draft_id)
        self.void(work_id)
        self.fails("WORK_VOIDED", self.attach, work_id=work_id)
        self.fails("WORK_NOT_FOUND", self.attach, work_id=str(uuid4()))
        self.fails("DRAFT_NOT_FOUND", self.attach, draft_id=str(uuid4()))
        for owner in ({}, {"draft_id": draft_id, "work_id": work_id}):
            self.fails("INVALID_REQUEST", self.attach, **owner)

    def test_ten_files_are_counted_together_without_removed_ones(self):
        draft_id = self.drafted()
        ids = [self.attach(draft_id=draft_id) for _ in range(6)]
        work_id = self.posted_draft(draft_id)
        for _ in range(MAX_FILES - 6):
            self.attach(work_id=work_id)
        self.fails("FILE_LIMIT_REACHED", self.attach, work_id=work_id)
        self.remove(ids[0])
        added = self.attach(work_id=work_id)
        self.assertEqual(self.state(added).row.sequence, MAX_FILES + 1)

    def test_only_a_recorder_adds_and_only_costs_see_an_invoice(self):
        work_id = self.post()["work_id"]
        self.denied(self.attach, self.crew, work_id=work_id)
        file_id = self.attach(self.admin, work_id=work_id, invoice=True)
        state = self.state(file_id)
        self.assertTrue(state.invoice)
        self.assertFalse(files.may_open({"view", "record_work", "manage_rules"}, state))
        self.assertTrue(files.may_open({"view", "costs"}, state))
        # The officer has no costs group: the invoice is not theirs to know about.
        self.fails("FILE_NOT_FOUND", self.mark, file_id, False)
        self.fails("FILE_NOT_FOUND", self.remove, file_id)
        self.mark(file_id, False, self.admin)
        self.fails("NO_CHANGE", self.mark, file_id, False)
        self.mark(file_id, True)
        self.assertTrue(self.state(file_id).invoice)
        self.remove(file_id, self.admin)
        self.fails("FILE_REMOVED", self.mark, file_id, False, self.admin)

    def test_the_uploader_or_who_manages_rules_removes_with_a_reason(self):
        work_id = self.post()["work_id"]
        officer = self.officer
        mine = self.state(self.attach(work_id=work_id))
        self.assertTrue(files.may_remove(officer, {"view", "record_work"}, mine))
        self.assertFalse(files.may_remove(officer, {"view"}, mine))
        self.assertFalse(files.may_remove(self.admin, {"view", "record_work"}, mine))
        self.assertTrue(files.may_remove(self.admin, {"view", "manage_rules"}, mine))
        file_id = str(mine.row.pk)
        self.denied(self.remove, file_id, self.crew)
        self.fails("INVALID_WORK", self.remove, file_id, reason=" ")
        self.remove(file_id, self.admin)
        self.fails("FILE_REMOVED", self.remove, file_id)
        self.assertEqual(self.state(file_id).removed.reason, "Wrong vehicle")
        # An invoice someone added without the costs group is still theirs to remove.
        own_invoice = self.attach(work_id=work_id, invoice=True)
        self.remove(own_invoice)

    def test_an_administrator_purges_a_removed_file_once(self):
        file_id = self.attach(work_id=self.post()["work_id"])
        self.fails("FILE_NOT_REMOVED", self.purge, file_id)
        self.remove(file_id)
        self.denied(self.purge, file_id, self.officer)
        self.purge(file_id)
        self.fails("FILE_PURGED", self.purge, file_id)
        outbox = PhotoPurgeOutbox.objects.get()
        self.assertEqual(_outbox_owner(outbox), ("MAINTENANCE_FILE", file_id))
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=self.state(file_id).row.stored_file_id, event_type="PURGED"
            ).exists()
        )
        self.assertEqual(self.state(file_id).purged.reason, "Shows a patient")

    def test_a_repeated_command_is_done_once(self):
        def twice(command, actor, **values):
            who = {**self.context(actor), **ids()}
            first, again = (command(**values, **who) for _ in range(2))
            self.assertEqual((first.replayed, again.replayed), (False, True))
            self.assertEqual(first.body, again.body)
            return first.body["file_id"]

        upload = self.uploaded(work_id=self.post()["work_id"])
        file_id = twice(files.add_file, self.officer, **upload)
        twice(files.mark_file, self.admin, file_id=file_id, invoice=True)
        twice(files.remove_file, self.admin, file_id=file_id, reason="Wrong vehicle")
        twice(files.purge_file, self.admin, file_id=file_id, reason="Shows a patient")
        self.assertEqual((MaintenanceFile.objects.count(), StoredFile.objects.count()), (1, 1))
        self.assertEqual(
            list(
                MaintenanceFileEvent.objects.order_by("sequence").values_list(
                    "event_type", flat=True
                )
            ),
            ["INVOICE", "REMOVE", "PURGE"],
        )
        self.assertEqual(PhotoPurgeOutbox.objects.count(), 1)

    def test_an_administrator_without_costs_purges_only_an_invoice_they_added(self):
        work_id = self.post()["work_id"]
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER", *module_groups(VEHICLE_MAINTENANCE))
        self.set_groups(VEHICLE_MAINTENANCE, "ADMINISTRATOR", "record_work", "manage_rules")
        own = self.attach(self.admin, work_id=work_id, invoice=True)
        other = self.attach(work_id=work_id, invoice=True)
        self.fails("FILE_NOT_FOUND", self.remove, other, self.admin)
        self.remove(other)
        self.fails("FILE_NOT_FOUND", self.purge, other)
        self.remove(own, self.admin)
        self.purge(own)
        self.assertIsNotNone(self.state(own).purged)
        self.assertIsNone(self.state(other).purged)

    def test_the_audit_says_what_was_added_and_why_it_went(self):
        file_id = self.attach(work_id=self.post()["work_id"])
        self.remove(file_id)
        rows = {
            row.action: row.new_snapshot["values"]
            for row in AuditEvent.objects.filter(action__startswith="MAINTENANCE_FILE")
        }
        self.assertEqual(rows[files.ADD]["file_id"], file_id)
        self.assertEqual(rows[files.REMOVE]["reason"], "Wrong vehicle")

    def test_the_database_refuses_what_no_command_writes(self):
        work_id = self.post()["work_id"]
        file_id = self.attach(work_id=work_id)
        self.remove(file_id)
        row = MaintenanceFile.objects.get()
        event = MaintenanceFileEvent.objects.get()
        forged = {
            "organization_id": self.org.pk,
            "command_id": event.command_id,
            "operation_id": event.operation_id,
            "actor_user": self.officer,
            "recorded_at": event.recorded_at,
        }
        values = {
            name: getattr(row, name)
            for name in (
                "organization_id",
                "work_id",
                "stored_file_id",
                "invoice",
                "command_id",
                "operation_id",
                "actor_user_id",
                "recorded_at",
            )
        }
        for name, write in {
            "a second event of one command": lambda: MaintenanceFileEvent.objects.create(
                **{**forged, "operation_id": str(uuid4())},
                file=row,
                sequence=2,
                event_type="PURGE",
                reason="Forged",
            ),
            "a file of no command": lambda: MaintenanceFile.objects.create(
                **{**values, "stored_file_id": str(uuid4())}, sequence=2
            ),
            "a purge of a removal": lambda: PhotoPurgeOutbox.objects.create(
                **forged,
                maintenance_file_id=row.pk,
                stored_file_id=row.stored_file_id,
                request_actor_id=self.officer.pk,
                reason="Forged",
                actor_roles_at_time=[],
            ),
            "a changed file": lambda: MaintenanceFile.objects.update(invoice=True),
            "a deleted event": lambda: MaintenanceFileEvent.objects.all().delete(),
        }.items():
            with (
                self.subTest(name),
                self.assertRaises(DatabaseError),
                transaction.atomic(),
            ):
                write()


class CopyTests(FileCase):
    """How long the server keeps a copy, and what a restore brings back (FS-4, FS-6, FS-8)."""

    def archived(self, **owner):
        file_id = self.attach(**owner)
        archive_pending_photos(self.org_id)
        return file_id

    def prune(self, at):
        return files.FILES.remove_expired_copies(self.org_id, now=at)

    def test_a_copy_stays_while_a_draft_is_open_and_thirty_days_after(self):
        draft_id = self.drafted()
        self.archived(draft_id=draft_id)
        later = day(1, 10) + timedelta(days=400)
        self.assertEqual(self.prune(later).removed, 0)
        self.at(later)
        self.do(work.cancel_draft, draft_id=draft_id, expected_revision=1)
        self.assertEqual(self.prune(later + timedelta(days=29)).removed, 0)
        self.assertEqual(self.prune(later + timedelta(days=30)).removed, 1)
        self.assertEqual(self.stored(), [])

    def test_a_copy_of_an_old_draft_is_kept_for_thirty_days_after_it_is_posted(self):
        draft_id = self.drafted()
        self.archived(draft_id=draft_id)
        later = day(1, 10) + timedelta(days=400)
        self.at(later)
        self.posted_draft(draft_id)
        self.assertEqual(self.prune(later + timedelta(days=29)).removed, 0)
        self.assertEqual(self.prune(later + timedelta(days=30)).removed, 1)
        self.assertEqual(self.stored(), [])

    def test_a_copy_of_posted_work_goes_only_once_it_is_archived(self):
        work_id = self.post()["work_id"]
        self.attach(work_id=work_id)
        after = day(1, 10) + timedelta(days=31)
        self.assertEqual(self.prune(after).removed, 0)
        archive_pending_photos(self.org_id)
        self.assertEqual(self.prune(after).removed, 1)
        self.assertEqual(self.prune(after).removed, 0)
        event = StoredFileEvent.objects.latest("sequence")
        self.assertEqual(event.event_type, "SERVER_COPY_REMOVED")

    def test_a_restore_brings_back_only_what_is_still_kept(self):
        kept = self.archived(work_id=self.post()["work_id"])
        gone = self.archived(work_id=self.post()["work_id"])
        self.remove(gone)
        self.purge(gone)
        for path in Path(self.store_root).rglob("*"):
            if path.is_file():
                path.unlink()
        fetched = "cya.deficiencies.record_files.fetch_archive_file"
        with mock.patch(fetched, return_value=PDF) as fetch:
            files.FILES.restore_copies(self.org_id, now=day(1, 11))
        self.assertEqual(fetch.call_count, 1)
        (name,) = self.stored()
        self.assertIn(self.state(kept).row.stored_file_id.replace("-", ""), name)
        with mock.patch(fetched, return_value=PDF) as fetch:
            files.FILES.restore_copies(self.org_id, now=day(1, 11) + timedelta(days=30))
        fetch.assert_not_called()

    def test_the_jobs_run_these_files(self):
        self.assertIn(files.FILES.remove_expired_copies, registered_retention_jobs())
        self.assertIn(files.FILES.restore_copies, registered_restore_jobs())

    def test_a_purge_is_applied_again_after_a_restore_whatever_the_modules(self):
        file_id = self.archived(work_id=self.post()["work_id"])
        operation_id = str(uuid4())
        payload = {
            "organization_id": self.org_id,
            "source_operation_id": operation_id,
            "stored_file_id": str(self.state(file_id).row.stored_file_id),
            "photo_id": file_id,
            "owner_kind": "MAINTENANCE_FILE",
            "file_kind": "PDF",
            "reason": "Shows a patient",
            "request_actor_id": str(self.admin.pk),
            "actor_roles_at_time": ["ADMINISTRATOR"],
            "recorded_at": day(1, 10).isoformat(),
        }

        def apply():
            write_record(self.spool_root, "restore-purges", self.org_id, operation_id, payload)
            fence = mock.patch("cya.routing.schema.fence_holder", return_value=(True, FENCE_MANUAL))
            with test_agency_modules(frozenset()), fence:
                return apply_photo_purges_before_restore_release(self.org_id)

        self.assertEqual(apply(), 1)
        state = self.state(file_id)
        self.assertEqual(state.removed.service_identity, "worker.photo_purge_restore")
        self.assertIsNone(state.purged.actor_user_id)
        self.assertEqual(self.stored(), [])
        self.assertEqual(apply(), 1)
        self.assertEqual(MaintenanceFileEvent.objects.count(), 2)


@override_settings(**real_collaborator_settings())
class PageTests(FileStore, WorkPageCase):
    def add(self, page_url, content=PDF, client=None, **data):
        page = (client or self.client).get(page_url).content.decode()
        form = page.split('enctype="multipart/form-data"')[1].split("</form>")[0]
        action = form.split('action="')[1].split('"')[0]
        operation_id = form.split('name="operation_id" value="')[1].split('"')[0]
        token = form.split('name="csrfmiddlewaretoken" value="')[1].split('"')[0]
        return (client or self.client).post(
            action,
            {
                "csrfmiddlewaretoken": token,
                "operation_id": operation_id,
                "file": SimpleUploadedFile("untrusted name.exe", content),
                "invoice": "0",
                **data,
            },
        )

    def change(self, page_url, file_id, do, client=None, **data):
        page = (client or self.client).get(page_url).content.decode()
        url = self.url("file-change", file_id)
        for form in page.split(f'action="{url}"')[1:]:
            form = form.split("</form>")[0]
            if f'name="do" value="{do}"' in form:
                break
        else:
            self.fail(f"no form to {do} the file")
        return (client or self.client).post(
            url,
            {
                "csrfmiddlewaretoken": form.split('name="csrfmiddlewaretoken" value="')[1].split(
                    '"'
                )[0],
                "operation_id": form.split('name="operation_id" value="')[1].split('"')[0],
                "do": do,
                **data,
            },
        )

    def test_a_document_is_added_to_a_draft_and_opened_from_the_posted_work(self):
        draft_id = self.drafted()
        url = self.url("draft", draft_id)
        page = self.client.get(url)
        for words in ("Do not photograph patients", "No files to show.", "PDF of up to 20 MB"):
            self.assertContains(page, words)
        self.assertRedirects(self.add(url), f"{url}?saved=1")
        file_id = str(MaintenanceFile.objects.get().pk)
        answer = self.client.get(self.url("file", file_id))
        self.assertEqual((answer.content, answer["Content-Type"]), (PDF, "application/pdf"))
        self.assertEqual(
            answer["Content-Disposition"], 'attachment; filename="maintenance-file-1.pdf"'
        )
        self.post_work(url)
        posted = self.url("work", MaintenanceWorkDraft.objects.get().work_id)
        self.assertContains(self.client.get(posted), self.url("file", file_id))
        self.assertNotContains(self.client.get(url), self.url("file", file_id))

    def test_an_upload_sent_twice_leaves_one_file(self):
        url, sent = self.url("work", self.made()), ids()["operation_id"]
        for _ in range(2):
            self.assertRedirects(self.add(url, operation_id=sent), f"{url}?saved=1")
        self.assertEqual(MaintenanceFile.objects.count(), 1)
        self.assertEqual(len(self.stored()), 1)

    def test_a_photo_is_shown_or_downloaded_until_it_is_removed(self):
        url = self.url("work", self.made())
        self.assertRedirects(self.add(url, b"\x89PNG synthetic"), f"{url}?saved=1")
        file_id = str(MaintenanceFile.objects.get().pk)
        served = self.url("file", file_id)
        self.assertEqual(self.client.get(served)["Content-Disposition"], "inline")
        self.assertIn("attachment", self.client.get(f"{served}?download=1")["Content-Disposition"])
        self.assertContains(self.change(url, file_id, "remove"), "Enter a reason.", status_code=400)
        self.assertRedirects(
            self.change(url, file_id, "remove", reason="Blurred"), f"{url}?saved=1"
        )
        self.assertEqual(self.client.get(served).status_code, 410)
        self.assertContains(self.client.get(url), "Blurred")
        self.assertNotContains(self.client.get(url), "Purge")

    def test_a_refused_file_leaves_nothing_behind(self):
        """AC-60(5)."""
        url = self.url("work", self.made())
        self.scan.side_effect = PhotoScanUnavailable()
        answer = self.add(url)
        self.assertEqual(answer.status_code, 503)
        self.assertContains(answer, "Nothing was changed", status_code=503)
        self.scan.side_effect = None
        with mock.patch.object(files, "_hold_open", side_effect=WorkRefused("WORK_VOIDED")):
            answer = self.add(url)
        self.assertContains(answer, "was voided", status_code=409)
        self.assertContains(self.add(url, file=""), "Choose the file again", status_code=400)
        self.assertEqual(self.stored(), [])
        self.assertFalse(MaintenanceFile.objects.exists())

    def section(self, url):
        """The files section, without what differs each time it is shown."""
        text = self.client.get(url).content.decode().split('id="files-heading"')[1]
        return re.sub(r'value="[^"]*"', "", text)

    def test_an_invoice_is_not_shown_without_the_costs_group(self):
        """MCS-2, PHO-11."""
        work_id = self.made()
        url = self.url("work", work_id)
        note = "Files that are marked as invoices are not shown to you."
        without = self.section(url)
        self.assertIn(note, without)
        hidden = self.attach(self.admin, work_id=work_id, invoice=True)
        self.assertEqual(self.section(url), without)  # not even that there is one
        page = self.client.get(url)
        self.assertNotContains(page, hidden)
        self.assertEqual(self.client.get(self.url("file", hidden)).status_code, 404)
        # Their own upload stays theirs to remove, not to open.
        self.assertRedirects(self.add(url, invoice="1"), f"{url}?saved=1")
        own = str(MaintenanceFile.objects.get(sequence=2).pk)
        page = self.client.get(url)
        self.assertContains(page, "Document 2 (you can remove it, but not open it)")
        self.assertNotContains(page, "Invoice 2")
        self.assertNotContains(self.harness.sign_in("admin")[0].get(url), note)
        self.assertNotContains(page, f'href="{self.url("file", own)}')
        self.assertEqual(self.client.get(self.url("file", own)).status_code, 404)
        # Removed, both invoices are listed for costs, and only their own for them.
        self.remove(own)
        self.remove(hidden, self.admin)
        page = self.client.get(url)
        self.assertContains(page, "Removed files (1)")
        self.assertContains(page, "Document 2, added by")
        self.assertNotContains(page, "Invoice")
        self.assertNotContains(page, ">Purge<")
        self.assertContains(self.harness.sign_in("admin")[0].get(url), "Removed files (2)")

    def test_an_administrator_without_costs_purges_their_own_invoice_from_the_page(self):
        client = self.harness.sign_in("admin")[0]
        url = self.url("work", self.made())
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER", *module_groups(VEHICLE_MAINTENANCE))
        self.set_groups(VEHICLE_MAINTENANCE, "ADMINISTRATOR", "record_work", "manage_rules")
        self.assertRedirects(self.add(url, client=client, invoice="1"), f"{url}?saved=1")
        file_id = str(MaintenanceFile.objects.get().pk)
        self.change(url, file_id, "remove", client, reason="Wrong vehicle")
        self.assertRedirects(
            self.change(url, file_id, "purge", client, reason="Shows a patient"), f"{url}?saved=1"
        )
        self.assertContains(client.get(url), "Deleted for good")

    def test_a_file_is_not_added_until_someone_says_whether_it_is_an_invoice(self):
        """Forgetting it must not show an invoice to everyone (MCS-2)."""
        url = self.url("work", self.made())
        for said in ("", "yes"):
            with self.subTest(said=said):
                response = self.add(url, invoice=said)
                self.assertContains(response, "Say whether the file is an invoice", status_code=400)
                self.assertContains(
                    response, 'name="invoice" required aria-invalid="true"', status_code=400
                )
        self.assertFalse(MaintenanceFile.objects.exists())

    def test_an_invoice_in_the_last_place_is_not_told_either(self):
        """The page of someone without costs is the same; only an attempt is refused."""
        work_id = self.made()
        url = self.url("work", work_id)
        for _ in range(MAX_FILES - 1):
            self.attach(work_id=work_id)
        without = self.section(url)
        self.assertIn('type="file"', without)
        self.attach(self.admin, work_id=work_id, invoice=True)
        self.assertEqual(self.section(url), without)
        answer = self.add(url)
        self.assertContains(answer, "This work can take no more files.", status_code=409)
        self.assertEqual(MaintenanceFile.objects.count(), MAX_FILES)

    def test_the_section_says_when_no_more_fit(self):
        work_id = self.made()
        for _ in range(MAX_FILES):
            self.attach(work_id=work_id)
        page = self.client.get(self.url("work", work_id))
        self.assertContains(page, "the most it can")
        self.assertNotContains(page, 'type="file"')

    def test_another_agencys_file_and_a_reader_without_the_module_get_nothing(self):
        work_id = self.made()
        file_id = self.attach(work_id=work_id)
        self.assertEqual(self.client.get(self.url("file", uuid4())).status_code, 404)
        stranger, _user = self.harness.sign_in("crew-member")[:2]
        self.assertEqual(stranger.get(self.url("file", file_id)).status_code, 403)
        for page in ("work-files", "draft-files"):
            answer = self.client.get(self.url(page, work_id))
            self.assertEqual(answer.status_code, 405)

    def test_an_administrator_purges_from_the_page(self):
        client, _user = self.harness.sign_in("admin")[:2]
        work_id = self.made()
        url = self.url("work", work_id)
        file_id = self.attach(work_id=work_id)
        self.remove(file_id)
        self.assertRedirects(
            self.change(url, file_id, "purge", client, reason="Shows a patient"), f"{url}?saved=1"
        )
        self.assertContains(client.get(url), "Deleted for good")
