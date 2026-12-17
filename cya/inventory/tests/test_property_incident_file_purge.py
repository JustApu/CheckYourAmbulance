"""Purging an incident file and replaying the purge after a restore (SPEC PHO-7, PHO-10, §17.10
FS-6 and FS-8; issue #617 part B2).

The archive, the scanner and the decoder are stubbed; every file is synthetic and written to
private temporary stores that are removed after each test.
"""

import importlib
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, connections, transaction
from django.test import override_settings
from django.utils import timezone

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.deficiencies.models import (
    PhotoPurgeDelivery,
    PhotoPurgeOutbox,
    StoredFile,
    StoredFileEvent,
)
from cya.deficiencies.photo_lifecycle import archive_pending_photos, cleanup_purged_server_copies
from cya.deficiencies.photo_purge import (
    acknowledge_agency_purges,
    apply_photo_purges_before_restore_release,
    export_agency_purges,
    export_routing_photo_purges_for_restore,
    record_spooled_purges,
)
from cya.deficiencies.photo_purge_spool import pending_records, read_record, write_record
from cya.deficiencies.photo_store import write_file
from cya.deficiencies.stored_file_owners import registered_restore_jobs
from cya.inventory import incident_file_views, incident_files
from cya.inventory.incident_file_lifecycle import (
    remove_expired_incident_copies,
    restore_incident_copies,
)
from cya.inventory.models import PropertyIncident, PropertyIncidentFile, PropertyIncidentFileEvent
from cya.inventory.tests.test_property_incident_files import JPEG, PDF, IncidentFileCase
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, RoutingPhotoPurge
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.routing.names import database_name
from cya.routing.schema import FENCE_MANUAL
from cya.routing.tests import RoutingAuditCleanup

OWNER = "PROPERTY_INCIDENT_FILE"
RESTORE_SERVICE = "worker.photo_purge_restore"
MIGRATIONS = (
    ("cya.inventory.migrations.0060_property_incident_file_purge", "refuse_reverse_with_purges"),
    (
        "cya.deficiencies.migrations.0012_incident_file_purge_outbox",
        "refuse_reverse_with_incident_purges",
    ),
)


