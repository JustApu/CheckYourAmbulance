"""Offline tests for the custodian-side agency backup expiry command (#336)."""

import json
import sys
import tempfile
import unittest
from importlib import util
from importlib.machinery import SourceFileLoader
from pathlib import Path

SCRIPT = Path(__file__).parents[2] / "deploy" / "backup" / "cya-backup-expire-agency"
LOADER = SourceFileLoader("cya_backup_expire_agency", str(SCRIPT))
SPEC = util.spec_from_loader("cya_backup_expire_agency", LOADER)
EXPIRY = util.module_from_spec(SPEC)
original_dont_write_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    SPEC.loader.exec_module(EXPIRY)
finally:
    sys.dont_write_bytecode = original_dont_write_bytecode

DB_A = "cyaa" + "a" * 32
DB_B = "cyaa" + "b" * 32
SOURCE = "1" * 32
STAMP = "20261207T010203123456789Z-12345678-1234-1234-1234-123456789abc"
MARKER = f"prod/removed/{DB_A}--20261207T070809123456Z"
DAILY_FULL = f"prod/daily/full-{DB_A}-{SOURCE}-{STAMP}.sql.gz.gpg"
DAILY_START = f"prod/daily/full-{DB_A}-{SOURCE}-{STAMP}.start-mariadb-bin.000005"
MONTHLY_FULL = f"prod/monthly/full-{DB_A}-{SOURCE}-{STAMP}.sql.gz.gpg"
OTHER_FULL = f"prod/daily/full-{DB_B}-{SOURCE}-{STAMP}.sql.gz.gpg"
LATE_FULL = (
    f"prod/daily/full-{DB_A}-{SOURCE}-"
    "20261207T080203123456789Z-12345678-1234-1234-1234-123456789abc.sql.gz.gpg"
)


def version(name, file_id, action="upload", size=10):
    return {
        "file_name": name,
        "file_id": file_id,
        "action": action,
        "size": 0 if action in ("hide", "start", "folder") else size,
    }


class FakeB2:
    def __init__(self, entries, fail_delete=None, fail_after_delete=None):
        self.entries = entries
        self.deleted = []
        self.fail_delete = fail_delete
        self.fail_after_delete = fail_after_delete

    def list_versions(self, prefix):
        return [entry.copy() for entry in self.entries if entry["file_name"].startswith(prefix)]

    def delete_version(self, entry):
        if self.fail_delete and len(self.deleted) == self.fail_delete:
            raise EXPIRY.ExpiryError("B2 request failed (HTTP 503)")
        self.deleted.append(entry["file_id"])
        self.entries[:] = [item for item in self.entries if item["file_id"] != entry["file_id"]]
        if self.fail_after_delete and len(self.deleted) == self.fail_after_delete:
            raise EXPIRY.ExpiryError("B2 request failed (timeout)")


