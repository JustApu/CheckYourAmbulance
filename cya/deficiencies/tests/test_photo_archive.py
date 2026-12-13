"""Offline archive immutability and read-back checks (#343)."""

import hashlib
import unittest
from pathlib import Path
from unittest.mock import patch

from django.test import override_settings

from cya.deficiencies.photo_archive import (
    PhotoArchiveUnavailable,
    archive_file,
    archive_object_id,
    fetch_archive_file,
)


class PhotoArchiveTests(unittest.TestCase):
    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_archive_copy_is_immutable_and_verified_by_a_readback(self):
        content = b"\xff\xd8\xffsynthetic archive image\xff\xd9"
        digest = hashlib.sha256(content).hexdigest()
        remote = {}
        calls = []

        def transfer(args):
            calls.append(tuple(args))
            source, destination = args[-2:]
            if destination.startswith("photos:"):
                remote[destination] = Path(source).read_bytes()
            else:
                Path(destination).write_bytes(remote[source])

        with patch("cya.deficiencies.photo_archive._run", side_effect=transfer):
            object_id = archive_file(
                "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
                "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c",
                content,
                digest,
            )

        self.assertEqual(
            object_id,
            "photos:bucket/prefix/0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b/"
            "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c.jpg",
        )
        self.assertEqual(remote[object_id], content)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("--immutable" in call for call in calls))

    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_retry_accepts_only_an_existing_immutable_object_with_exact_bytes(self):
        content = b"\xff\xd8\xffsynthetic archive image\xff\xd9"
        digest = hashlib.sha256(content).hexdigest()
        remote = {}
        file_id = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c"
        org_id = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        object_id = archive_object_id(org_id, file_id)
        remote[object_id] = content
        calls = []

        def transfer(args):
            calls.append(tuple(args))
            source, destination = args[-2:]
            if destination.startswith("photos:"):
                if destination in remote:
                    raise PhotoArchiveUnavailable("immutable object already exists")
                remote[destination] = Path(source).read_bytes()
            else:
                Path(destination).write_bytes(remote[source])

        with patch("cya.deficiencies.photo_archive._run", side_effect=transfer):
            result = archive_file(org_id, file_id, content, digest)

        self.assertEqual(result, object_id)
        self.assertEqual(remote[object_id], content)
        self.assertEqual(len(calls), 2)

    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_retry_refuses_an_existing_immutable_object_with_different_bytes(self):
        content = b"\xff\xd8\xffexpected archive image\xff\xd9"
        wrong = b"\xff\xd8\xffother archive image\xff\xd9"
        digest = hashlib.sha256(content).hexdigest()
        org_id = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        file_id = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c"
        object_id = archive_object_id(org_id, file_id)
        remote = {object_id: wrong}

        def transfer(args):
            source, destination = args[-2:]
            if destination.startswith("photos:"):
                raise PhotoArchiveUnavailable("immutable object already exists")
            Path(destination).write_bytes(remote[source])

        with patch("cya.deficiencies.photo_archive._run", side_effect=transfer):
            with self.assertRaises(PhotoArchiveUnavailable):
                archive_file(org_id, file_id, content, digest)

        self.assertEqual(remote[object_id], wrong)

    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_fetch_refuses_wrong_digest_and_never_returns_unverified_bytes(self):
        content = b"\xff\xd8\xffsynthetic archive image\xff\xd9"
        object_id = archive_object_id(
            "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
            "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c",
        )

        def download(args):
            Path(args[-1]).write_bytes(content)

        with patch("cya.deficiencies.photo_archive._run", side_effect=download):
            with self.assertRaises(PhotoArchiveUnavailable):
                fetch_archive_file(object_id, "0" * 64)

    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_archive_name_rejects_traversal(self):
        with self.assertRaises(PhotoArchiveUnavailable):
            fetch_archive_file("photos:bucket/prefix/../secret.jpg", "0" * 64)

    @override_settings(CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix")
    def test_temporary_filesystem_errors_are_wrapped(self):
        content = b"\xff\xd8\xffsynthetic archive image\xff\xd9"
        digest = hashlib.sha256(content).hexdigest()
        with patch(
            "cya.deficiencies.photo_archive.tempfile.TemporaryDirectory",
            side_effect=PermissionError("denied"),
        ):
            with self.assertRaises(PhotoArchiveUnavailable):
                archive_file(
                    "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
                    "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c",
                    content,
                    digest,
                )
            with self.assertRaises(PhotoArchiveUnavailable):
                fetch_archive_file(
                    "photos:bucket/prefix/0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b/"
                    "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c.jpg",
                    digest,
                )


if __name__ == "__main__":
    unittest.main()
