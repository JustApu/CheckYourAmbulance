"""Private deficiency photo upload, replay and fail-closed HTTP behavior (#343)."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.test import override_settings
from django.utils import timezone

from cya.deficiencies.models import (
    Deficiency,
    DeficiencyPhoto,
    DeficiencyProjection,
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
from cya.deficiencies.photo_store import delete_file
from cya.deficiencies.tests.support import DeficiencyCase
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


@override_settings(**real_collaborator_settings())
class DeficiencyPhotoApiTests(DeficiencyCase):
    def make_org(self):
        self.harness = RoleHttpHarness()
        return self.harness.org

    def setUp(self):
        super().setUp()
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
            self.assertTrue(Path(root, str(self.user.organization_id)).is_dir())
            files = list(Path(root).rglob("*.jpg"))
            self.assertEqual(len(files), 1)
            self.assertEqual(Deficiency.objects.count(), 1)
            with self.assertRaises(DatabaseError), transaction.atomic():
                StoredFile.objects.filter(pk=DeficiencyPhoto.objects.get().stored_file_id).update(
                    width=1
                )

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
                report = archive_pending_photos(str(self.user.organization_id))
            self.assertEqual(report.archived, 1)
            self.assertEqual(
                StoredFileEvent.objects.get().event_type,
                StoredFileEvent.ARCHIVED,
            )
            self.assertTrue(
                delete_file(root, self.user.organization_id, photo.stored_file_id)
            )
            with mock.patch(
                "cya.deficiencies.photos_api.fetch_archive_file", return_value=jpeg
            ):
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
                mock.patch(
                    "cya.deficiencies.photo_lifecycle.timezone.now", return_value=future
                ),
            ):
                report = archive_pending_photos(str(self.user.organization_id))

        self.assertEqual((report.errors, report.pending), (1, 1))
        self.assertTrue(report.overdue)
        self.assertIsNotNone(report.oldest_pending_at)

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
                archive_report = archive_pending_photos(str(self.user.organization_id))
            self.assertEqual(archive_report.archived, 1)

            admin_client, _admin = self.harness.make_administrator("photo-admin-retention")
            admin_client.get("/")
            admin_csrf = admin_client.cookies["csrftoken"].value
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
            with mock.patch(
                "cya.deficiencies.photo_lifecycle.timezone.now", return_value=future
            ):
                report = remove_expired_server_copies(
                    str(self.user.organization_id), now=future
                )
            self.assertEqual((report.removed, report.errors), (1, 0))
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
            with mock.patch(
                "cya.deficiencies.photo_lifecycle.fetch_archive_file", return_value=jpeg
            ):
                restore_report = restore_open_server_copies(str(self.user.organization_id))
            self.assertEqual((restore_report.restored, restore_report.errors), (1, 0))
            self.assertEqual(len(list(Path(root).rglob("*.jpg"))), 1)
            self.assertEqual(
                StoredFileEvent.objects.filter(
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.SERVER_COPY_RESTORED,
                ).count(),
                1,
            )
