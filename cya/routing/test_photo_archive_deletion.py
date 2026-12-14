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
    def test_deletes_exact_object_and_verifies_absence_and_versions(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            side_effect=(
                CompletedProcess([], 0, stdout=b"{}"),
                CompletedProcess([], 0, stdout=b""),
                CompletedProcess([], 0, stdout=b""),
                CompletedProcess([], 4, stdout=b""),
                CompletedProcess([], 0, stdout=b'[{"Name":"other.jpg"}]'),
            ),
        ) as run:
            result = delete_archive_object(
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            )
        self.assertEqual(result, "deleted")
        calls = [call.args[0] for call in run.call_args_list]
        expected_object = (
            "photos:bucket/prefix/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/"
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg"
        )
        self.assertEqual(calls[0][-3:], ["lsjson", "--stat", expected_object])
        self.assertEqual(calls[1][-2:], ["deletefile", expected_object])
        self.assertEqual(calls[2][-2:], ["cleanup", expected_object])
        self.assertEqual(calls[3][-3:], ["lsjson", "--stat", expected_object])
        self.assertEqual(
            calls[4][-3:],
            [
                "--b2-versions",
                "lsjson",
                "photos:bucket/prefix/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            ],
        )
        self.assertEqual(
            run.call_args.kwargs["env"],
            {"PATH": "/usr/bin:/bin", "HOME": "/var/lib/cya-archive-operator"},
        )

    def test_a_prior_successful_delete_is_a_safe_replay(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            side_effect=(
                CompletedProcess([], 4, stdout=b""),
                CompletedProcess([], 0, stdout=b""),
                CompletedProcess([], 4, stdout=b""),
                CompletedProcess([], 0, stdout=b"[]"),
            ),
        ) as run:
            result = delete_archive_object(
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            )
        self.assertEqual(result, "already_absent")
        self.assertEqual(run.call_count, 4)

    def test_old_b2_version_remaining_fails_closed(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            side_effect=(
                CompletedProcess([], 4, stdout=b""),
                CompletedProcess([], 0, stdout=b""),
                CompletedProcess(
                    [],
                    0,
                    stdout=(
                        b'[{"Name":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb-'
                        b'v2016-07-04-141003-000.jpg"}]'
                    ),
                ),
            ),
        ):
            with self.assertRaises(PhotoArchiveDeleteUnavailable):
                delete_archive_object(
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                )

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
        delete.assert_called_once_with(purge.agency_id, file_identifier)
        self.assertEqual(audit.call_args.kwargs["action"], "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY")
        self.assertIn("retry=1", output.getvalue())

    def test_operator_delete_rechecks_prior_receipt_and_accepts_verified_absence(self):
        purge_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        file_identifier = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        purge = SimpleNamespace(
            pk=purge_id,
            agency_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            file_identifier=file_identifier,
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
        delete.assert_called_once_with(purge.agency_id, file_identifier)
        self.assertEqual(audit.call_args.kwargs["action"], "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY")
        self.assertEqual(audit.call_args.kwargs["new"]["archive_object"], "already_absent")
        self.assertIn("retry=1", output.getvalue())