class IncidentFilePurgeCase(RoutingAuditCleanup, IncidentFileCase):
    def setUp(self):
        super().setUp()
        spool = tempfile.TemporaryDirectory(prefix="cya-incident-purge-spool-")
        self.addCleanup(spool.cleanup)
        self.spool_root = spool.name
        state = tempfile.TemporaryDirectory(prefix="cya-incident-restore-state-")
        self.addCleanup(state.cleanup)
        self.state_root = state.name
        settings = override_settings(
            CYA_PHOTO_PURGE_SPOOL_ROOT=self.spool_root,
            CYA_PHOTO_RESTORE_STATE_ROOT=self.state_root,
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.org_id = str(self.org.pk)

    def purge(self, file_id, actor=None, reason="Synthetic purge"):
        return self.invoke(incident_files.purge_file, actor, file_id=file_id, reason=reason)

    def purge_refused(self, file_id, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.purge(file_id, actor, **kwargs)
        return raised.exception.reason_code

    def removed_file(self, kind="PDF"):
        file_id = self.attach(kind=kind)
        self.remove(file_id)
        return file_id

    def stored_file_id(self, file_id):
        return str(PropertyIncidentFile.objects.get(pk=file_id).stored_file_id)

    def agency(self):
        return Agency.objects.using(ROUTING_ALIAS).create(
            id=self.org.pk,
            name="Synthetic incident purge agency",
            database_name=database_name(self.org_id),
        )

    def restore_record(self, file_id, *, stored_file_id=None, reason="Synthetic restored purge"):
        operation_id = str(uuid4())
        payload = {
            "organization_id": self.org_id,
            "source_operation_id": operation_id,
            "stored_file_id": stored_file_id or self.stored_file_id(file_id),
            "photo_id": file_id,
            "owner_kind": OWNER,
            "file_kind": "PDF",
            "reason": reason,
            "request_actor_id": str(self.admin.pk),
            "actor_roles_at_time": ["ADMINISTRATOR"],
            "recorded_at": timezone.now().isoformat(),
        }
        write_record(self.spool_root, "restore-purges", self.org_id, operation_id, payload)
        return operation_id, payload

    def apply_restore(self):
        with mock.patch("cya.routing.schema.fence_holder", return_value=(True, FENCE_MANUAL)):
            return apply_photo_purges_before_restore_release(self.org_id)

    def events(self, file_id):
        return list(PropertyIncidentFileEvent.objects.filter(file_id=file_id).order_by("sequence"))


class IncidentFilePurgeCommandTests(IncidentFilePurgeCase):
    def test_an_administrator_purges_a_removed_file_once_with_a_reason(self):
        file_id = self.attach()
        self.assertEqual(self.purge_refused(file_id), "FILE_NOT_REMOVED")
        self.remove(file_id)
        for actor in (self.supervisor, self.crew):
            with self.subTest(actor=actor.pk), self.assertRaises(CommandDenied):
                self.purge(file_id, actor)
        self.assertEqual(self.purge_refused(file_id, reason=" "), "REASON_REQUIRED")
        self.purge(file_id)
        remove, purge = self.events(file_id)
        self.assertEqual((purge.event_type, purge.sequence), ("PURGE", 2))
        self.assertEqual((purge.actor_user_id, purge.reason), (self.admin.pk, "Synthetic purge"))
        self.assertEqual((purge.service_identity, purge.job_key), ("", ""))
        stored_file_id = self.stored_file_id(file_id)
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=stored_file_id, event_type=StoredFileEvent.PURGED
            ).exists()
        )
        outbox = PhotoPurgeOutbox.objects.get()
        self.assertEqual(str(outbox.incident_file_id), file_id)
        self.assertIsNone(outbox.photo_id)
        self.assertEqual(
            (outbox.request_actor_id, outbox.reason), (self.admin.pk, "Synthetic purge")
        )
        self.assertEqual(self.purge_refused(file_id), "FILE_PURGED")
        self.assertEqual(PhotoPurgeOutbox.objects.count(), 1)

    def test_the_database_refuses_a_forged_purge(self):
        file_id = self.removed_file()
        other = self.removed_file()
        removal = PropertyIncidentFileEvent.objects.get(file_id=file_id)
        stored_file = StoredFile.objects.get(pk=self.stored_file_id(file_id))
        forged = {
            "organization_id": self.org.pk,
            "command_id": removal.command_id,
            "operation_id": removal.operation_id,
            "recorded_at": removal.recorded_at,
            "actor_user": self.admin,
            "actor_roles_at_time": ["ADMINISTRATOR"],
        }
        writes = {
            "purge event from a removal": lambda: PropertyIncidentFileEvent.objects.create(
                **forged,
                file_id=file_id,
                sequence=2,
                event_type="PURGE",
                reason="Forged",
                actor_custom_roles_at_time=[],
            ),
            "PURGED stored file event from a removal": lambda: StoredFileEvent.objects.create(
                **forged,
                stored_file=stored_file,
                sequence=StoredFileEvent.objects.filter(stored_file=stored_file).count() + 1,
                event_type=StoredFileEvent.PURGED,
            ),
            "outbox from a removal": lambda: PhotoPurgeOutbox.objects.create(
                **forged,
                incident_file_id=other,
                stored_file_id=self.stored_file_id(other),
                request_actor_id=self.admin.pk,
                reason="Forged",
            ),
            "outbox with no owner": lambda: PhotoPurgeOutbox.objects.create(
                **forged,
                stored_file=stored_file,
                request_actor_id=self.admin.pk,
                reason="Forged",
            ),
        }
        for name, write in writes.items():
            with self.subTest(name), self.assertRaises(DatabaseError), transaction.atomic():
                write()
        self.assertFalse(PhotoPurgeOutbox.objects.exists())

    def test_the_reverse_guards_refuse_once_a_file_is_purged(self):
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        guards = [getattr(importlib.import_module(name), guard) for name, guard in MIGRATIONS]
        for guard in guards:
            guard(live_apps, editor)
        self.purge(self.removed_file())
        for guard in guards:
            with self.subTest(guard=guard.__name__), self.assertRaises(RuntimeError):
                guard(live_apps, editor)


