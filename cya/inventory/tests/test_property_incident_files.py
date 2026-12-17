"""Files on a property incident (SPEC PHO-10, §17.10; issue #617 part B).

The malware scanner and photo decoder are stubbed; every file is synthetic and written to a
private temporary store that is removed after each test.
"""

import hashlib
import importlib
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.deficiencies.models import StoredFile, StoredFileEvent
from cya.deficiencies.photo_lifecycle import archive_pending_photos
from cya.deficiencies.photo_processing import PhotoTypeNotAccepted
from cya.deficiencies.photo_scan import PhotoFlagged, PhotoScanUnavailable
from cya.deficiencies.photo_store import read_file, write_file
from cya.deficiencies.stored_file_owners import registered_retention_jobs
from cya.inventory import incident_file_views, incident_files
from cya.inventory.grants import set_inventory_grant
from cya.inventory.incident_file_lifecycle import remove_expired_incident_copies
from cya.inventory.incident_views import incident_detail
from cya.inventory.models import (
    PropertyIncident,
    PropertyIncidentFile,
    PropertyIncidentFileEvent,
)
from cya.inventory.tests.test_property_incidents import IncidentCase
from cya.routing.modules import INVENTORY, test_agency_modules

RULES = "cya.inventory.migrations.0059_property_incident_file_rules"
JPEG = b"\xff\xd8\xffsynthetic processed photo\xff\xd9"
PDF = b"%PDF-1.7\nsynthetic incident document\n%%EOF\n"


