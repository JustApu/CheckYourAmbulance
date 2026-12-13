import json
import tempfile
import unittest
from pathlib import Path

from cya.deficiencies.photo_purge_spool import (
    PhotoPurgeSpoolError,
    pending_purges,
    pending_records,
    read_record,
    replace_record,
    remove_record,
    write_record,
)

AGENCY = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OPERATION = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
PAYLOAD = {
    "organization_id": AGENCY,
    "operation_id": OPERATION,
    "reason": "test reason",
}


class PhotoPurgeSpoolTests(unittest.TestCase):
    def test_write_read_replay_and_remove_are_durable_and_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            path = write_record(root, "purges", AGENCY, OPERATION, PAYLOAD)
            self.assertEqual(read_record(root, "purges", AGENCY, OPERATION), PAYLOAD)
            self.assertEqual(write_record(root, "purges", AGENCY, OPERATION, PAYLOAD), path)
            self.assertEqual(list(pending_purges(root)), [(AGENCY, OPERATION, path)])
            self.assertTrue(remove_record(root, "purges", AGENCY, OPERATION))
            self.assertFalse(remove_record(root, "purges", AGENCY, OPERATION))

    def test_replace_record_atomically_updates_cursor_state(self):
        with tempfile.TemporaryDirectory() as root:
            replace_record(root, "restore-cursor", AGENCY, OPERATION, {"after": OPERATION})
            replace_record(root, "restore-cursor", AGENCY, OPERATION, {"after": AGENCY})
            self.assertEqual(
                read_record(root, "restore-cursor", AGENCY, OPERATION),
                {"after": AGENCY},
            )
    def test_remove_missing_ok_handles_absent_spool_stages(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(
                remove_record(root, "acks", AGENCY, OPERATION, missing_ok=True)
            )
            write_record(root, "restore-purges", AGENCY, OPERATION, PAYLOAD)
            self.assertFalse(
                remove_record(root, "acks", AGENCY, OPERATION, missing_ok=True)
            )
    def test_conflicting_replay_is_refused_without_replacing_original(self):
        with tempfile.TemporaryDirectory() as root:
            write_record(root, "purges", AGENCY, OPERATION, PAYLOAD)
            with self.assertRaises(PhotoPurgeSpoolError):
                write_record(root, "purges", AGENCY, OPERATION, {**PAYLOAD, "reason": "changed"})
            self.assertEqual(read_record(root, "purges", AGENCY, OPERATION), PAYLOAD)

    def test_acknowledgment_scanner_checks_path_and_lists_only_named_records(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(pending_records(root, "acks", AGENCY), [])
            write_record(root, "acks", AGENCY, OPERATION, PAYLOAD)
            self.assertEqual(
                pending_records(root, "acks", AGENCY),
                [(AGENCY, OPERATION, Path(root) / AGENCY / "acks" / f"{OPERATION}.json")],
            )
            self.assertEqual(pending_records(root, "restore-purges", AGENCY, limit=10000), [])
            with self.assertRaises(ValueError):
                pending_records(root, "restore-purges", AGENCY, limit=10001)

    def test_malformed_record_is_not_returned(self):
        with tempfile.TemporaryDirectory() as root:
            path = write_record(root, "purges", AGENCY, OPERATION, PAYLOAD)
            path.write_text(json.dumps(["not", "an", "object"]), encoding="ascii")
            with self.assertRaises(PhotoPurgeSpoolError):
                read_record(root, "purges", AGENCY, OPERATION)


if __name__ == "__main__":
    unittest.main()