class IncidentFilePurgePageTests(IncidentFilePurgeCase):
    def purge_by_page(self, user, file_id, *, view_as=False):
        return self.call(
            incident_file_views.incident_file_purge,
            user,
            f"/inventory/incidents/{self.incident_id}/files/{file_id}/purge/",
            method="post",
            data={"reason": "Synthetic purge reason"},
            view_as=view_as,
            incident_id=self.incident_id,
            file_id=file_id,
        )

    def test_an_administrator_purges_a_removed_file_from_the_incident_page(self):
        file_id = self.removed_file()
        page = self.detail(self.admin)
        self.assertContains(page, f"/files/{file_id}/purge/")
        self.assertContains(page, "It can't be undone.")
        self.assertNotContains(self.detail(self.admin, view_as=True), f"/files/{file_id}/purge/")
        self.assertEqual(self.purge_by_page(self.admin, file_id, view_as=True).status_code, 403)
        self.assertFalse(PhotoPurgeOutbox.objects.exists())
        self.assertEqual(self.purge_by_page(self.admin, file_id).status_code, 302)
        page = self.detail(self.admin)
        self.assertContains(page, "Purged")
        self.assertContains(page, "Synthetic purge reason")
        self.assertNotContains(page, f"/files/{file_id}/purge/")
        self.assertEqual(self.purge_by_page(self.admin, file_id).status_code, 409)

    def test_a_current_file_offers_no_purge(self):
        file_id = self.attach()
        self.assertNotContains(self.detail(self.admin), f"/files/{file_id}/purge/")


