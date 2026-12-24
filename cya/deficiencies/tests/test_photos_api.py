"""Private deficiency photo upload, replay and fail-closed HTTP behavior (#343)."""

import json
import tempfile
from contextlib import nullcontext
from datetime import timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import UUID, uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.test import override_settings
from django.utils import timezone

from cya.authorization.persistence import current_role_codes
from cya.core.models import CommandReceipt
from cya.deficiencies import photos_api
from cya.deficiencies.models import (
    Deficiency,
    DeficiencyPhoto,
    DeficiencyPhotoEvent,
    DeficiencyProjection,
    PhotoPurgeDelivery,
    PhotoPurgeOutbox,
    StoredFile,
    StoredFileEvent,
)
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable
from cya.deficiencies.photo_lifecycle import (
    archive_pending_photos,
    remove_expired_server_copies,
    restore_open_server_copies,
)
from cya.deficiencies.photo_processing import PhotoScanUnavailable
from cya.deficiencies.photo_purge_spool import write_record
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.tests.support import DeficiencyCase
from cya.routing.modules import test_agency_modules
from cya.routing.schema import FENCE_MANUAL
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


@override_settings(**real_collaborator_settings())
@override_settings(CYA_CLAMD_SOCKET="clamd", CYA_PHOTO_DECODE_SOCKET="decoder")
class DeficiencyPhotoApiTests(RoutingAuditCleanup, DeficiencyCase):
    def make_org(self):
        self.harness = RoleHttpHarness()
        return self.harness.org

    def setUp(self):
        super().setUp()
        processor = mock.patch(
            "cya.deficiencies.photos_api.process_upload",
            return_value=(b"\xff\xd8\xffsynthetic JPEG\xff\xd9", 640, 480),
        )
        processor.start()
        self.addCleanup(processor.stop)
        self.client, self.user = self.harness.sign_in("photo-crew-http")
        self.client.get("/")
        self.csrf = self.client.cookies["csrftoken"].value
        report = {
            "operation_id": str(uuid4()),
            "vehicle_id": str(self.vehicle.pk),
            "target": {"item_id": str(self.suction.pk)},
            **self.new_fields(),
        }
        response = self.client.post(
            "/api/v1/deficiencies",
            data=json.dumps(report),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.deficiency_id = response.json()["result"]["deficiency_id"]

    def upload(self, operation_id, content=b"synthetic source"):
        return self.client.post(
            f"/api/v1/deficiencies/{self.deficiency_id}/photos",
            data={
                "operation_id": operation_id,
                "photo": SimpleUploadedFile("untrusted-name.bin", content),
            },
            HTTP_X_CSRFTOKEN=self.csrf,
        )

    def _removed_photo_for_restore(self, *, store_root=None):
        content = b"\xff\xd8\xffsynthetic restore photo\xff\xd9"
        with (
            mock.patch(
                "cya.deficiencies.photos_api.process_upload",
                return_value=(content, 640, 480),
            ),
        ):
            if store_root is None:
                uploaded = self.upload(str(uuid4()), content)
            else:
                with override_settings(CYA_PHOTO_STORE_ROOT=store_root):
                    uploaded = self.upload(str(uuid4()), content)
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        photo = DeficiencyPhoto.objects.get()
        removed = self.client.post(
            f"/api/v1/deficiencies/{self.deficiency_id}/photos/{photo.pk}/removals",
            data=json.dumps({"operation_id": str(uuid4()), "reason": "Synthetic removal"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(removed.status_code, 201, removed.content)
        return photo

    def _admin_for_restore(self):
        # ChecklistCase already bootstraps the fixture Administrator. Signing in as that
        # account avoids attempting a second first-Administrator bootstrap for the organization.
        client, admin = self.harness.sign_in("admin")
        return client, admin, client.cookies["csrftoken"].value

    def _run_photo_job(self, job, *, store_root, modules=None, **kwargs):
        organization_id = str(self.user.organization_id)
        with (
            override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
            ),
            test_agency_modules(modules) if modules is not None else nullcontext(),
        ):
            return job(organization_id, **kwargs)

    def _request_purge(self, client, csrf, photo, operation_id, reason):
        return client.post(
            f"/api/v1/deficiencies/{self.deficiency_id}/photos/{photo.pk}/purges",
            data=json.dumps({"operation_id": operation_id, "reason": reason}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
        )

    def _restore_payload(self, photo, operation_id, admin, *, reason, recorded_at=None, roles=None):
        return {
            "organization_id": str(self.user.organization_id),
            "source_operation_id": operation_id,
            "stored_file_id": str(photo.stored_file_id),
            "photo_id": str(photo.pk),
            "reason": reason,
            "request_actor_id": str(admin.pk),
            "actor_roles_at_time": list(roles or current_role_codes(admin)),
            "recorded_at": (recorded_at or timezone.now()).isoformat(),
        }

    def _write_restore_record(
        self, spool_root, photo, operation_id, admin, *, reason, recorded_at=None, roles=None
    ):
        write_record(
            spool_root,
            "restore-purges",
            str(self.user.organization_id),
            operation_id,
            self._restore_payload(
                photo,
                operation_id,
                admin,
                reason=reason,
                recorded_at=recorded_at,
                roles=roles,
            ),
        )

    def _apply_restore_records(self):
        from cya.deficiencies.photo_purge import apply_photo_purges_before_restore_release

        organization_id = str(self.user.organization_id)
        with mock.patch(
            "cya.routing.schema.fence_holder",
            return_value=(True, FENCE_MANUAL),
        ):
            return apply_photo_purges_before_restore_release(organization_id)

    def test_restore_record_failure_after_purge_does_not_recreate_server_copy(self):
        from contextlib import nullcontext

        from cya.deficiencies.photo_lifecycle import _restore_one, archive_pending_photos

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore(store_root=store_root)
                with mock.patch(
                    "cya.deficiencies.photo_lifecycle.archive_file",
                    return_value="photos:bucket/prefix/purged.jpg",
                ):
                    archived = self._run_photo_job(archive_pending_photos, store_root=store_root)
                self.assertEqual((archived.archived, archived.errors), (1, 0))

                admin_client, _admin, admin_csrf = self._admin_for_restore()
                purge = self._request_purge(
                    admin_client,
                    admin_csrf,
                    photo,
                    str(uuid4()),
                    "Synthetic race purge",
                )
                self.assertEqual(purge.status_code, 202, purge.content)
                delete_file(store_root, self.user.organization_id, photo.stored_file_id)
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))

                with (
                    mock.patch(
                        "cya.deficiencies.photo_lifecycle.fetch_archive_file",
                        return_value=b"\xff\xd8\xffsynthetic restore photo\xff\xd9",
                    ),
                    mock.patch(
                        "cya.deficiencies.photo_lifecycle.run_command",
                        side_effect=DatabaseError("synthetic restore receipt failure"),
                    ),
                    mock.patch(
                        "cya.deficiencies.photo_lifecycle.write_file", wraps=write_file
                    ) as write,
                ):
                    outcome = _restore_one(
                        str(self.user.organization_id), str(photo.stored_file_id)
                    )

                self.assertEqual(outcome, "error")
                write.assert_not_called()
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))

                from cya.deficiencies.management.commands import sweep_deficiency_photo_orphans
                from cya.deficiencies.management.commands.sweep_deficiency_photo_orphans import (
                    Command as SweepCommand,
                )
                from cya.deficiencies.photo_lifecycle import cleanup_purged_server_copies
                from cya.deficiencies.photo_purge import (
                    acknowledge_agency_purges,
                    export_agency_purges,
                    record_spooled_purges,
                )
                from cya.routing.context import ROUTING_ALIAS
                from cya.routing.models import Agency
                from cya.routing.names import database_name

                Agency.objects.using(ROUTING_ALIAS).create(
                    id=self.user.organization_id,
                    name="Synthetic photo purge agency",
                    database_name=database_name(str(self.user.organization_id)),
                )
                organization_id = str(self.user.organization_id)
                export_agency_purges(organization_id, limit=10)
                record_report = record_spooled_purges(limit=10)
                self.assertEqual((record_report.recorded, record_report.errors), (1, 0))
                self.assertEqual(
                    acknowledge_agency_purges(organization_id, limit=10).acknowledged, 1
                )
                cleanup_report = cleanup_purged_server_copies(organization_id, limit=10)
                self.assertEqual(cleanup_report.removed, 1)

                write_file(
                    store_root,
                    self.user.organization_id,
                    photo.stored_file_id,
                    b"\xff\xd8\xffsynthetic restore photo\xff\xd9",
                )
                with mock.patch.object(
                    sweep_deficiency_photo_orphans, "use_agency", return_value=nullcontext()
                ):
                    with self.assertRaisesRegex(CommandError, "0 orphaned and 1 purged"):
                        SweepCommand().handle(
                            organization_id=str(self.user.organization_id),
                            limit=100,
                        )
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))

    def test_restore_replay_creates_service_attributed_purge_rows(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore()
                admin_client, admin, _csrf = self._admin_for_restore()
                operation_id = str(uuid4())
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason="Synthetic restore purge",
                )

                self.assertEqual(self._apply_restore_records(), 1)

                event = DeficiencyPhotoEvent.objects.get(
                    photo=photo, event_type=DeficiencyPhotoEvent.PURGE
                )
                outbox = PhotoPurgeOutbox.objects.get(photo_id=photo.pk)
                self.assertIsNone(event.actor_user_id)
                self.assertEqual(event.service_identity, "worker.photo_purge_restore")
                self.assertEqual(event.job_key, outbox.command.job_key)
                self.assertIsNone(outbox.actor_user_id)
                self.assertEqual(outbox.service_identity, "worker.photo_purge_restore")
                self.assertEqual(outbox.request_actor_id, admin.pk)
                self.assertTrue(PhotoPurgeDelivery.objects.filter(outbox=outbox).exists())
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))
                listed = admin_client.get(f"/api/v1/deficiencies/{self.deficiency_id}/photos")
                self.assertEqual(listed.status_code, 200, listed.content)
                purge = listed.json()["removed"][0]["purge"]
                self.assertEqual(purge["by"]["display_name"], "Restore process")
                self.assertEqual(purge["by"]["service_identity"], "worker.photo_purge_restore")
                self.assertEqual(purge["requested_by"]["id"], str(admin.pk))

    def test_troubleshooting_photo_list_does_not_show_removed_photos(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        photo = self._removed_photo_for_restore(store_root=store.name)
        admin_client, _admin, admin_csrf = self._admin_for_restore()
        purge = self._request_purge(
            admin_client,
            admin_csrf,
            photo,
            str(uuid4()),
            "Sensitive purge reason",
        )
        self.assertEqual(purge.status_code, 202, purge.content)

        with mock.patch.object(photos_api, "_is_troubleshooting", return_value=True):
            response = self.client.get(f"/api/v1/deficiencies/{self.deficiency_id}/photos")

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["images_withheld"], True)
        self.assertEqual(body["removed"], [])
        self.assertEqual(body["removed_total"], 0)
        self.assertIsNone(body["removed_next_cursor"])
        self.assertFalse(body["removed_has_more"])
        self.assertEqual(body["photos"], [])
        self.assertNotIn("Sensitive purge reason", response.content.decode())

    def test_restore_replay_existing_outbox_only_adds_delivery(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore()
                admin_client, admin, admin_csrf = self._admin_for_restore()
                operation_id = str(uuid4())
                reason = "Synthetic existing purge"
                response = self._request_purge(
                    admin_client, admin_csrf, photo, operation_id, reason
                )
                self.assertEqual(response.status_code, 202, response.content)
                outbox = PhotoPurgeOutbox.objects.get(photo_id=photo.pk)
                event_count = DeficiencyPhotoEvent.objects.filter(photo=photo).count()
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason=reason,
                    recorded_at=outbox.recorded_at,
                    roles=outbox.actor_roles_at_time,
                )

                self.assertEqual(self._apply_restore_records(), 1)

                self.assertEqual(
                    DeficiencyPhotoEvent.objects.filter(photo=photo).count(), event_count
                )
                self.assertEqual(PhotoPurgeOutbox.objects.filter(photo_id=photo.pk).count(), 1)
                self.assertTrue(PhotoPurgeDelivery.objects.filter(outbox=outbox).exists())

    def test_restore_replay_conflict_is_refused(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore()
                admin_client, admin, admin_csrf = self._admin_for_restore()
                operation_id = str(uuid4())
                response = self._request_purge(
                    admin_client,
                    admin_csrf,
                    photo,
                    operation_id,
                    "Original reason",
                )
                self.assertEqual(response.status_code, 202, response.content)
                outbox = PhotoPurgeOutbox.objects.get(photo_id=photo.pk)
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason="Conflicting reason",
                    recorded_at=outbox.recorded_at,
                    roles=outbox.actor_roles_at_time,
                )

                with self.assertRaisesRegex(ValueError, "conflicts with its local outbox"):
                    self._apply_restore_records()

                self.assertFalse(PhotoPurgeDelivery.objects.filter(outbox=outbox).exists())

    def test_restore_replay_records_removal_for_photo_from_after_backup(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                content = b"\xff\xd8\xffsynthetic active photo\xff\xd9"
                with mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(content, 640, 480),
                ):
                    response = self.upload(str(uuid4()), content)
                self.assertEqual(response.status_code, 201, response.content)
                photo = DeficiencyPhoto.objects.get()
                _client, admin, _csrf = self._admin_for_restore()
                operation_id = str(uuid4())
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason="Invalid active photo purge",
                )

                self.assertEqual(self._apply_restore_records(), 1)

                events = list(DeficiencyPhotoEvent.objects.filter(photo=photo).order_by("sequence"))
                self.assertEqual(
                    [event.event_type for event in events],
                    [DeficiencyPhotoEvent.REMOVE, DeficiencyPhotoEvent.PURGE],
                )
                self.assertEqual(events[0].service_identity, "worker.photo_purge_restore")
                self.assertIsNone(events[0].actor_user_id)
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))
                listed = _client.get(f"/api/v1/deficiencies/{self.deficiency_id}/photos")
                self.assertEqual(listed.status_code, 200, listed.content)
                removed = listed.json()["removed"][0]
                self.assertEqual(removed["state"], "PURGED")
                self.assertEqual(
                    removed["removal"]["by"]["service_identity"],
                    "worker.photo_purge_restore",
                )

    def test_restore_replay_finishes_after_the_agency_ends_ambulance_checks(self):
        # Core housekeeping (TEN-7): the implied removal and the purge run with no modules, so
        # the fence can come down.
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                content = b"\xff\xd8\xffsynthetic active photo\xff\xd9"
                with mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(content, 640, 480),
                ):
                    response = self.upload(str(uuid4()), content)
                self.assertEqual(response.status_code, 201, response.content)
                photo = DeficiencyPhoto.objects.get()
                _client, admin, _csrf = self._admin_for_restore()
                self._write_restore_record(
                    spool_root, photo, str(uuid4()), admin, reason="Synthetic restore purge"
                )
                with test_agency_modules(frozenset()):
                    self.assertEqual(self._apply_restore_records(), 1)
                self.assertEqual(
                    list(
                        DeficiencyPhotoEvent.objects.filter(photo=photo)
                        .order_by("sequence")
                        .values_list("event_type", flat=True)
                    ),
                    [DeficiencyPhotoEvent.REMOVE, DeficiencyPhotoEvent.PURGE],
                )
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))

    def test_restore_replay_deletes_file_when_backup_has_no_photo_row(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                _client, admin, _csrf = self._admin_for_restore()
                photo = SimpleNamespace(pk=str(uuid4()), stored_file_id=str(uuid4()))
                operation_id = str(uuid4())
                write_file(
                    store_root,
                    self.user.organization_id,
                    photo.stored_file_id,
                    b"\xff\xd8\xffsynthetic restored copy\xff\xd9",
                )
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason="Purge after restored snapshot",
                )

                self.assertEqual(self._apply_restore_records(), 1)
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))
                self.assertEqual(DeficiencyPhoto.objects.count(), 0)

    def test_restore_replay_twice_is_idempotent(self):
        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore()
                _client, admin, _csrf = self._admin_for_restore()
                operation_id = str(uuid4())
                self._write_restore_record(
                    spool_root,
                    photo,
                    operation_id,
                    admin,
                    reason="Synthetic idempotent restore purge",
                )

                organization_id = str(self.user.organization_id)
                write_record(spool_root, "acks", organization_id, operation_id, {})
                write_record(spool_root, "purges", organization_id, operation_id, {})
                self.assertEqual(self._apply_restore_records(), 1)
                from cya.deficiencies.photo_purge_spool import pending_records

                self.assertEqual(pending_records(spool_root, "acks", organization_id), [])
                self.assertEqual(pending_records(spool_root, "purges", organization_id), [])
                self.assertEqual(self._apply_restore_records(), 0)
                self.assertEqual(
                    DeficiencyPhotoEvent.objects.filter(
                        photo=photo, event_type=DeficiencyPhotoEvent.PURGE
                    ).count(),
                    1,
                )
                self.assertEqual(PhotoPurgeOutbox.objects.filter(photo_id=photo.pk).count(), 1)
                self.assertEqual(
                    PhotoPurgeDelivery.objects.filter(outbox__photo_id=photo.pk).count(), 1
                )

    def test_acknowledgment_skips_missing_outbox_and_continues(self):
        from cya.deficiencies.photo_purge import (
            acknowledge_agency_purges,
            export_agency_purges,
            record_spooled_purges,
        )
        from cya.deficiencies.photo_purge_spool import pending_records, read_record
        from cya.routing.context import ROUTING_ALIAS
        from cya.routing.models import Agency
        from cya.routing.names import database_name

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photo = self._removed_photo_for_restore(store_root=store_root)
                admin_client, _admin, admin_csrf = self._admin_for_restore()
                purge = self._request_purge(
                    admin_client, admin_csrf, photo, str(uuid4()), "Synthetic purge"
                )
                self.assertEqual(purge.status_code, 202, purge.content)
                organization_id = str(self.user.organization_id)
                Agency.objects.using(ROUTING_ALIAS).create(
                    id=organization_id,
                    name="Synthetic photo purge agency",
                    database_name=database_name(organization_id),
                )
                export_agency_purges(organization_id, limit=10)
                self.assertEqual(record_spooled_purges(limit=10).recorded, 1)

                _agency, operation_id, _path = pending_records(
                    spool_root, "acks", organization_id, limit=10
                )[0]
                orphan_operation_id = str(uuid4())
                orphan = read_record(spool_root, "acks", organization_id, operation_id)
                orphan["operation_id"] = orphan_operation_id
                orphan["outbox_id"] = str(uuid4())
                write_record(spool_root, "acks", organization_id, orphan_operation_id, orphan)

                report = acknowledge_agency_purges(organization_id, limit=10)

                self.assertEqual(report.acknowledged, 1)
                self.assertEqual(report.skipped, 1)

    def test_restore_export_refuses_unsent_purge_spool(self):
        from cya.deficiencies.photo_purge import export_routing_photo_purges_for_restore

        organization_id = str(self.user.organization_id)
        with tempfile.TemporaryDirectory() as spool_root:
            with override_settings(CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root):
                write_record(spool_root, "purges", organization_id, str(uuid4()), {})
                with self.assertRaisesRegex(ValueError, "purge spool must be empty"):
                    export_routing_photo_purges_for_restore(organization_id)

    def test_purge_cleanup_advances_past_server_copies_already_removed(self):
        from cya.deficiencies.photo_lifecycle import cleanup_purged_server_copies
        from cya.deficiencies.photo_purge import (
            acknowledge_agency_purges,
            export_agency_purges,
            record_spooled_purges,
        )
        from cya.routing.context import ROUTING_ALIAS
        from cya.routing.models import Agency
        from cya.routing.names import database_name

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=store_root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
            ):
                photos = []
                for _ in range(2):
                    upload = self.upload(str(uuid4()))
                    self.assertEqual(upload.status_code, 201, upload.content)
                    photo = DeficiencyPhoto.objects.get(operation_id=upload.json()["operation_id"])
                    remove = self.client.post(
                        f"/api/v1/deficiencies/{self.deficiency_id}/photos/{photo.pk}/removals",
                        data=json.dumps(
                            {"operation_id": str(uuid4()), "reason": "Synthetic removal"}
                        ),
                        content_type="application/json",
                        HTTP_X_CSRFTOKEN=self.csrf,
                    )
                    self.assertEqual(remove.status_code, 201, remove.content)
                    photos.append(photo)

                admin_client, admin, admin_csrf = self._admin_for_restore()
                for photo in photos:
                    purge = self._request_purge(
                        admin_client,
                        admin_csrf,
                        photo,
                        str(uuid4()),
                        "Synthetic purge",
                    )
                    self.assertEqual(purge.status_code, 202, purge.content)

                organization_id = str(self.user.organization_id)
                Agency.objects.using(ROUTING_ALIAS).create(
                    id=organization_id,
                    name="Synthetic photo purge agency",
                    database_name=database_name(organization_id),
                )
                export_agency_purges(organization_id, limit=10)
                record_report = record_spooled_purges(limit=10)
                self.assertEqual((record_report.recorded, record_report.errors), (2, 0))
                self.assertEqual(
                    acknowledge_agency_purges(organization_id, limit=10).acknowledged, 2
                )

                first = cleanup_purged_server_copies(organization_id, limit=1)
                second = cleanup_purged_server_copies(organization_id, limit=1)
                self.assertEqual(first.removed, 1)
                self.assertEqual(second.removed, 1)
                self.assertFalse(list(Path(store_root).rglob("*.jpg")))

    def test_upload_replay_keeps_one_record_and_one_private_file(self):
        jpeg = b"\xff\xd8\xffsynthetic\xff\xd9"
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.original_upload_sha256",
                    return_value="a" * 64,
                ),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                operation_id = str(uuid4())
                first = self.upload(operation_id)
                replay = self.upload(operation_id)

            self.assertEqual((first.status_code, replay.status_code), (201, 201))
            self.assertEqual(first.json()["result"], replay.json()["result"])
            self.assertEqual(DeficiencyPhoto.objects.count(), 1)
            self.assertEqual(StoredFile.objects.count(), 1)
            self.assertTrue(Path(root, UUID(str(self.user.organization_id)).hex).is_dir())
            files = list(Path(root).rglob("*.jpg"))
            self.assertEqual(len(files), 1)
            self.assertEqual(Deficiency.objects.count(), 1)
            with self.assertRaises(DatabaseError), transaction.atomic():
                StoredFile.objects.filter(pk=DeficiencyPhoto.objects.get().stored_file_id).update(
                    width=1
                )

    def test_replayed_upload_cleanup_failure_is_left_to_orphan_sweep(self):
        jpeg = b"\xff\xd8\xffsynthetic replay cleanup\xff\xd9"
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                operation_id = str(uuid4())
                first = self.upload(operation_id)
                with mock.patch(
                    "cya.deficiencies.photos_api.delete_file",
                    side_effect=PhotoStoreError("synthetic disk error"),
                ):
                    replay = self.upload(operation_id)

            self.assertEqual((first.status_code, replay.status_code), (201, 201))
            self.assertEqual(DeficiencyPhoto.objects.count(), 1)
            self.assertEqual(len(list(Path(root).rglob("*.jpg"))), 2)

    def test_malformed_photo_image_ids_return_not_found(self):
        response = self.client.get(
            f"/api/v1/deficiencies/{self.deficiency_id}/photos/not-a-uuid/image"
        )
        self.assertEqual((response.status_code, response.json()["code"]), (404, "NOT_FOUND"))

    def test_scanner_failure_stores_neither_metadata_nor_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.original_upload_sha256",
                    return_value="b" * 64,
                ),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    side_effect=PhotoScanUnavailable("scanner unavailable"),
                ),
            ):
                response = self.upload(str(uuid4()))

            self.assertEqual(
                (response.status_code, response.json()["code"]),
                (503, "SCAN_UNAVAILABLE"),
            )
            self.assertEqual(DeficiencyPhoto.objects.count(), 0)
            self.assertEqual(StoredFile.objects.count(), 0)
            self.assertEqual(list(Path(root).rglob("*.jpg")), [])

    def test_archive_job_rechecks_purge_after_candidate_selection(self):
        from cya.deficiencies import photo_lifecycle

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root):
                photo = self._removed_photo_for_restore(store_root=store_root)
                admin_client, _admin, admin_csrf = self._admin_for_restore()
                original_archive_one = photo_lifecycle._archive_one

                def purge_then_archive(organization_id, stored_file_id):
                    response = self._request_purge(
                        admin_client, admin_csrf, photo, str(uuid4()), "Race purge"
                    )
                    self.assertEqual(response.status_code, 202, response.content)
                    return original_archive_one(organization_id, stored_file_id)

                with (
                    mock.patch.object(
                        photo_lifecycle, "_archive_one", side_effect=purge_then_archive
                    ),
                    mock.patch("cya.deficiencies.photo_lifecycle.archive_file") as archive,
                ):
                    report = self._run_photo_job(archive_pending_photos, store_root=store_root)

            self.assertEqual((report.archived, report.skipped, report.errors), (0, 1, 0))
            archive.assert_not_called()
            self.assertFalse(
                StoredFileEvent.objects.filter(
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.ARCHIVED,
                ).exists()
            )

    def test_completed_archive_is_not_reported_as_a_late_upload_after_purge(self):
        from cya.deficiencies.photo_purge import export_agency_purges, record_spooled_purges
        from cya.routing.context import ROUTING_ALIAS
        from cya.routing.management.commands.delete_deficiency_photo_archive_copy import (
            Command as DeleteArchiveCommand,
        )
        from cya.routing.models import Agency, RoutingAuditEvent, RoutingPhotoPurge
        from cya.routing.names import database_name

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root):
                photo = self._removed_photo_for_restore(store_root=store_root)
                with mock.patch(
                    "cya.deficiencies.photo_lifecycle.archive_file",
                    return_value="photos:bucket/prefix/completed.jpg",
                ):
                    archived = self._run_photo_job(archive_pending_photos, store_root=store_root)
                self.assertEqual((archived.archived, archived.errors), (1, 0))

                admin_client, _admin, admin_csrf = self._admin_for_restore()
                response = self._request_purge(
                    admin_client, admin_csrf, photo, str(uuid4()), "Normal purge after archive"
                )
                self.assertEqual(response.status_code, 202, response.content)
                organization_id = str(self.user.organization_id)
                Agency.objects.using(ROUTING_ALIAS).create(
                    id=organization_id,
                    name="Synthetic normally archived purge agency",
                    database_name=database_name(organization_id),
                )
                export_agency_purges(organization_id, limit=10)
                self.assertEqual(record_spooled_purges(limit=10).recorded, 1)
                purge = RoutingPhotoPurge.objects.using(ROUTING_ALIAS).get(
                    agency_id=organization_id,
                    file_identifier=photo.stored_file_id,
                )
                with mock.patch(
                    "cya.routing.management.commands.delete_deficiency_photo_archive_copy."
                    "delete_archive_object",
                    return_value="deleted",
                ):
                    DeleteArchiveCommand(stdout=StringIO()).handle(
                        purge_id=str(purge.pk),
                        operation_id=str(uuid4()),
                        operator_label="synthetic operator",
                    )

                report = self._run_photo_job(archive_pending_photos, store_root=store_root)
                self.assertEqual((report.errors, report.late_archive_cleanups), (0, []))
                self.assertFalse(
                    RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                    .filter(
                        action="DEFICIENCY_PHOTO_ARCHIVE_LATE_UPLOAD",
                        target_id=photo.stored_file_id,
                    )
                    .exists()
                )

    def test_archive_upload_that_loses_to_purge_is_reported_until_deleted(self):
        from cya.deficiencies import photo_lifecycle
        from cya.deficiencies.photo_lifecycle import (
            ARCHIVE_CLEANUP_COMMAND,
            ARCHIVE_INTENT_COMMAND,
        )
        from cya.deficiencies.photo_purge import export_agency_purges, record_spooled_purges
        from cya.routing.context import ROUTING_ALIAS
        from cya.routing.management.commands.delete_deficiency_photo_archive_copy import (
            Command as DeleteArchiveCommand,
        )
        from cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions import (
            Command as PendingArchiveCommand,
        )
        from cya.routing.models import Agency, RoutingPhotoPurge
        from cya.routing.names import database_name

        with (
            tempfile.TemporaryDirectory() as store_root,
            tempfile.TemporaryDirectory() as spool_root,
        ):
            with override_settings(CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root):
                photo = self._removed_photo_for_restore(store_root=store_root)
                admin_client, _admin, admin_csrf = self._admin_for_restore()
                organization_id = str(self.user.organization_id)
                Agency.objects.using(ROUTING_ALIAS).create(
                    id=organization_id,
                    name="Synthetic late archive purge agency",
                    database_name=database_name(organization_id),
                )

                def crash_after_upload_then_purge(
                    organization_id, stored_file_id, _content, _content_hash, *, kind="JPEG"
                ):
                    self.assertTrue(
                        CommandReceipt.objects.filter(
                            command_type=ARCHIVE_INTENT_COMMAND,
                            response_body__stored_file_id=stored_file_id,
                            response_body__code="PHOTO_ARCHIVE_UPLOAD_INTENDED",
                        ).exists()
                    )
                    response = self._request_purge(
                        admin_client, admin_csrf, photo, str(uuid4()), "Race during archive upload"
                    )
                    self.assertEqual(response.status_code, 202, response.content)
                    export_agency_purges(organization_id, limit=10)
                    self.assertEqual(record_spooled_purges(limit=10).recorded, 1)
                    photo_lifecycle.archive_object_id(organization_id, stored_file_id)
                    raise SystemExit("simulated archive worker termination after object write")

                with (
                    mock.patch(
                        "cya.deficiencies.photo_lifecycle.archive_file",
                        side_effect=crash_after_upload_then_purge,
                    ) as archive,
                ):
                    with self.assertRaisesRegex(SystemExit, "simulated archive worker termination"):
                        self._run_photo_job(archive_pending_photos, store_root=store_root)
                    report = self._run_photo_job(archive_pending_photos, store_root=store_root)

                self.assertEqual((report.archived, report.skipped, report.errors), (0, 0, 0))
                self.assertEqual(len(report.late_archive_cleanups), 1)
                purge = RoutingPhotoPurge.objects.using(ROUTING_ALIAS).get(
                    agency_id=organization_id,
                    file_identifier=photo.stored_file_id,
                )
                self.assertEqual(
                    report.late_archive_cleanups,
                    [(str(purge.pk), str(photo.stored_file_id))],
                )
                archive.assert_called_once()
                self.assertFalse(
                    StoredFileEvent.objects.filter(
                        stored_file_id=photo.stored_file_id,
                        event_type=StoredFileEvent.ARCHIVED,
                    ).exists()
                )
                before_delete = StringIO()
                PendingArchiveCommand(stdout=before_delete).handle(max_age_minutes=15, limit=1000)
                self.assertIn("pending_archive_deletions=1", before_delete.getvalue())
                self.assertIn("reason=late_archive_upload", before_delete.getvalue())

                with mock.patch(
                    "cya.routing.management.commands.delete_deficiency_photo_archive_copy."
                    "delete_archive_object",
                    return_value="deleted",
                ):
                    DeleteArchiveCommand(stdout=StringIO()).handle(
                        purge_id=str(purge.pk),
                        operation_id=str(uuid4()),
                        operator_label="synthetic operator",
                    )

                after_delete = StringIO()
                PendingArchiveCommand(stdout=after_delete).handle(max_age_minutes=15, limit=1000)
                self.assertIn("pending_archive_deletions=0", after_delete.getvalue())

                resolved = self._run_photo_job(archive_pending_photos, store_root=store_root)
                self.assertEqual(resolved.late_archive_cleanups, [])
                self.assertEqual(
                    CommandReceipt.objects.filter(
                        command_type=ARCHIVE_CLEANUP_COMMAND,
                        response_body__code="PHOTO_LATE_ARCHIVE_CLEANUP_CONFIRMED",
                    ).count(),
                    1,
                )

    def test_archived_image_fallback_does_not_recreate_server_copy(self):
        jpeg = b"\xff\xd8\xffsynthetic archived image\xff\xd9"
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.original_upload_sha256",
                    return_value="c" * 64,
                ),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                upload = self.upload(str(uuid4()))
            self.assertEqual(upload.status_code, 201, upload.content)
            photo = DeficiencyPhoto.objects.get()
            with mock.patch(
                "cya.deficiencies.photo_lifecycle.archive_file",
                return_value="photos:bucket/prefix/archive.jpg",
            ):
                report = self._run_photo_job(archive_pending_photos, store_root=root)
            self.assertEqual(report.archived, 1)
            self.assertEqual(
                StoredFileEvent.objects.get().event_type,
                StoredFileEvent.ARCHIVED,
            )
            self.assertTrue(delete_file(root, self.user.organization_id, photo.stored_file_id))
            with mock.patch("cya.deficiencies.photos_api.fetch_archive_file", return_value=jpeg):
                response = self.client.get(
                    f"/api/v1/deficiencies/{self.deficiency_id}/photos/{photo.pk}/image"
                )
            self.assertEqual((response.status_code, response.content), (200, jpeg))
            self.assertFalse(list(Path(root).rglob("*.jpg")))

    def test_archive_job_reports_and_fails_closed_on_overdue_unarchived_file(self):
        jpeg = b"\xff\xd8\xffsynthetic source\xff\xd9"
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.original_upload_sha256",
                    return_value="d" * 64,
                ),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                upload = self.upload(str(uuid4()))
            self.assertEqual(upload.status_code, 201, upload.content)

            future = timezone.now() + timedelta(minutes=20)
            with (
                mock.patch(
                    "cya.deficiencies.photo_lifecycle.archive_file",
                    side_effect=PhotoArchiveUnavailable("archive unavailable"),
                ),
                mock.patch("cya.deficiencies.photo_lifecycle.timezone.now", return_value=future),
            ):
                report = self._run_photo_job(archive_pending_photos, store_root=root)

        self.assertEqual((report.errors, report.pending), (1, 1))
        self.assertTrue(report.overdue)
        self.assertIsNotNone(report.oldest_pending_at)

    def test_restore_job_repairs_missing_active_server_copies_across_bounded_pages(self):
        jpeg = b"\xff\xd8\xffsynthetic cursor restore\xff\xd9"
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as spool_root,
            tempfile.TemporaryDirectory() as state_root,
        ):
            with override_settings(
                CYA_PHOTO_STORE_ROOT=root,
                CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
                CYA_PHOTO_RESTORE_STATE_ROOT=state_root,
            ):
                photos = []
                for _ in range(2):
                    with mock.patch(
                        "cya.deficiencies.photos_api.process_upload",
                        return_value=(jpeg, 640, 480),
                    ):
                        upload = self.upload(str(uuid4()), jpeg)
                    self.assertEqual(upload.status_code, 201, upload.content)
                    photos.append(
                        DeficiencyPhoto.objects.get(operation_id=upload.json()["operation_id"])
                    )

                with mock.patch(
                    "cya.deficiencies.photo_lifecycle.archive_file",
                    side_effect=lambda _org, file_id, _content, _digest, kind="JPEG": (
                        f"photos:bucket/prefix/{file_id}.jpg"
                    ),
                ):
                    archived = self._run_photo_job(archive_pending_photos, store_root=root)
                self.assertEqual((archived.archived, archived.errors), (2, 0))
                for photo in photos:
                    self.assertTrue(
                        delete_file(root, self.user.organization_id, photo.stored_file_id)
                    )
                    self.assertFalse(
                        StoredFileEvent.objects.filter(
                            stored_file_id=photo.stored_file_id,
                            event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                        ).exists()
                    )

                with mock.patch(
                    "cya.deficiencies.photo_lifecycle.fetch_archive_file", return_value=jpeg
                ):
                    first = self._run_photo_job(
                        restore_open_server_copies, store_root=root, limit=1
                    )
                    second = self._run_photo_job(
                        restore_open_server_copies, store_root=root, limit=1
                    )
                self.assertEqual((first.restored, first.errors), (1, 0))
                self.assertEqual((second.restored, second.errors), (1, 0))
                # The cursor lives in the restore state folder; the restore job writes nothing to
                # the purge spool, which its unit cannot write (issue #558).
                organization_id = str(self.user.organization_id)
                self.assertEqual(
                    [path.parent.name for path in Path(state_root).rglob("*.json")],
                    ["restore-cursor"],
                )
                self.assertTrue(Path(state_root, organization_id, "restore-cursor").is_dir())
                self.assertEqual(list(Path(spool_root).rglob("*")), [])
                for photo in photos:
                    self.assertEqual(
                        read_file(root, self.user.organization_id, photo.stored_file_id)[0],
                        jpeg,
                    )

    def test_30_day_retention_requires_closure_and_confirmed_archive(self):
        jpeg = b"\xff\xd8\xffsynthetic retention image\xff\xd9"
        with tempfile.TemporaryDirectory() as root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=root),
                mock.patch(
                    "cya.deficiencies.photos_api.original_upload_sha256",
                    return_value="e" * 64,
                ),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                upload = self.upload(str(uuid4()))
            self.assertEqual(upload.status_code, 201, upload.content)
            photo = DeficiencyPhoto.objects.get()

            with mock.patch(
                "cya.deficiencies.photo_lifecycle.archive_file",
                return_value="photos:bucket/prefix/retention.jpg",
            ):
                archive_report = self._run_photo_job(archive_pending_photos, store_root=root)
            self.assertEqual(archive_report.archived, 1)

            admin_client, _admin, admin_csrf = self._admin_for_restore()
            closure = admin_client.post(
                f"/api/v1/deficiencies/{self.deficiency_id}/administrator-closures",
                data=json.dumps(
                    {
                        "operation_id": str(uuid4()),
                        "expected_event_id": str(
                            DeficiencyProjection.objects.get(
                                deficiency_id=self.deficiency_id
                            ).last_applied_event_id
                        ),
                        "explanation": "The repair is intentionally deferred.",
                    }
                ),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=admin_csrf,
            )
            self.assertEqual(closure.status_code, 201, closure.content)

            future = timezone.now() + timedelta(days=31)
            closed_projection = DeficiencyProjection.objects.select_related(
                "last_applied_event"
            ).get(deficiency_id=self.deficiency_id)
            self.assertEqual(closed_projection.status, "CLOSED_ADMINISTRATOR")
            self.assertLessEqual(
                closed_projection.last_applied_event.recorded_at,
                future - timedelta(days=30),
            )
            self.assertTrue(
                StoredFileEvent.objects.filter(
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.ARCHIVED,
                ).exists()
            )
            with mock.patch("cya.deficiencies.photo_lifecycle.timezone.now", return_value=future):
                # Core housekeeping (TEN-7): it runs after the agency ends Ambulance checks.
                report = self._run_photo_job(
                    remove_expired_server_copies, store_root=root, now=future, modules=frozenset()
                )
            self.assertEqual(
                (report.removed, report.already, report.skipped, report.errors),
                (1, 0, 0, 0),
                f"retention did not remove the eligible archived file: {report!r}",
            )
            self.assertEqual(
                StoredFileEvent.objects.filter(
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                ).count(),
                1,
            )
            self.assertFalse(list(Path(root).rglob("*.jpg")))

            reopening = admin_client.post(
                f"/api/v1/deficiencies/{self.deficiency_id}/administrator-reopenings",
                data=json.dumps(
                    {
                        "operation_id": str(uuid4()),
                        "expected_event_id": str(
                            DeficiencyProjection.objects.get(
                                deficiency_id=self.deficiency_id
                            ).last_applied_event_id
                        ),
                        "explanation": "Work can resume now.",
                    }
                ),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=admin_csrf,
            )
            self.assertEqual(reopening.status_code, 201, reopening.content)
            with (
                tempfile.TemporaryDirectory() as spool_root,
                tempfile.TemporaryDirectory() as state_root,
            ):
                with override_settings(
                    CYA_PHOTO_PURGE_SPOOL_ROOT=spool_root,
                    CYA_PHOTO_RESTORE_STATE_ROOT=state_root,
                ):
                    with mock.patch(
                        "cya.deficiencies.photo_lifecycle.fetch_archive_file", return_value=jpeg
                    ):
                        restore_report = self._run_photo_job(
                            restore_open_server_copies, store_root=root, modules=frozenset()
                        )
            self.assertEqual((restore_report.restored, restore_report.errors), (1, 0))
            self.assertEqual(len(list(Path(root).rglob("*.jpg"))), 1)
            self.assertEqual(
                StoredFileEvent.objects.filter(
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.SERVER_COPY_RESTORED,
                ).count(),
                1,
            )