class IncidentFileCase(IncidentCase):
    def setUp(self):
        super().setUp()
        store = tempfile.TemporaryDirectory(prefix="cya-incident-files-")
        self.addCleanup(store.cleanup)
        self.store_root = store.name
        settings = override_settings(
            CYA_PHOTO_STORE_ROOT=self.store_root,
            CYA_CLAMD_SOCKET="clamd",
            CYA_PHOTO_DECODE_SOCKET="decoder",
            CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        for target, value in (
            ("cya.inventory.incident_file_views.process_upload", (JPEG, 640, 480)),
            ("cya.deficiencies.photo_scan.scan_upload", None),
        ):
            patcher = mock.patch(target, return_value=value)
            self.addCleanup(patcher.stop)
            setattr(self, target.rsplit(".", 1)[1], patcher.start())
        self.incident_id = self.report()

    def attach(self, actor=None, *, kind="PDF", incident_id=None):
        """Write a file to the store and record it on the incident by its command."""
        content = PDF if kind == "PDF" else JPEG
        stored_file_id = str(uuid4())
        content_hash, size = write_file(
            self.store_root, self.org.pk, stored_file_id, content, kind=kind
        )
        dimensions = {} if kind == "PDF" else {"width": 640, "height": 480}
        return self.invoke(
            incident_files.add_file,
            actor,
            incident_id=incident_id or self.incident_id,
            stored_file_id=stored_file_id,
            kind=kind,
            original_sha256=hashlib.sha256(content).hexdigest(),
            content_hash=content_hash,
            size_bytes=size,
            **dimensions,
        ).body["file_id"]

    def attach_refused(self, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.attach(actor, **kwargs)
        return raised.exception.reason_code

    def remove(self, file_id, actor=None, reason="Synthetic mistake"):
        return self.invoke(incident_files.remove_file, actor, file_id=file_id, reason=reason)

    def call(self, view, user, path, *, method="get", data=None, view_as=False, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        if view_as:
            request.cya_view_as_context = SimpleNamespace(access_id=str(uuid4()))
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def upload(self, user, content, name="untrusted-name.bin"):
        return self.call(
            incident_file_views.incident_file_add,
            user,
            f"/inventory/incidents/{self.incident_id}/files/",
            method="post",
            data={"file": SimpleUploadedFile(name, content)},
            incident_id=self.incident_id,
        )

    def fetch(self, user, file_id, **data):
        return self.call(
            incident_file_views.incident_file,
            user,
            f"/inventory/incidents/{self.incident_id}/files/{file_id}/",
            data=data,
            incident_id=self.incident_id,
            file_id=file_id,
        )

    def detail(self, user, **kwargs):
        return self.call(
            incident_detail,
            user,
            f"/inventory/incidents/{self.incident_id}/",
            incident_id=self.incident_id,
            **kwargs,
        )

    def stored_names(self):
        return sorted(p.name for p in Path(self.store_root).rglob("*") if p.is_file())


class IncidentFileCommandTests(IncidentFileCase):
    def test_photos_and_documents_are_recorded_and_audited(self):
        photo = self.attach(kind="JPEG")
        document = self.attach()
        rows = list(incident_files.current_files(PropertyIncident.objects.get()))
        self.assertEqual([str(row.pk) for row in rows], [photo, document])
        self.assertEqual([row.stored_file.kind for row in rows], ["JPEG", "PDF"])
        self.assertEqual(
            (rows[1].stored_file.width, rows[1].stored_file.height, rows[1].sequence),
            (None, None, 2),
        )
        stored, _hash = read_file(self.store_root, self.org.pk, rows[1].stored_file_id, kind="PDF")
        self.assertEqual(stored, PDF)  # kept unaltered
        self.assertEqual(AuditEvent.objects.filter(target_type="PROPERTY_INCIDENT_FILE").count(), 2)

    def test_ten_files_at_most_not_counting_removed_ones(self):
        files = [self.attach() for _ in range(9)]
        files.append(self.attach(kind="JPEG"))
        self.assertEqual(self.attach_refused(), "FILE_LIMIT_REACHED")
        self.remove(files[0])
        self.attach()
        self.assertEqual(self.attach_refused(kind="JPEG"), "FILE_LIMIT_REACHED")

    def test_a_resolved_incident_takes_no_file(self):
        self.attach()
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        self.assertEqual(self.attach_refused(), "INCIDENT_RESOLVED")

    def test_only_the_pho10_audience_adds_and_removes(self):
        # The holder of the incident's assignment may add; a user with no grant may not.
        holder = self.mine(self.crew)
        assignment_id = self.assign_to(holder)
        own = self.report(self.crew, kind="LOSS", assignment_id=assignment_id)
        mine = self.attach(self.crew, incident_id=own)
        staff = self.attach(incident_id=own)
        with self.assertRaises(CommandDenied):
            self.attach(self.crew)
        # The holder removes their own file but not the staff member's.
        with self.assertRaises(CommandDenied):
            self.remove(staff, self.crew)
        self.remove(mine, self.crew)
        self.remove(staff)
        with self.assertRaises(CommandRefused) as raised:
            self.remove(staff)
        self.assertEqual(raised.exception.reason_code, "FILE_REMOVED")

    def test_removal_needs_a_reason(self):
        file_id = self.attach()
        for reason, code in ((" ", "REASON_REQUIRED"), ("x" * 2001, "REASON_TOO_LONG")):
            with self.subTest(code=code), self.assertRaises(CommandRefused) as raised:
                self.remove(file_id, reason=reason)
            self.assertEqual(raised.exception.reason_code, code)
        self.remove(file_id)
        event = PropertyIncidentFileEvent.objects.get()
        self.assertEqual((event.event_type, event.reason), ("REMOVE", "Synthetic mistake"))

    def test_the_database_keeps_files_fixed_and_bound_to_their_command(self):
        file_id = self.attach()
        self.remove(file_id)
        for sql in (
            "UPDATE property_incident_file SET sequence=9 WHERE id=%s",
            "DELETE FROM property_incident_file WHERE id=%s",
            "UPDATE property_incident_file_event SET reason='Forged' WHERE file_id=%s",
            "DELETE FROM property_incident_file_event WHERE file_id=%s",
        ):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [file_id])
        # A stored file has one owner row, written by its add command.
        row = PropertyIncidentFile.objects.get(pk=file_id)
        with self.assertRaises(DatabaseError), transaction.atomic():
            PropertyIncidentFile.objects.create(
                organization_id=self.org.pk,
                incident_id=self.incident_id,
                stored_file_id=row.stored_file_id,
                command_id=row.command_id,
                operation_id=str(uuid4()),
                sequence=2,
                actor_user=self.admin,
                recorded_at=row.recorded_at,
            )

    def test_the_reverse_guard_refuses_while_files_exist(self):
        from django.apps import apps as live_apps

        rules = importlib.import_module(RULES)
        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_file_rows(live_apps, editor)
        self.attach()
        with self.assertRaisesRegex(RuntimeError, "property_incident_file"):
            rules.refuse_reverse_with_file_rows(live_apps, editor)


class IncidentFileRuleTextTests(SimpleTestCase):
    """The rules' SQL, checked without a database (0059, renumbered after #702)."""

    def test_each_foreign_key_reverse_also_drops_its_index(self):
        # InnoDB keeps the index it made for a foreign key; a later re-apply would refuse (#703).
        rules = importlib.import_module(RULES)
        keys = [sql for sql in rules.SQL if " FOREIGN KEY " in sql]
        self.assertEqual(len(keys), 7)
        for sql in keys:
            table, name = re.match(r"ALTER TABLE (`\w+`) ADD CONSTRAINT (`\w+`)", sql).groups()
            self.assertEqual(
                rules._unapply(sql),
                [
                    f"ALTER TABLE {table} DROP FOREIGN KEY {name}",
                    f"ALTER TABLE {table} DROP INDEX IF EXISTS {name}",
                ],
            )
        reverses = [op.reverse_sql for op in rules.Migration.operations if hasattr(op, "sql")]
        self.assertEqual(sum(isinstance(sql, list) and len(sql) == 2 for sql in reverses), 7)

    def test_the_audit_target_extends_the_ledger_correction_rules(self):
        rules = importlib.import_module(RULES)
        self.assertIn(
            "'PROPERTY_INCIDENT','LEDGER_CORRECTION','PROPERTY_INCIDENT_FILE')",
            rules.AUDIT_TARGET_CHECK,
        )
        self.assertEqual(rules.CREATE_AUDIT_TARGET_GUARD.count("'LEDGER_CORRECTION'"), 1)
        self.assertEqual(rules.CREATE_AUDIT_TARGET_GUARD.count("'PROPERTY_INCIDENT_FILE'"), 1)
        self.assertEqual(rules.AUDIT_REVERSE_SQL[1], rules._audit.CREATE_AUDIT_TARGET_GUARD)


class IncidentFilePageTests(IncidentFileCase):
    def test_a_photo_and_a_document_are_added_and_served(self):
        self.assertEqual(self.upload(self.admin, b"synthetic camera bytes").status_code, 302)
        self.assertEqual(self.upload(self.admin, PDF).status_code, 302)
        photo, document = incident_files.current_files(PropertyIncident.objects.get())
        self.assertEqual((photo.stored_file.kind, document.stored_file.kind), ("JPEG", "PDF"))
        shown = self.fetch(self.admin, str(photo.pk))
        self.assertEqual(
            (shown["Content-Type"], shown["Content-Disposition"]), ("image/jpeg", "inline")
        )
        self.assertEqual(shown.content, JPEG)
        self.assertEqual(shown["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'none'", shown["Content-Security-Policy"])
        downloaded = self.fetch(self.admin, str(photo.pk), download="1")
        self.assertTrue(downloaded["Content-Disposition"].startswith("attachment;"))
        pdf = self.fetch(self.admin, str(document.pk))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(pdf.content, PDF)
        self.assertEqual(self.fetch(self.admin, str(document.pk), download="2").status_code, 400)
        page = self.detail(self.admin)
        self.assertContains(page, f"/files/{photo.pk}/?download=1")
        self.assertContains(page, "do not add documents that contain patient information")

    def test_a_document_is_refused_when_the_scan_fails_or_flags_it(self):
        for error, status in ((PhotoScanUnavailable("down"), 503), (PhotoFlagged("x"), 422)):
            with self.subTest(status=status):
                self.scan_upload.side_effect = error
                response = self.upload(self.admin, PDF)
                self.assertEqual(response.status_code, status)
        self.assertFalse(StoredFile.objects.exists())
        self.assertEqual(self.stored_names(), [])

    def test_another_kind_of_file_is_refused(self):
        self.process_upload.side_effect = PhotoTypeNotAccepted("not a photo")
        response = self.upload(self.admin, b"synthetic text, not a photo")
        self.assertEqual(response.status_code, 415)
        self.assertContains(response, "or a PDF document", status_code=415)
        self.assertEqual(self.stored_names(), [])

    def test_a_refused_command_leaves_no_file_in_the_store(self):
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        response = self.upload(self.admin, PDF)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.stored_names(), [])

    def test_others_get_not_found_and_a_removed_file_is_gone(self):
        file_id = self.attach()
        with self.assertRaises(Http404):
            self.fetch(self.crew, file_id)
        page = self.detail(self.admin)
        self.assertContains(page, f"/files/{file_id}/remove/")
        removed = self.call(
            incident_file_views.incident_file_remove,
            self.admin,
            f"/inventory/incidents/{self.incident_id}/files/{file_id}/remove/",
            method="post",
            data={"reason": "Synthetic wrong file"},
            incident_id=self.incident_id,
            file_id=file_id,
        )
        self.assertEqual(removed.status_code, 302)
        self.assertEqual(self.fetch(self.admin, file_id).status_code, 410)
        self.assertContains(self.detail(self.admin), "Synthetic wrong file")

    def remove_by_page(self, user, file_id):
        return self.call(
            incident_file_views.incident_file_remove,
            user,
            f"/inventory/incidents/{self.incident_id}/files/{file_id}/remove/",
            method="post",
            data={"reason": "Synthetic wrong file"},
            incident_id=self.incident_id,
            file_id=file_id,
        )

    def test_the_uploader_removes_their_file_after_losing_sight_of_the_files(self):
        self.allow("property", self.station)
        self.incident_id = self.report(self.supervisor, description="Synthetic dent")
        mine = self.attach(self.supervisor)
        staff = self.attach()
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="property",
                location_id=self.station,
                effect="DENY",
                **self.context(self.admin),
            )
        # As its reporter they still see the incident, and their own file only to remove it.
        page = self.detail(self.supervisor)
        self.assertContains(page, "Files you added")
        self.assertContains(page, f"/files/{mine}/remove/")
        self.assertNotContains(page, f'/files/{mine}/"')
        self.assertNotContains(page, f"/files/{mine}/?download=1")
        self.assertNotContains(page, f"/files/{staff}/")
        self.assertNotContains(page, 'name="file"')
        with self.assertRaises(Http404):
            self.fetch(self.supervisor, mine)
        with self.assertRaises(Http404):
            self.remove_by_page(self.supervisor, staff)
        self.assertEqual(self.remove_by_page(self.supervisor, mine).status_code, 302)
        removed = PropertyIncidentFileEvent.objects.filter(event_type="REMOVE")
        self.assertEqual([str(event.file_id) for event in removed], [mine])
        self.assertNotContains(self.detail(self.supervisor), "Files you added")

    def test_view_as_lists_who_and_when_and_serves_nothing(self):
        file_id = self.attach()
        page = self.detail(self.admin, view_as=True)
        self.assertContains(page, "Files are not shown while you view as another user")
        self.assertContains(page, self.admin.display_name)
        self.assertNotContains(page, f"/files/{file_id}/")
        self.assertNotContains(page, 'name="file"')
        served = self.call(
            incident_file_views.incident_file,
            self.admin,
            f"/inventory/incidents/{self.incident_id}/files/{file_id}/",
            view_as=True,
            incident_id=self.incident_id,
            file_id=file_id,
        )
        self.assertEqual(served.status_code, 403)


class IncidentFileLifecycleTests(IncidentFileCase):
    def archive(self):
        with mock.patch("cya.deficiencies.photo_lifecycle.archive_file") as archive:
            report = archive_pending_photos(str(self.org.pk))
        return archive, report

    def test_a_document_is_archived_as_a_pdf(self):
        file_id = self.attach()
        archive, _report = self.archive()
        self.assertEqual(archive.call_args.kwargs["kind"], "PDF")
        stored_file_id = PropertyIncidentFile.objects.get(pk=file_id).stored_file_id
        event = StoredFileEvent.objects.get(
            stored_file_id=stored_file_id, event_type=StoredFileEvent.ARCHIVED
        )
        self.assertTrue(event.archive_file_id.endswith(".pdf"))

    def test_the_lifecycle_commands_run_whatever_modules_the_agency_has(self):
        # Core housekeeping (TEN-7): an Inventory-only agency's file is archived, and its server
        # copy is still removed on schedule after the agency ends Inventory.
        file_id = self.attach()
        stored_file_id = PropertyIncidentFile.objects.get(pk=file_id).stored_file_id
        with test_agency_modules({INVENTORY}):
            archive, _report = self.archive()
        archive.assert_called_once()
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=stored_file_id, event_type=StoredFileEvent.ARCHIVED
            ).exists()
        )
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        later = PropertyIncident.objects.get().resolved_at + timedelta(days=31)
        with test_agency_modules(frozenset()):
            report = remove_expired_incident_copies(str(self.org.pk), now=later)
        self.assertEqual(report.removed, 1)
        self.assertEqual(self.stored_names(), [])

    def test_the_server_copy_is_kept_30_days_after_resolution_then_read_from_the_archive(self):
        file_id = self.attach()
        stored_file_id = PropertyIncidentFile.objects.get(pk=file_id).stored_file_id
        self.archive()
        self.assertIn(remove_expired_incident_copies, registered_retention_jobs())
        org_id = str(self.org.pk)
        self.assertEqual(remove_expired_incident_copies(org_id).removed, 0)  # still open
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        resolved_at = PropertyIncident.objects.get().resolved_at
        soon = resolved_at + timedelta(days=29)
        self.assertEqual(remove_expired_incident_copies(org_id, now=soon).removed, 0)
        later = resolved_at + timedelta(days=31)
        self.assertEqual(remove_expired_incident_copies(org_id, now=later).removed, 1)
        self.assertEqual(remove_expired_incident_copies(org_id, now=later).removed, 0)
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=stored_file_id, event_type=StoredFileEvent.SERVER_COPY_REMOVED
            ).exists()
        )
        self.assertEqual(self.stored_names(), [])
        with mock.patch(
            "cya.inventory.incident_file_views.fetch_archive_file", return_value=PDF
        ) as fetched:
            served = self.fetch(self.admin, file_id)
        self.assertEqual(served.content, PDF)
        self.assertTrue(fetched.call_args.args[0].endswith(".pdf"))
        # While the agency offboards, no archive call is made and the read fails closed (TEN-14).
        offboarding = SimpleNamespace(offboarding_id=str(uuid4()))
        with (
            mock.patch("cya.routing.context.selected", return_value=offboarding),
            mock.patch("cya.inventory.incident_file_views.fetch_archive_file") as fetched,
        ):
            refused = self.fetch(self.admin, file_id)
        self.assertEqual(refused.status_code, 503)
        fetched.assert_not_called()