class IncidentFilePurgePipelineTests(IncidentFilePurgeCase):
    def test_a_purge_reaches_routing_and_removes_the_server_copy_once_acknowledged(self):
        self.agency()
        file_id = self.removed_file()
        self.purge(file_id)
        outbox = PhotoPurgeOutbox.objects.get()
        self.assertEqual(export_agency_purges(self.org_id).exported, 1)
        spooled = read_record(self.spool_root, "purges", self.org_id, str(outbox.operation_id))
        self.assertEqual(
            (spooled["owner_kind"], spooled["file_kind"], spooled["photo_id"]),
            (OWNER, "PDF", file_id),
        )
        report = record_spooled_purges()
        self.assertEqual((report.recorded, report.errors), (1, 0))
        marker = RoutingPhotoPurge.objects.using(ROUTING_ALIAS).select_related("audit_event").get()
        self.assertEqual(
            (marker.owner_kind, marker.file_kind, str(marker.photo_id)), (OWNER, "PDF", file_id)
        )
        self.assertEqual(marker.audit_event.action, "PROPERTY_INCIDENT_FILE_PURGE")
        self.assertEqual(marker.audit_event.new_snapshot["incident_file_id"], file_id)
        self.assertNotIn("photo_id", marker.audit_event.new_snapshot)
        self.assertEqual(self.stored_names()[0].rsplit(".", 1)[1], "pdf")  # kept until delivery
        self.assertEqual(acknowledge_agency_purges(self.org_id).acknowledged, 1)
        self.assertTrue(PhotoPurgeDelivery.objects.filter(outbox=outbox).exists())
        self.assertEqual(cleanup_purged_server_copies(self.org_id).removed, 1)
        self.assertEqual(self.stored_names(), [])
        # After a restore, the marker comes back as an incident file's and confirms the outbox.
        self.assertEqual(export_routing_photo_purges_for_restore(self.org_id), 1)
        restored = read_record(
            self.spool_root, "restore-purges", self.org_id, str(outbox.operation_id)
        )
        self.assertEqual((restored["owner_kind"], restored["file_kind"]), (OWNER, "PDF"))
        self.assertEqual(self.apply_restore(), 1)
        self.assertEqual(PhotoPurgeOutbox.objects.count(), 1)
        self.assertEqual(pending_records(self.spool_root, "restore-purges", self.org_id), [])

    def purged_through_routing(self, count):
        self.agency()
        for _ in range(count):
            self.purge(self.removed_file())
        export_agency_purges(self.org_id)
        record_spooled_purges()
        acknowledge_agency_purges(self.org_id)
        cleanup_purged_server_copies(self.org_id)

    def test_an_inventory_only_agency_removes_a_purged_server_copy(self):
        # Core housekeeping (TEN-7): the cleanup command is the deficiency app's, and it still runs
        # for an agency without Ambulance checks.
        self.agency()
        self.purge(self.removed_file())
        export_agency_purges(self.org_id)
        record_spooled_purges()
        acknowledge_agency_purges(self.org_id)
        with test_agency_modules({INVENTORY}):
            self.assertEqual(cleanup_purged_server_copies(self.org_id).removed, 1)
        self.assertEqual(self.stored_names(), [])

    def test_restore_export_and_apply_page_through_every_marker(self):
        self.purged_through_routing(3)
        self.assertEqual(RoutingPhotoPurge.objects.using(ROUTING_ALIAS).count(), 3)
        self.assertEqual(export_routing_photo_purges_for_restore(self.org_id, limit=2), 3)
        self.assertEqual(
            len(pending_records(self.spool_root, "restore-purges", self.org_id, limit=10)), 3
        )
        with mock.patch("cya.routing.schema.fence_holder", return_value=(True, FENCE_MANUAL)):
            self.assertEqual(apply_photo_purges_before_restore_release(self.org_id, limit=2), 3)
        self.assertEqual(pending_records(self.spool_root, "restore-purges", self.org_id), [])

    def test_each_apply_page_checks_the_fence_again(self):
        self.purged_through_routing(3)
        export_routing_photo_purges_for_restore(self.org_id, limit=2)
        fence = [(True, FENCE_MANUAL), (False, None)]
        with (
            mock.patch("cya.routing.schema.fence_holder", side_effect=fence),
            self.assertRaises(ValueError),
        ):
            apply_photo_purges_before_restore_release(self.org_id, limit=2)
        # The first page was applied; the rest waits in the spool for a fenced rerun.
        self.assertEqual(
            len(pending_records(self.spool_root, "restore-purges", self.org_id, limit=10)), 1
        )

    def test_the_operator_archive_deletion_is_recorded_as_the_incident_files(self):
        from io import StringIO

        from cya.routing.management.commands.delete_deficiency_photo_archive_copy import Command
        from cya.routing.models import RoutingAuditEvent, RoutingPhotoPurgeArchiveDeletion

        self.purged_through_routing(1)
        marker = RoutingPhotoPurge.objects.using(ROUTING_ALIAS).get()
        module = "cya.routing.management.commands.delete_deficiency_photo_archive_copy"
        for result in ("deleted", "already_absent"):
            with mock.patch(f"{module}.delete_archive_object", return_value=result) as delete:
                Command(stdout=StringIO()).handle(
                    purge_id=str(marker.pk),
                    operation_id=str(uuid4()),
                    operator_label="Synthetic operator",
                )
            delete.assert_called_once_with(
                marker.agency_id, marker.file_identifier, kind=marker.file_kind
            )
        receipt = RoutingPhotoPurgeArchiveDeletion.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(receipt.audit_event.action, "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE")
        self.assertEqual(
            {
                key: receipt.audit_event.new_snapshot[key]
                for key in ("owner_kind", "incident_file_id", "file_kind")
            },
            {
                "owner_kind": OWNER,
                "incident_file_id": str(marker.photo_id),
                "file_kind": "PDF",
            },
        )
        retry = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(
            action="PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE_RETRY"
        )
        self.assertEqual(retry.new_snapshot["incident_file_id"], str(marker.photo_id))
        self.assertFalse(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action__startswith="DEFICIENCY_PHOTO_ARCHIVE_DELETE")
            .exists()
        )

    def test_a_photo_on_an_incident_is_exported_as_a_jpeg(self):
        self.purge(self.removed_file(kind="JPEG"))
        operation_id = str(PhotoPurgeOutbox.objects.get().operation_id)
        export_agency_purges(self.org_id)
        spooled = read_record(self.spool_root, "purges", self.org_id, operation_id)
        self.assertEqual((spooled["owner_kind"], spooled["file_kind"]), (OWNER, "JPEG"))

    def test_the_routing_reverse_guard_refuses_once_an_incident_marker_exists(self):
        from django.apps import apps as live_apps

        guard = importlib.import_module(
            "cya.routing.migrations.0008_routing_purge_owner"
        ).refuse_reverse_with_incident_markers
        editor = mock.Mock(connection=connections[ROUTING_ALIAS])
        guard(live_apps, editor)
        self.agency()
        self.purge(self.removed_file())
        export_agency_purges(self.org_id)
        record_spooled_purges()
        with self.assertRaises(RuntimeError):
            guard(live_apps, editor)