class AgencyBackupExpiryTests(unittest.TestCase):
    def setUp(self):
        self.marker_store = [version(MARKER, "marker-1", size=0)]
        self.daily_store = [
            version(DAILY_FULL, "daily-current"),
            version(DAILY_FULL, "daily-hidden", "hide"),
            version(DAILY_START, "daily-start"),
            version(OTHER_FULL, "other-agency"),
        ]
        self.monthly_store = [version(MONTHLY_FULL, "monthly-current")]
        self.clients = {
            "prod/removed/": FakeB2(self.marker_store),
            "prod/daily/": FakeB2(self.daily_store),
            "prod/monthly/": FakeB2(self.monthly_store),
        }
        self.config = {
            "bucket_id": "syntheticbucketid",
            "store_prefix": "prod/",
            "keys": {
                name: {"key_id": "synthetic-id", "key": "synthetic-key"}
                for name in ("removed", "daily", "monthly")
            },
        }

    def client_factory(self, credentials, bucket_id, prefix, capabilities):
        self.assertEqual(bucket_id, "syntheticbucketid")
        self.assertEqual(credentials["key_id"], "synthetic-id")
        expected = {"listFiles"} if prefix.endswith("removed/") else {"listFiles", "deleteFiles"}
        self.assertEqual(capabilities, expected)
        return self.clients[prefix]

    def test_dry_run_lists_only_the_marked_agency_and_never_deletes(self):
        result = EXPIRY.expire(self.config, client_factory=self.client_factory)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["markers"][0]["database"], DB_A)
        self.assertEqual(
            {entry["file_id"] for entry in result["candidates"]},
            {"daily-current", "daily-hidden", "daily-start", "monthly-current"},
        )
        self.assertEqual(self.clients["prod/daily/"].deleted, [])
        self.assertEqual(self.clients["prod/monthly/"].deleted, [])
        self.assertIn("other-agency", {x["file_id"] for x in self.daily_store})

    def test_execute_deletes_every_version_and_start_marker_then_verifies(self):
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"]["deleted_versions"], 4)
        self.assertEqual(
            {item["file_id"] for item in result["deleted"]},
            {"daily-current", "daily-hidden", "daily-start", "monthly-current"},
        )
        self.assertEqual([x["file_id"] for x in self.marker_store], ["marker-1"])
        self.assertEqual([x["file_id"] for x in self.daily_store], ["other-agency"])
        self.assertEqual(self.monthly_store, [])

    def test_execute_receipt_matches_the_offboarding_import_contract(self):
        result = EXPIRY.expire(
            self.config,
            execute=True,
            client_factory=self.client_factory,
        )
        receipt = EXPIRY.make_receipt(
            result,
            self.config,
            "synthetic-custodian-host",
            str(EXPIRY.uuid.uuid4()),
        )

        self.assertEqual(
            set(receipt),
            {
                "schema",
                "receipt_id",
                "database",
                "marker",
                "drop_instant",
                "started_at",
                "finished_at",
                "operator",
                "deleted",
                "uncertain",
                "remaining",
                "complete",
            },
        )
        self.assertEqual(receipt["schema"], "cya.backup-deletion-receipt/1")
        self.assertEqual(receipt["database"], DB_A)
        self.assertEqual(receipt["marker"], MARKER.removeprefix("prod/"))
        self.assertEqual(receipt["drop_instant"], "2026-12-07T07:08:09.123456Z")
        self.assertTrue(receipt["complete"])
        self.assertTrue(
            all(item["name"].startswith(("daily/", "monthly/")) for item in receipt["deleted"])
        )
        self.assertTrue(all(isinstance(item["size"], int) for item in receipt["deleted"]))
        self.assertTrue(all(item["reconciled"] is False for item in receipt["deleted"]))
        unicode_receipt = EXPIRY.make_receipt(
            result,
            self.config,
            "Équipe de garde",
            str(EXPIRY.uuid.uuid4()),
        )
        self.assertEqual(unicode_receipt["operator"], "Équipe de garde")

    def test_execute_refuses_to_mix_multiple_agencies_in_one_receipt(self):
        self.marker_store.append(
            version(f"prod/removed/{DB_B}--20261207T080809123456Z", "marker-2", size=0)
        )
        result = EXPIRY.expire(
            self.config,
            execute=True,
            client_factory=self.client_factory,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["markers"], [])
        self.assertEqual(self.clients["prod/daily/"].deleted, [])
        self.assertEqual(self.clients["prod/monthly/"].deleted, [])

    def test_execute_catches_a_backup_uploaded_after_the_marker_instant(self):
        self.daily_store.append(version(LATE_FULL, "late-daily-full"))
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)

        self.assertEqual(result["status"], "completed")
        self.assertIn("late-daily-full", {item["file_id"] for item in result["deleted"]})
        self.assertEqual([item["file_id"] for item in self.daily_store], ["other-agency"])

    def test_execute_persists_each_delete_attempt_and_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=journal,
                )
            finally:
                journal.close()

            entries = [
                json.loads(line)
                for line in Path(journal.path).read_text(encoding="utf-8").splitlines()
            ]
            if EXPIRY.os.name != "nt":
                self.assertEqual(Path(journal.path).stat().st_mode & 0o777, 0o600)

        self.assertEqual(result["status"], "completed")
        events = [entry["event"] for entry in entries]
        self.assertEqual(events[0], "run_started")
        self.assertEqual(events.count("delete_attempt"), 4)
        self.assertEqual(events.count("delete_confirmed"), 4)
        self.assertEqual(events[-1], "run_finished")
        self.assertEqual(len({entry["run_id"] for entry in entries}), 1)
        self.assertEqual(
            {entry["file_id"] for entry in entries if entry["event"] == "delete_confirmed"},
            {"daily-current", "daily-hidden", "daily-start", "monthly-current"},
        )
        self.assertTrue(all(item["reconciled"] is False for item in result["deleted"]))

    def test_restart_reconciles_an_interrupted_delete_from_the_private_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = EXPIRY.ReceiptJournal(directory)
            fields = {
                "database": DB_A,
                "scope": "daily",
                "file_name": DAILY_FULL,
                "file_id": "daily-current",
                "action": "upload",
                "size": 10,
            }
            previous.record("run_started", {"started_at": "2026-12-07T07:00:00.000000Z"})
            previous.record("delete_attempt", fields)
            previous.close()
            self.daily_store[:] = [
                item for item in self.daily_store if item["file_id"] != "daily-current"
            ]

            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        receipt = EXPIRY.make_receipt(
            result, self.config, "synthetic-custodian-host", current.run_id
        )
        recovered = {item["file_id"]: item for item in receipt["deleted"]}
        self.assertTrue(recovered["daily-current"]["reconciled"])
        self.assertTrue(
            all(
                item["reconciled"] is False
                for file_id, item in recovered.items()
                if file_id != "daily-current"
            )
        )
        self.assertTrue(receipt["complete"])

    def test_restart_recovers_when_confirmation_was_fsynced_but_receipt_was_not_spooled(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = EXPIRY.ReceiptJournal(directory)
            fields = {
                "database": DB_A,
                "scope": "monthly",
                "file_name": MONTHLY_FULL,
                "file_id": "monthly-current",
                "action": "upload",
                "size": 10,
            }
            previous.record("delete_attempt", fields)
            previous.record("delete_confirmed", {**fields, "reconciled": False})
            previous.close()
            self.monthly_store.clear()
            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        receipt = EXPIRY.make_receipt(
            result, self.config, "synthetic-custodian-host", current.run_id
        )
        recovered = {item["file_id"]: item for item in receipt["deleted"]}
        self.assertTrue(recovered["monthly-current"]["reconciled"])

    def test_durable_receipt_spool_prevents_replaying_its_deleted_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = EXPIRY.ReceiptJournal(directory)
            fields = {
                "database": DB_A,
                "scope": "daily",
                "file_name": DAILY_FULL,
                "file_id": "daily-current",
                "action": "upload",
                "size": 10,
            }
            previous.record("delete_attempt", fields)
            receipt = {
                "schema": "cya.backup-deletion-receipt/1",
                "receipt_id": previous.run_id,
                "database": DB_A,
                "marker": MARKER.removeprefix("prod/"),
                "drop_instant": "2026-12-07T07:08:09.123456Z",
                "started_at": "2026-12-07T07:09:00.000000Z",
                "finished_at": "2026-12-07T07:10:00.000000Z",
                "operator": "synthetic-custodian-host",
                "deleted": [
                    {
                        "name": DAILY_FULL.removeprefix("prod/"),
                        "file_id": "daily-current",
                        "size": 10,
                        "reconciled": False,
                    }
                ],
                "uncertain": [],
                "remaining": [],
                "complete": True,
            }
            previous.persist_receipt(EXPIRY.serialize_receipt(receipt) + b"\n")
            receipt_path = Path(directory) / f"agency-expiry-receipt-{previous.run_id}.json"
            if EXPIRY.os.name != "nt":
                self.assertEqual(receipt_path.stat().st_mode & 0o777, 0o600)
            previous.close()
            self.daily_store[:] = [
                item for item in self.daily_store if item["file_id"] != "daily-current"
            ]
            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        self.assertNotIn("daily-current", {item["file_id"] for item in result["deleted"]})

    def test_present_previous_attempt_is_retried_as_a_current_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = EXPIRY.ReceiptJournal(directory)
            previous.record(
                "delete_attempt",
                {
                    "database": DB_A,
                    "scope": "daily",
                    "file_name": DAILY_FULL,
                    "file_id": "daily-current",
                    "action": "upload",
                    "size": 10,
                },
            )
            previous.close()
            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        deleted = {item["file_id"]: item for item in result["deleted"]}
        self.assertFalse(deleted["daily-current"]["reconciled"])

    def test_malformed_prior_journal_prevents_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            broken = (
                Path(directory)
                / "agency-expiry-20261207T070809123456Z-00000000-0000-0000-0000-000000000001.jsonl"
            )
            broken.write_text("{not-json}\n", encoding="utf-8")
            if EXPIRY.os.name != "nt":
                broken.chmod(0o600)
            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.clients["prod/daily/"].deleted, [])
        self.assertEqual(self.clients["prod/monthly/"].deleted, [])

    def test_non_private_prior_journal_prevents_deletion(self):
        if EXPIRY.os.name == "nt":
            self.skipTest("POSIX journal permissions are unavailable")
        with tempfile.TemporaryDirectory() as directory:
            unsafe = (
                Path(directory)
                / "agency-expiry-20261207T070809123456Z-00000000-0000-0000-0000-000000000002.jsonl"
            )
            unsafe.write_text("{}\n", encoding="utf-8")
            unsafe.chmod(0o644)
            current = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=current,
                )
            finally:
                current.close()

        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.clients["prod/daily/"].deleted, [])
        self.assertEqual(self.clients["prod/monthly/"].deleted, [])

    def test_receipt_journal_rejects_a_group_or_world_accessible_directory(self):
        if EXPIRY.os.name == "nt":
            self.skipTest("POSIX directory ownership and permissions are unavailable")
        with tempfile.TemporaryDirectory() as directory:
            Path(directory).chmod(0o755)
            with self.assertRaisesRegex(EXPIRY.ExpiryError, "mode 0700"):
                EXPIRY.ReceiptJournal(directory)

    def test_failed_journal_write_prevents_the_next_delete(self):
        class BrokenJournal:
            path = "synthetic-receipt-path"
            run_id = "00000000-0000-0000-0000-000000000000"

            def prior_attempts(self, database, config):
                return []

            def record(self, event, fields=None):
                if event == "delete_attempt":
                    raise EXPIRY.ExpiryError("cannot persist receipt journal (OSError)")

        result = EXPIRY.expire(
            self.config,
            execute=True,
            client_factory=self.client_factory,
            journal=BrokenJournal(),
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["deleted"], [])
        self.assertEqual(self.clients["prod/daily/"].deleted, [])

    def test_partial_failure_returns_a_receipt_and_a_second_run_finishes(self):
        self.clients["prod/daily/"].fail_delete = 1
        with tempfile.TemporaryDirectory() as directory:
            journal = EXPIRY.ReceiptJournal(directory)
            try:
                failed = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=journal,
                )
            finally:
                journal.close()
            events = [
                json.loads(line)
                for line in Path(journal.path).read_text(encoding="utf-8").splitlines()
            ]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["summary"]["deleted_versions"], 1)
        self.assertEqual(len(failed["deleted"]), 1)
        self.assertEqual(failed["summary"]["uncertain_deletes"], 1)
        self.assertEqual(failed["uncertain_attempts"][0]["error"], "B2 request failed (HTTP 503)")
        self.assertIn("delete_uncertain", {row["event"] for row in events})
        receipt = EXPIRY.make_receipt(
            failed,
            self.config,
            "synthetic-custodian-host",
            str(EXPIRY.uuid.uuid4()),
        )
        self.assertFalse(receipt["complete"])
        self.assertEqual(receipt["uncertain"][0]["error"], "b2_request_failed")
        self.assertEqual(len(receipt["remaining"]), 3)

        self.clients["prod/daily/"].fail_delete = None
        retried = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(retried["status"], "completed")
        self.assertEqual(retried["summary"]["deleted_versions"], 3)

    def test_ambiguous_delete_is_reconciled_against_the_post_run_listing(self):
        self.clients["prod/daily/"].fail_after_delete = 1
        journal = None
        with tempfile.TemporaryDirectory() as directory:
            journal = EXPIRY.ReceiptJournal(directory)
            try:
                result = EXPIRY.expire(
                    self.config,
                    execute=True,
                    client_factory=self.client_factory,
                    journal=journal,
                )
            finally:
                journal.close()
            events = [
                json.loads(line)
                for line in Path(journal.path).read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(result["status"], "failed")
        self.assertEqual([item["file_id"] for item in result["deleted"]], ["daily-current"])
        self.assertEqual(result["uncertain_attempts"], [])
        self.assertIn("delete_reconciled", {row["event"] for row in events})

    def test_malformed_marker_fails_before_any_backup_deletion(self):
        self.marker_store.append(
            version("prod/removed/not-a-database--20261207T070809123456Z", "bad")
        )
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["deleted"], [])
        self.assertEqual(self.clients["prod/daily/"].deleted, [])

    def test_invalid_marker_timestamp_fails_before_any_backup_deletion(self):
        self.marker_store[0]["file_name"] = f"prod/removed/{DB_A}--20260231T070809123456Z"
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["deleted"], [])

    def test_marker_timestamp_must_use_six_fractional_digits(self):
        self.marker_store[0]["file_name"] = f"prod/removed/{DB_A}--20261207T070809123456789Z"
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["deleted"], [])

    def test_removal_marker_must_be_an_empty_uploaded_object(self):
        self.marker_store[0]["size"] = 1
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.clients["prod/daily/"].deleted, [])

    def test_hidden_marker_version_alone_does_not_authorize_deletion(self):
        self.marker_store[0]["action"] = "hide"
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.clients["prod/daily/"].deleted, [])

    def test_malformed_matching_backup_name_fails_before_any_deletion(self):
        self.daily_store.append(
            version(f"prod/daily/full-{DB_A}-not-a-full.sql.gz.gpg", "bad-full")
        )
        result = EXPIRY.expire(self.config, execute=True, client_factory=self.client_factory)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["deleted"], [])

    def test_config_is_data_not_executable_shell_and_rejects_duplicate_entries(self):
        contents = [
            "BUCKET_ID=syntheticbucketid",
            "STORE_PREFIX=prod/",
            "REMOVED_KEY_ID=synthetic-id",
            "REMOVED_KEY=synthetic-key",
            "DAILY_KEY_ID=synthetic-id",
            "DAILY_KEY=synthetic-key",
            "MONTHLY_KEY_ID=synthetic-id",
            "MONTHLY_KEY=synthetic-key",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "expiry.conf"
            path.write_text("\n".join(contents) + "\n", encoding="utf-8")
            path.chmod(0o600)
            config = EXPIRY.read_config(str(path))
            self.assertEqual(config["store_prefix"], "prod/")
            path.write_text("BUCKET_ID=first\nBUCKET_ID=second\n", encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaises(EXPIRY.ExpiryError):
                EXPIRY.read_config(str(path))
            if EXPIRY.os.name != "nt":
                path.write_text("BUCKET_ID=syntheticbucketid\n", encoding="utf-8")
                path.chmod(0o640)
                with self.assertRaisesRegex(EXPIRY.ExpiryError, "mode 0600"):
                    EXPIRY.read_config(str(path))
                path.chmod(0o600)
                link = Path(directory) / "expiry-link.conf"
                link.symlink_to(path)
                with self.assertRaisesRegex(EXPIRY.ExpiryError, "safely open config"):
                    EXPIRY.read_config(str(link))

    def test_native_api_redirects_fail_before_authorization_can_be_forwarded(self):
        for credentials, expected_authorization in (
            ({"bearer": "synthetic-token"}, "Bearer synthetic-token"),
            ({"basic": ("synthetic-id", "synthetic-key")}, "Basic "),
        ):
            requests = []

            class RedirectingOpener:
                def open(self, request, timeout, observed=requests):
                    observed.append((request.full_url, request.get_header("Authorization")))
                    return EXPIRY.NoRedirectHandler().redirect_request(
                        request,
                        None,
                        302,
                        "Found",
                        {},
                        "https://attacker.invalid/collect",
                    )

            original = EXPIRY.build_opener

            def opener_factory(handler):
                self.assertIs(handler, EXPIRY.NoRedirectHandler)
                return RedirectingOpener()

            try:
                EXPIRY.build_opener = opener_factory
                with self.assertRaisesRegex(EXPIRY.ExpiryError, "HTTP 302"):
                    EXPIRY.request_json(EXPIRY.AUTHORIZE_URL, "GET", **credentials)
            finally:
                EXPIRY.build_opener = original

            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0][0], EXPIRY.AUTHORIZE_URL)
            if expected_authorization == "Basic ":
                self.assertTrue(requests[0][1].startswith(expected_authorization))
            else:
                self.assertEqual(requests[0][1], expected_authorization)

    def test_native_api_key_must_have_exact_prefix_and_capability_scope(self):
        auth = {
            "authorizationToken": "synthetic-token",
            "apiInfo": {
                "storageApi": {
                    "apiUrl": "https://api001.backblazeb2.com",
                    "allowed": {
                        "buckets": [{"id": "syntheticbucketid", "name": "synthetic"}],
                        "capabilities": ["listFiles", "deleteFiles", "readFiles"],
                        "namePrefix": "prod/daily/",
                    },
                }
            },
        }
        original = EXPIRY.request_json
        try:
            EXPIRY.request_json = lambda *args, **kwargs: auth
            with self.assertRaises(EXPIRY.ExpiryError):
                EXPIRY.B2Client(
                    {"key_id": "id", "key": "secret"},
                    "syntheticbucketid",
                    "prod/daily/",
                    {"listFiles", "deleteFiles"},
                )
        finally:
            EXPIRY.request_json = original
        auth["apiInfo"]["storageApi"]["apiUrl"] = "https://api001.backblazeb2.com.attacker.invalid"
        auth["apiInfo"]["storageApi"]["allowed"]["capabilities"] = [
            "listFiles",
            "deleteFiles",
        ]
        try:
            EXPIRY.request_json = lambda *args, **kwargs: auth
            with self.assertRaisesRegex(EXPIRY.ExpiryError, "invalid API URL"):
                EXPIRY.B2Client(
                    {"key_id": "id", "key": "secret"},
                    "syntheticbucketid",
                    "prod/daily/",
                    {"listFiles", "deleteFiles"},
                )
        finally:
            EXPIRY.request_json = original

    def test_native_api_uses_scoped_authorization_and_deletes_one_listed_version(self):
        auth = {
            "authorizationToken": "synthetic-token",
            "apiInfo": {
                "storageApi": {
                    "apiUrl": "https://api001.backblazeb2.com",
                    "allowed": {
                        "buckets": [{"id": "syntheticbucketid", "name": "synthetic"}],
                        "capabilities": ["listFiles", "deleteFiles"],
                        "namePrefix": "prod/daily/",
                    },
                }
            },
        }
        calls = []

        def request(url, method, payload=None, bearer=None, basic=None):
            calls.append((url, method, payload, bearer, basic))
            return (
                auth
                if url == EXPIRY.AUTHORIZE_URL
                else {"fileId": "version-1", "fileName": DAILY_FULL}
            )

        original = EXPIRY.request_json
        try:
            EXPIRY.request_json = request
            client = EXPIRY.B2Client(
                {"key_id": "synthetic-id", "key": "synthetic-key"},
                "syntheticbucketid",
                "prod/daily/",
                {"listFiles", "deleteFiles"},
            )
            file = version(DAILY_FULL, "version-1")
            client.delete_version(file)
        finally:
            EXPIRY.request_json = original
        self.assertEqual(calls[0][4], ("synthetic-id", "synthetic-key"))
        self.assertEqual(
            calls[1][0], "https://api001.backblazeb2.com/b2api/v4/b2_delete_file_version"
        )
        self.assertEqual(calls[1][2], {"fileName": DAILY_FULL, "fileId": "version-1"})
        self.assertEqual(calls[1][3], "synthetic-token")

    def test_page_listing_follows_the_native_api_cursor(self):
        client = object.__new__(EXPIRY.B2Client)
        client.api_url = "https://api001.backblazeb2.com"
        client.token = "synthetic-token"
        client.bucket_id = "syntheticbucketid"
        first = {
            "files": [
                {
                    "fileName": "prod/daily/first",
                    "fileId": "one",
                    "action": "upload",
                    "bucketId": "syntheticbucketid",
                    "contentLength": 10,
                }
            ],
            "nextFileName": "prod/daily/next",
            "nextFileId": "two",
        }
        last = {
            "files": [
                {
                    "fileName": "prod/daily/next",
                    "fileId": "two",
                    "action": "upload",
                    "bucketId": "syntheticbucketid",
                    "contentLength": 10,
                }
            ],
            "nextFileName": None,
            "nextFileId": None,
        }
        responses = iter((first, last))
        calls = []
        original = EXPIRY.request_json
        try:
            EXPIRY.request_json = lambda *args, **kwargs: (
                calls.append((args, kwargs)) or next(responses)
            )
            found = client.list_versions("prod/daily/")
        finally:
            EXPIRY.request_json = original
        self.assertEqual([entry["file_id"] for entry in found], ["one", "two"])
        self.assertEqual(calls[1][0][2]["startFileName"], "prod/daily/next")
        self.assertEqual(calls[1][0][2]["startFileId"], "two")

    def test_page_listing_rejects_repeated_tokens(self):
        client = object.__new__(EXPIRY.B2Client)
        client.api_url = "https://api001.backblazeb2.com"
        client.token = "synthetic-token"
        client.bucket_id = "syntheticbucketid"
        response = {
            "files": [],
            "nextFileName": "prod/daily/next",
            "nextFileId": "same-token",
        }
        original = EXPIRY.request_json
        try:
            EXPIRY.request_json = lambda *args, **kwargs: response
            with self.assertRaisesRegex(EXPIRY.ExpiryError, "repeated a pagination token"):
                client.list_versions("prod/daily/")
        finally:
            EXPIRY.request_json = original


if __name__ == "__main__":
    unittest.main()
