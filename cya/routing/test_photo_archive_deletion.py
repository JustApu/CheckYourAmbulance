from subprocess import CompletedProcess
from unittest import mock

from django.test import SimpleTestCase, override_settings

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
    def test_deletes_exact_object_and_verifies_absence(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            side_effect=(
                CompletedProcess([], 0, stdout=b"{}"),
                CompletedProcess([], 0, stdout=b""),
                CompletedProcess([], 4, stdout=b""),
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
        self.assertEqual(calls[1][-2:], ["deletefile", calls[0][-1]])
        self.assertEqual(calls[2][-1], calls[0][-1])
        self.assertEqual(
            run.call_args.kwargs["env"],
            {"PATH": "/usr/bin:/bin", "HOME": "/var/lib/cya-archive-operator"},
        )

    def test_a_prior_successful_delete_is_a_safe_replay(self):
        with mock.patch(
            "cya.routing.photo_archive_deletion.subprocess.run",
            return_value=CompletedProcess([], 4, stdout=b""),
        ) as run:
            result = delete_archive_object(
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            )
        self.assertEqual(result, "already_absent")
        self.assertEqual(run.call_count, 1)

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