class IncidentFilePurgeReplayTests(IncidentFilePurgeCase):
    def assert_replayed(self, file_id, operation_id):
        purge = self.events(file_id)[-1]
        self.assertEqual(purge.event_type, "PURGE")
        self.assertIsNone(purge.actor_user_id)
        self.assertEqual(purge.service_identity, RESTORE_SERVICE)
        outbox = PhotoPurgeOutbox.objects.get(incident_file_id=file_id)
        self.assertEqual(str(outbox.source_operation_id), operation_id)
        self.assertEqual(outbox.request_actor_id, self.admin.pk)
        self.assertIsNone(outbox.actor_user_id)
        self.assertTrue(PhotoPurgeDelivery.objects.filter(outbox=outbox).exists())
        self.assertEqual(self.stored_names(), [])

    def test_a_removed_file_is_purged_by_the_restore_service(self):
        file_id = self.removed_file()
        operation_id, _payload = self.restore_record(file_id)
        self.assertEqual(self.apply_restore(), 1)
        self.assertEqual([event.event_type for event in self.events(file_id)], ["REMOVE", "PURGE"])
        self.assertEqual(self.events(file_id)[0].actor_user_id, self.admin.pk)
        self.assert_replayed(file_id, operation_id)

    def test_a_file_the_backup_still_shows_current_is_removed_then_purged(self):
        file_id = self.attach()
        operation_id, _payload = self.restore_record(file_id)
        self.assertEqual(self.apply_restore(), 1)
        removal, _purge = self.events(file_id)
        self.assertEqual(
            (removal.event_type, removal.service_identity), ("REMOVE", RESTORE_SERVICE)
        )
        self.assertIsNone(removal.actor_user_id)
        self.assert_replayed(file_id, operation_id)
        self.assertEqual(incident_files.current_files(PropertyIncident.objects.get()).count(), 0)

    def test_replay_finishes_after_the_agency_ends_inventory(self):
        # Core housekeeping (TEN-7): the fence must come down whatever modules the agency has.
        removed = self.removed_file()
        current = self.attach()
        replayed = [(removed, self.restore_record(removed)[0])]
        replayed.append((current, self.restore_record(current)[0]))
        with test_agency_modules(frozenset()):
            self.assertEqual(self.apply_restore(), 2)
        self.assertEqual([event.event_type for event in self.events(current)], ["REMOVE", "PURGE"])
        for file_id, operation_id in replayed:
            purge = self.events(file_id)[-1]
            self.assertEqual((purge.event_type, purge.service_identity), ("PURGE", RESTORE_SERVICE))
            outbox = PhotoPurgeOutbox.objects.get(incident_file_id=file_id)
            self.assertEqual(str(outbox.source_operation_id), operation_id)
        self.assertEqual(pending_records(self.spool_root, "restore-purges", self.org_id), [])

    def test_a_backup_from_before_the_upload_only_loses_the_local_copy(self):
        stored_file_id = str(uuid4())
        write_file(self.store_root, self.org.pk, stored_file_id, PDF, kind="PDF")
        self.restore_record(str(uuid4()), stored_file_id=stored_file_id)
        self.assertEqual(self.apply_restore(), 1)
        self.assertEqual(self.stored_names(), [])
        self.assertFalse(PhotoPurgeOutbox.objects.exists())

    def test_a_replay_runs_once_and_a_repeat_finds_it_done(self):
        file_id = self.removed_file()
        operation_id, payload = self.restore_record(file_id)
        self.assertEqual(self.apply_restore(), 1)
        self.assertEqual(self.apply_restore(), 0)
        write_record(self.spool_root, "restore-purges", self.org_id, operation_id, payload)
        self.assertEqual(self.apply_restore(), 1)
        self.assertEqual(PhotoPurgeOutbox.objects.count(), 1)
        self.assertEqual(len(self.events(file_id)), 2)

    def test_a_marker_that_differs_from_the_local_purge_is_refused(self):
        file_id = self.removed_file()
        self.purge(file_id)
        outbox = PhotoPurgeOutbox.objects.get()
        payload = {
            "organization_id": self.org_id,
            "source_operation_id": str(outbox.operation_id),
            "stored_file_id": str(outbox.stored_file_id),
            "photo_id": file_id,
            "owner_kind": OWNER,
            "file_kind": "PDF",
            "reason": "A different reason",
            "request_actor_id": str(self.admin.pk),
            "actor_roles_at_time": outbox.actor_roles_at_time,
            "recorded_at": outbox.recorded_at.isoformat(),
        }
        write_record(
            self.spool_root, "restore-purges", self.org_id, str(outbox.operation_id), payload
        )
        with self.assertRaisesRegex(ValueError, "conflicts with its local outbox"):
            self.apply_restore()


