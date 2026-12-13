"""Private immutable photo file-store boundaries (SPEC FS-2/3)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cya.deficiencies.photo_store import (
    PhotoStoreError,
    delete_file,
    read_file,
    sweep_orphan_files,
    write_file,
)

JPEG = b"\xff\xd8\xff\xe0synthetic-jpeg\xff\xd9"
ORGANIZATION_ID = "c2ce85c8-7461-4d29-a37c-b3c8431cb4ab"
FILE_ID = "00e175b8-48db-4650-b68e-96a05b8192db"


class PhotoStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "private"

    def test_writes_private_content_once_and_reads_its_hash(self):
        import hashlib

        digest, size = write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)
        directory = self.root / ORGANIZATION_ID.replace("-", "")
        stored = directory / f"{FILE_ID.replace('-', '')}.jpg"

        self.assertEqual((digest, size), (hashlib.sha256(JPEG).hexdigest(), len(JPEG)))
        self.assertEqual(stored.read_bytes(), JPEG)
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(read_file(self.root, ORGANIZATION_ID, FILE_ID), (JPEG, digest))

    def test_identifier_cannot_select_paths_and_duplicate_write_is_refused(self):
        with self.assertRaises(PhotoStoreError):
            write_file(self.root, ORGANIZATION_ID, "../outside", JPEG)

        write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)
        with self.assertRaises(PhotoStoreError):
            write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)

    def test_symlinked_agency_folder_is_refused(self):
        self.root.mkdir()
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (self.root / ORGANIZATION_ID.replace("-", "")).symlink_to(outside, target_is_directory=True)

        with self.assertRaises(PhotoStoreError):
            write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)

    def test_directory_permission_errors_are_wrapped(self):
        from cya.deficiencies.photo_store import _agency_directory

        with patch.object(Path, "lstat", side_effect=PermissionError("denied")):
            with self.assertRaises(PhotoStoreError):
                _agency_directory(self.root, ORGANIZATION_ID)

    def test_bad_content_is_not_saved_and_delete_is_idempotent(self):
        self.assertFalse(delete_file(self.root, ORGANIZATION_ID, FILE_ID))
        with self.assertRaises(PhotoStoreError):
            write_file(self.root, ORGANIZATION_ID, FILE_ID, b"not a jpeg")

        write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)
        self.assertTrue(delete_file(self.root, ORGANIZATION_ID, FILE_ID))
        self.assertFalse(delete_file(self.root, ORGANIZATION_ID, FILE_ID))

    def test_orphan_sweep_keeps_recent_or_referenced_files_and_deletes_old_orphan(self):
        write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)
        directory = self.root / ORGANIZATION_ID.replace("-", "")
        old_orphan_id = "ac177dd7e9dc4e4797dc7774aa8653b4"
        old_orphan = directory / f"{old_orphan_id}.jpg"
        old_orphan.write_bytes(JPEG)
        stale = time.time() - 7200
        old_orphan.touch()
        os.utime(old_orphan, (stale, stale))

        removed = sweep_orphan_files(
            self.root,
            ORGANIZATION_ID,
            [FILE_ID],
            older_than=stale + 3600,
        )

        self.assertEqual(removed.orphaned_removed, 1)
        self.assertEqual(removed.purged_removed, 0)
        self.assertFalse(old_orphan.exists())
        self.assertTrue((directory / f"{FILE_ID.replace('-', '')}.jpg").exists())

    def test_orphan_sweep_removes_purged_file_without_metadata_grace(self):
        write_file(self.root, ORGANIZATION_ID, FILE_ID, JPEG)
        report = sweep_orphan_files(
            self.root,
            ORGANIZATION_ID,
            [FILE_ID],
            older_than=time.time(),
            purge_cleanup_file_ids=[FILE_ID],
        )

        self.assertEqual(report.orphaned_removed, 0)
        self.assertEqual(report.purged_removed, 1)
        self.assertFalse(
            (
                self.root / ORGANIZATION_ID.replace("-", "") / f"{FILE_ID.replace('-', '')}.jpg"
            ).exists()
        )

    def test_orphan_sweep_skips_agencies_without_a_photo_directory(self):
        report = sweep_orphan_files(
            self.root, ORGANIZATION_ID, [], older_than=time.time()
        )

        self.assertEqual(report.orphaned_removed, 0)
        self.assertEqual(report.purged_removed, 0)
    def test_orphan_sweep_bounds_deletion_and_validates_limit(self):
        directory = self.root / ORGANIZATION_ID.replace("-", "")
        directory.mkdir(parents=True)
        file_ids = ["ac177dd7e9dc4e4797dc7774aa8653b4", "bc177dd7e9dc4e4797dc7774aa8653b5"]
        stale = time.time() - 7200
        for file_id in file_ids:
            path = directory / f"{file_id}.jpg"
            path.write_bytes(JPEG)
            os.utime(path, (stale, stale))

        self.assertEqual(
            sweep_orphan_files(
                self.root, ORGANIZATION_ID, [], older_than=stale + 3600, limit=1
            ).orphaned_removed,
            1,
        )
        with self.assertRaises(ValueError):
            sweep_orphan_files(self.root, ORGANIZATION_ID, [], older_than=stale, limit=0)


if __name__ == "__main__":
    unittest.main()
