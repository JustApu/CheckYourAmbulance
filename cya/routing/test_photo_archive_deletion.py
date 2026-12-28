import json
from contextlib import nullcontext
from io import StringIO
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase, override_settings

from cya.routing.management.commands.delete_deficiency_photo_archive_copy import Command
from cya.routing.photo_archive_deletion import (
    PhotoArchiveDeleteUnavailable,
    delete_archive_object,
)


@override_settings(
    CYA_PHOTO_ARCHIVE_DELETE_CONFIG="/etc/cya/archive-delete.conf",
    CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
    CYA_PHOTO_RCLONE_BINARY="/usr/bin/rclone",
)
class PhotoArchiveDeletionTests(SimpleTestCase):
    agency = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    file_identifier = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    parent = "photos:bucket/prefix/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    object_id = parent + "/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg"
    old_version = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb-v2026-12-14-234425-692.jpg"
    # What rclone 1.76 returns from `lsjson --stat` on B2 for a present file, and for a missing
    # or hidden one (B2 has no real directories, so rc 0 with a directory entry).
    file_stat = CompletedProcess(
        [],
        0,
        stdout=b'{"Path":"x","Name":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg","IsDir":false}',
    )
    dir_stat = CompletedProcess([], 0, stdout=b'{"Path":"","Name":"","Size":-1,"IsDir":true}')
    not_found = CompletedProcess([], 4, stdout=b"")
    ok = CompletedProcess([], 0, stdout=b"")

    @staticmethod
    def listing(*names):
        entries = [{"Name": name} for name in names]
        return CompletedProcess([], 0, stdout=json.dumps(entries).encode())

    def delete(self, *responses):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run", side_effect=responses
        ) as run:
            result = delete_archive_object(self.agency, self.file_identifier)
        return result, [call.args[0] for call in run.call_args_list], run

    def test_hard_delete_removes_the_object_and_verifies_absence_on_b2(self):
        result, calls, run = self.delete(
            self.file_stat,
            self.ok,
            self.listing("other.jpg"),
            self.dir_stat,
            self.listing("other.jpg"),
        )
        self.assertEqual(result, "deleted")
        self.assertEqual(calls[0][-3:], ["lsjson", "--stat", self.object_id])
        self.assertEqual(calls[1][-2:], ["deletefile", self.object_id])
        self.assertEqual(calls[2][-3:], ["--b2-versions", "lsjson", self.parent])
        self.assertEqual(calls[3][-3:], ["lsjson", "--stat", self.object_id])
        self.assertEqual(calls[4][-3:], ["--b2-versions", "lsjson", self.parent])
        self.assertNotIn("cleanup", [arg for call in calls for arg in call])
        self.assertEqual(
            run.call_args.kwargs["env"],
            {"PATH": "/usr/bin:/bin", "HOME": "/var/lib/cya-archive-operator"},
        )

    def test_a_soft_delete_leaves_a_version_that_is_then_removed_by_name(self):
        result, calls, _ = self.delete(
            self.file_stat,
            self.ok,
            self.listing("other.jpg", self.old_version),
            self.ok,
            self.dir_stat,
            self.listing("other.jpg"),
        )
        self.assertEqual(result, "deleted")
        self.assertEqual(
            calls[3][-3:],
            ["--b2-versions", "deletefile", self.parent + "/" + self.old_version],
        )

    def test_a_hidden_object_is_found_by_version_and_removed(self):
        result, calls, _ = self.delete(
            self.dir_stat,
            self.listing(self.old_version),
            self.ok,
            self.dir_stat,
            self.listing(),
        )
        self.assertEqual(result, "deleted")
        self.assertNotIn(["deletefile", self.object_id], [call[-2:] for call in calls])
        self.assertEqual(
            calls[2][-3:],
            ["--b2-versions", "deletefile", self.parent + "/" + self.old_version],
        )

    def test_a_prior_successful_delete_is_a_safe_replay(self):
        for absent in (self.not_found, self.dir_stat):
            with self.subTest(absent=absent.returncode):
                result, calls, _ = self.delete(
                    absent, self.listing(), absent, self.listing("other.jpg")
                )
                self.assertEqual(result, "already_absent")
                self.assertEqual(len(calls), 4)

    def test_old_b2_version_remaining_fails_closed(self):
        with self.assertRaises(PhotoArchiveDeleteUnavailable):
            self.delete(
                self.not_found,
                self.listing(self.old_version),
                self.ok,
                self.not_found,
                self.listing(self.old_version),
            )

    def test_a_version_that_cannot_be_removed_fails_closed(self):
        with self.assertRaises(PhotoArchiveDeleteUnavailable):
            self.delete(
                self.dir_stat,
                self.listing(self.old_version),
                CompletedProcess([], 1, stdout=b""),
            )

    def test_an_unexpected_status_response_fails_closed(self):
        for stdout in (
            b"{}",
            b"[]",
            b"not json",
            b'{"Name":"other.jpg","IsDir":false}',
        ):
            with self.subTest(stdout=stdout):
                with self.assertRaises(PhotoArchiveDeleteUnavailable):
                    self.delete(CompletedProcess([], 0, stdout=stdout))

    def test_an_incident_document_deletes_its_pdf_object(self):
        # An incident file's purge marker names its kind (SPEC PHO-10, issue #617).
        pdf = self.parent + "/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.pdf"
        pdf_stat = CompletedProcess(
            [],
            0,
            stdout=b'{"Path":"x","Name":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.pdf","IsDir":false}',
        )
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            side_effect=[
                pdf_stat,
                self.ok,
                self.listing("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg"),
                self.dir_stat,
                self.listing("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg"),
            ],
        ) as run:
            result = delete_archive_object(self.agency, self.file_identifier, kind="PDF")
        calls = [call.args[0] for call in run.call_args_list]
        self.assertEqual(result, "deleted")
        self.assertEqual(calls[0][-3:], ["lsjson", "--stat", pdf])
        self.assertEqual(calls[1][-2:], ["deletefile", pdf])
        self.assertNotIn(self.object_id, [arg for call in calls for arg in call])

    def test_unknown_remote_status_fails_closed(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            return_value=CompletedProcess([], 5, stdout=b""),
        ):
            with self.assertRaises(PhotoArchiveDeleteUnavailable):
                delete_archive_object(
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                )

    def test_operator_delete_rechecks_and_audits_a_late_object_after_prior_receipt(self):
        purge_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        file_identifier = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        purge = SimpleNamespace(
            pk=purge_id,
            agency_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            file_identifier=file_identifier,
            file_kind="JPEG",
            owner_kind="DEFICIENCY_PHOTO",
        )
        existing = SimpleNamespace(pk="dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        output = StringIO()
        command = Command(stdout=output)
        with (
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.RoutingPhotoPurge"
            ) as purge_model,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.RoutingPhotoPurgeArchiveDeletion"
            ) as deletion_model,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.transaction.atomic",
                return_value=nullcontext(),
            ),
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.delete_archive_object",
                return_value="deleted",
            ) as delete,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.record_change"
            ) as audit,
        ):
            purge_model.objects.using.return_value.select_for_update.return_value.get.return_value = purge
            deletion_model.objects.using.return_value.filter.return_value.first.return_value = (
                existing
            )
            command.handle(
                purge_id=purge_id,
                operation_id=str(uuid4()),
                operator_label="test operator",
            )
        delete.assert_called_once_with(purge.agency_id, file_identifier, kind="JPEG")
        self.assertEqual(audit.call_args.kwargs["action"], "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY")
        self.assertIn("retry=1", output.getvalue())

    def test_operator_delete_rechecks_prior_receipt_and_accepts_verified_absence(self):
        purge_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        file_identifier = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        purge = SimpleNamespace(
            pk=purge_id,
            agency_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            file_identifier=file_identifier,
            file_kind="JPEG",
            owner_kind="DEFICIENCY_PHOTO",
        )
        output = StringIO()
        command = Command(stdout=output)
        with (
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.RoutingPhotoPurge"
            ) as purge_model,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.RoutingPhotoPurgeArchiveDeletion"
            ) as deletion_model,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.transaction.atomic",
                return_value=nullcontext(),
            ),
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.delete_archive_object",
                return_value="already_absent",
            ) as delete,
            mock.patch(
                "cya.routing.management.commands.delete_deficiency_photo_archive_copy.record_change"
            ) as audit,
        ):
            purge_model.objects.using.return_value.select_for_update.return_value.get.return_value = purge
            deletion_model.objects.using.return_value.filter.return_value.first.return_value = (
                SimpleNamespace(pk="receipt")
            )
            command.handle(
                purge_id=purge_id,
                operation_id=str(uuid4()),
                operator_label="test operator",
            )
        delete.assert_called_once_with(purge.agency_id, file_identifier, kind="JPEG")
        self.assertEqual(audit.call_args.kwargs["action"], "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY")
        self.assertEqual(audit.call_args.kwargs["new"]["archive_object"], "already_absent")
        self.assertIn("retry=1", output.getvalue())

    def run_operator_delete(self, purge, existing):
        module = "cya.routing.management.commands.delete_deficiency_photo_archive_copy"
        output = StringIO()
        with (
            mock.patch(f"{module}.RoutingPhotoPurge") as purge_model,
            mock.patch(f"{module}.RoutingPhotoPurgeArchiveDeletion") as deletion_model,
            mock.patch(f"{module}.transaction.atomic", return_value=nullcontext()),
            mock.patch(f"{module}.delete_archive_object", return_value="deleted") as delete,
            mock.patch(f"{module}.record_change") as audit,
        ):
            purge_model.objects.using.return_value.select_for_update.return_value.get.return_value = purge
            deletion_model.objects.using.return_value.filter.return_value.first.return_value = (
                existing
            )
            Command(stdout=output).handle(
                purge_id=purge.pk, operation_id=str(uuid4()), operator_label="test operator"
            )
        return delete, audit

    def incident_purge(self):
        return SimpleNamespace(
            pk="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            agency_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            file_identifier="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            photo_id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            file_kind="PDF",
            owner_kind="PROPERTY_INCIDENT_FILE",
        )

    def test_an_incident_files_deletion_is_audited_as_the_incident_files(self):
        purge = self.incident_purge()
        delete, audit = self.run_operator_delete(purge, None)
        delete.assert_called_once_with(purge.agency_id, purge.file_identifier, kind="PDF")
        self.assertEqual(audit.call_args.kwargs["action"], "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE")
        self.assertEqual(audit.call_args.kwargs["target"], ("stored_file", purge.file_identifier))
        self.assertEqual(
            audit.call_args.kwargs["new"],
            {
                "agency_id": purge.agency_id,
                "file_identifier": purge.file_identifier,
                "archive_object": "deleted",
                "owner_kind": "PROPERTY_INCIDENT_FILE",
                "incident_file_id": purge.photo_id,
                "file_kind": "PDF",
            },
        )
        self.assertEqual(audit.call_args.kwargs["agency"], purge.agency_id)

    def test_an_incident_files_retry_is_audited_as_the_incident_files(self):
        purge = self.incident_purge()
        _delete, audit = self.run_operator_delete(purge, SimpleNamespace(pk="receipt"))
        self.assertEqual(
            audit.call_args.kwargs["action"], "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE_RETRY"
        )
        new = audit.call_args.kwargs["new"]
        self.assertEqual(
            (new["owner_kind"], new["incident_file_id"], new["file_kind"]),
            ("PROPERTY_INCIDENT_FILE", purge.photo_id, "PDF"),
        )
        self.assertEqual(audit.call_args.kwargs["prior"], {"archive_deletion_receipt": "receipt"})

    def test_a_maintenance_files_deletion_is_audited_as_the_maintenance_files(self):
        purge = self.incident_purge()
        purge.owner_kind = "MAINTENANCE_FILE"
        for receipt, suffix in ((None, ""), (SimpleNamespace(pk="receipt"), "_RETRY")):
            _delete, audit = self.run_operator_delete(purge, receipt)
            self.assertEqual(
                audit.call_args.kwargs["action"], f"MAINTENANCE_FILE_ARCHIVE_DELETE{suffix}"
            )
            new = audit.call_args.kwargs["new"]
            self.assertEqual(
                (new["owner_kind"], new["maintenance_file_id"], new["file_kind"]),
                ("MAINTENANCE_FILE", purge.photo_id, "PDF"),
            )

    def test_a_deficiency_photos_deletion_keeps_its_action_and_snapshot(self):
        purge = SimpleNamespace(
            pk="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            agency_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            file_identifier="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            photo_id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            file_kind="JPEG",
            owner_kind="DEFICIENCY_PHOTO",
        )
        _delete, audit = self.run_operator_delete(purge, None)
        self.assertEqual(audit.call_args.kwargs["action"], "DEFICIENCY_PHOTO_ARCHIVE_DELETE")
        self.assertEqual(
            set(audit.call_args.kwargs["new"]), {"agency_id", "file_identifier", "archive_object"}
        )