class IncidentFileRestoreTests(IncidentFilePurgeCase):
    def archived_file(self, kind="PDF"):
        file_id = self.attach(kind=kind)
        with mock.patch("cya.deficiencies.photo_lifecycle.archive_file"):
            archive_pending_photos(self.org_id)
        return file_id

    def lose_server_copies(self):
        """As after a restore whose backup holds no file store: only the database came back."""
        for path in Path(self.store_root).rglob("*"):
            if path.is_file():
                path.unlink()

    def restore(self, **kwargs):
        with mock.patch(
            "cya.inventory.incident_file_lifecycle.fetch_archive_file", return_value=PDF
        ) as fetched:
            report = restore_incident_copies(self.org_id, **kwargs)
        return report, fetched

    def test_the_restore_job_is_registered(self):
        self.assertIn(restore_incident_copies, registered_restore_jobs())

    def test_an_open_incident_gets_its_server_copy_back_once(self):
        file_id = self.archived_file()
        self.lose_server_copies()
        report, fetched = self.restore()
        self.assertEqual((report.restored, report.errors), (1, 0))
        self.assertTrue(fetched.call_args.args[0].endswith(".pdf"))
        self.assertEqual(len(self.stored_names()), 1)
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=self.stored_file_id(file_id),
                event_type=StoredFileEvent.SERVER_COPY_RESTORED,
            ).exists()
        )
        report, fetched = self.restore()
        self.assertEqual((report.restored, report.already), (0, 1))
        fetched.assert_not_called()

    def test_a_copy_the_retention_command_removed_is_never_fetched_again(self):
        # An incident is resolved once, so a retention removal is final for its files: a run whose
        # clock still puts the incident inside the window skips the file, and retention then has
        # nothing left to remove.
        self.archived_file()
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        resolved_at = PropertyIncident.objects.get().resolved_at
        later = resolved_at + timedelta(days=31)
        self.assertEqual(remove_expired_incident_copies(self.org_id, now=later).removed, 1)
        report, fetched = self.restore(now=resolved_at + timedelta(days=29))
        self.assertEqual((report.restored, report.errors, report.skipped), (0, 0, 1))
        fetched.assert_not_called()
        self.assertEqual(self.stored_names(), [])
        retention = remove_expired_incident_copies(self.org_id, now=later)
        self.assertEqual((retention.removed, retention.errors), (0, 0))

    def test_server_copies_come_back_after_the_agency_ends_inventory(self):
        # Core housekeeping (TEN-7): the restore command runs whatever modules the agency has.
        self.archived_file()
        self.lose_server_copies()
        with test_agency_modules(frozenset()):
            report, _fetched = self.restore()
        self.assertEqual((report.restored, report.errors), (1, 0))
        self.assertEqual(len(self.stored_names()), 1)

    def test_repeated_bounded_runs_reach_every_file(self):
        for _ in range(3):
            self.attach()
        with mock.patch("cya.deficiencies.photo_lifecycle.archive_file"):
            archive_pending_photos(self.org_id)
        self.lose_server_copies()
        with mock.patch("cya.inventory.incident_file_lifecycle.RESTORE_SCAN", 2):
            first, _fetched = self.restore()
            second, _fetched = self.restore()
            third, fetched = self.restore()
        self.assertEqual((first.restored, first.errors), (2, 0))
        self.assertEqual((second.restored, second.errors), (1, 0))
        self.assertEqual((third.restored, third.already), (0, 2))
        fetched.assert_not_called()
        self.assertEqual(len(self.stored_names()), 3)
        cursor = Path(self.state_root, self.org_id, "restore-cursor")
        self.assertEqual(len(list(cursor.glob("*.json"))), 1)

    def test_a_server_copy_that_does_not_match_is_replaced(self):
        file_id = self.archived_file()
        (stored,) = [path for path in Path(self.store_root).rglob("*") if path.is_file()]
        stored.write_bytes(PDF + b"\n%synthetic damage\n")
        report, fetched = self.restore()
        self.assertEqual((report.restored, report.errors), (1, 0))
        fetched.assert_called_once()
        self.assertEqual(stored.read_bytes(), PDF)
        self.assertTrue(
            StoredFileEvent.objects.filter(
                stored_file_id=self.stored_file_id(file_id),
                event_type=StoredFileEvent.SERVER_COPY_RESTORED,
            ).exists()
        )

    def test_a_purged_file_is_never_fetched_again(self):
        file_id = self.archived_file()
        self.remove(file_id)
        self.purge(file_id)
        self.lose_server_copies()
        report, fetched = self.restore()
        self.assertEqual(report.restored, 0)
        fetched.assert_not_called()
        self.assertEqual(self.stored_names(), [])

    def test_only_incidents_resolved_in_the_last_30_days_are_restored(self):
        self.archived_file()
        self.resolve(self.incident_id, "AVAILABLE", reason="Synthetic")
        resolved_at = PropertyIncident.objects.get().resolved_at
        self.lose_server_copies()
        report, fetched = self.restore(now=resolved_at + timedelta(days=31))
        self.assertEqual(report.restored, 0)
        fetched.assert_not_called()
        report, _fetched = self.restore(now=resolved_at + timedelta(days=10))
        self.assertEqual(report.restored, 1)

    def test_a_photo_is_restored_as_a_jpeg(self):
        self.archived_file(kind="JPEG")
        self.lose_server_copies()
        with mock.patch(
            "cya.inventory.incident_file_lifecycle.fetch_archive_file", return_value=JPEG
        ):
            report = restore_incident_copies(self.org_id)
        self.assertEqual(report.restored, 1)
        self.assertTrue(self.stored_names()[0].endswith(".jpg"))
