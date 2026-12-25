"""Backup retention and pruning (issue #370; SPEC 11.0.0 DEP-8, TEN-14), offline.

The store layout (daily/, monthly/, binlog/), cya-binlog-prune and cya-backup-retention-check run
against the stand-ins of cya.tests.test_backup_scripts, with a test-only clock (CYA_BACKUP_NOW).
"""

import ast
import fcntl
import gzip
import os
import re
import runpy
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from django.test import SimpleTestCase

from cya.routing import capacity
from cya.tests.test_backup_scripts import SCRIPTS, SOURCE_ID, BackupScriptCase

HOUR = 3600
DAY = 24 * HOUR
PRUNE_AGE = 29 * DAY + 12 * HOUR
ALERT_AGE = 29 * DAY + 15 * HOUR
TEN_14 = 30 * DAY
NOW = int(datetime(2026, 12, 15, 12, 0, tzinfo=UTC).timestamp())
DEPLOY = SCRIPTS.parent


def stamp(seconds, nanos=0):
    moment = datetime.fromtimestamp(int(seconds), UTC)
    return f"{moment:%Y%m%dT%H%M%S}{nanos:09d}"


def log_name(number, seconds, source=SOURCE_ID, nanos=0):
    return (
        f"binlog-{source}-mariadb-bin.{number:06d}--{stamp(seconds, nanos)}Z-{uuid.uuid4()}.gz.gpg"
    )


UUID_OK = "0000000a-0000-4000-8000-00000000000b"  # has letters, so .upper() changes it
LEAP_DAY = "20240229T000000000000000"


def odd_log_name(stamp_text, uuid_text, number=3):
    """A shipped-log name with the stamp and UUID given verbatim, valid or not."""
    return f"binlog-{SOURCE_ID}-mariadb-bin.{number:06d}--{stamp_text}Z-{uuid_text}.gz.gpg"


def full_name(seconds, database="cya_synthetic", source=SOURCE_ID):
    return f"full-{database}-{source}-{stamp(seconds)}Z-{uuid.uuid4()}.sql.gz.gpg"


def ship_times(start, now, every=HOUR):
    """Ship stamps from start to now: every `every`, then every 5 minutes in the last hour."""
    times, seconds = [], start
    while seconds < now:
        times.append(seconds)
        seconds += 300 if now - seconds <= HOUR else min(every, now - HOUR - seconds)
    return times


def start_log(logs, seconds):
    """The number of the newest of logs [(number, seconds)] shipped by then, else the first."""
    shipped = [number for number, at in logs if at <= seconds]
    return shipped[-1] if shipped else logs[0][0]


def position(log):
    return f"-- CHANGE MASTER TO MASTER_LOG_FILE='{log}', MASTER_LOG_POS=344;\n"


def utc(seconds):
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d %H:%M:%S")


class StoreCase(BackupScriptCase):
    """An rclone store: backup:synthetic/agency is the directory remote-store."""

    def setUp(self):
        super().setUp()
        self.prune_config = self.conf / "rclone-prune.conf"
        self.prune_config.write_text("synthetic prune config\n")
        self.prune_config.chmod(0o600)
        (self.conf / "backup.conf").write_text(
            f"BACKUP_SOURCE_ID={SOURCE_ID}\n"
            "STORE_TYPE=rclone\nSTORE=backup:synthetic/agency\n"
            f"RCLONE_CONFIG={self.conf / 'rclone.conf'}\nRECIPIENT=SYNTHETICKEY\n"
            f"PRUNE_RCLONE_CONFIG={self.prune_config}\nROUTING_DATABASE=cya_synthetic\n"
        )
        (self.conf / "retention-check.conf").write_text(
            f"STORE=backup:synthetic/agency\nRCLONE_CONFIG={self.conf / 'rclone.conf'}\n"
            "DATABASES=cya_synthetic\n"
        )
        self.remote = self.dir / "remote-store"

    def put(self, key, content="synthetic"):
        path = self.remote / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(content.encode()))
        return key

    def put_daily(self, seconds, start, content="synthetic"):
        """A daily full, the empty start marker cya-backup-full uploads before it, and the
        record of the cya-backup-full-all cycle it belongs to."""
        self.put_cycle(seconds)
        name = full_name(seconds)
        self.put("daily/" + name, content)
        marker = (
            self.remote
            / "daily"
            / (name[: -len(".sql.gz.gpg")] + f".start-mariadb-bin.{start:06d}")
        )
        marker.write_bytes(b"")
        return name

    def put_cycle(self, seconds, databases=("cya_synthetic",), count=None, complete=True):
        """cya-backup-full-all's empty record of a cycle's databases; count overrides the
        completion marker's, and complete=False leaves it out. Returns the keys."""
        prefix = f"daily/cycle-{SOURCE_ID}-{stamp(seconds)}Z-{uuid.uuid4()}"
        keys = [f"{prefix}.db-{name}" for name in databases]
        if complete:
            keys.append(f"{prefix}.complete-{len(databases) if count is None else count}")
        for key in keys:
            path = self.remote / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        return keys

    def marker_of(self, seconds):
        (key,) = [k for k in self.keys("daily") if f"-{stamp(seconds)}Z-" in k and ".start-" in k]
        return key

    def fulls(self, prefix):
        return [key for key in self.keys(prefix) if key.endswith(".sql.gz.gpg")]

    def keys(self, prefix=""):
        root = self.remote / prefix
        if not root.exists():
            return []
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


class LayoutTests(StoreCase):
    def test_a_full_backup_goes_to_daily_and_the_months_first_also_to_monthly(self):
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        (daily,) = self.fulls("daily")
        self.assertEqual(self.keys("monthly"), [daily])  # the same name under both prefixes
        self.assertEqual(
            (self.remote / "daily" / daily).read_bytes(),
            (self.remote / "monthly" / daily).read_bytes(),
        )
        month = re.search(r"-(\d{6})\d{2}T", daily)[1]
        self.assertEqual((self.chain_state / "monthly" / "cya_synthetic").read_text(), month + "\n")
        # The month's later fulls go to daily/ only.
        again = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(self.fulls("daily")), 2)
        self.assertEqual(self.keys("monthly"), [daily])
        self.assertEqual(self.keys("binlog"), [])

    def test_each_daily_full_records_the_log_it_starts_from(self):
        # Codex finding on #390: the store check needs each full's start log, not an inference.
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        (full,) = self.fulls("daily")
        marker = full[: -len(".sql.gz.gpg")] + ".start-mariadb-bin.000005"
        self.assertEqual(sorted(self.keys("daily")), sorted([full, marker]))
        self.assertEqual((self.remote / "daily" / marker).read_bytes(), b"")
        calls = [line for line in self.lines("rclone-calls") if "copyto" in line]
        self.assertIn(".start-", calls[0])  # the marker goes first
        self.assertEqual(self.keys("monthly"), [full])  # monthly/ gets no marker

    def test_a_new_month_gets_a_monthly_copy(self):
        self.chain_state.joinpath("monthly").mkdir()
        (self.chain_state / "monthly" / "cya_synthetic").write_text("202001\n")
        result = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.keys("monthly")), 1)

    def test_a_failed_monthly_upload_fails_the_run_and_is_retried_next_night(self):
        failed = self.run_script(
            "cya-backup-full", "cya_synthetic", RCLONE_UPLOAD_FAIL_MATCH="/monthly/"
        )
        self.assertEqual(failed.returncode, 1)
        self.assertIn("monthly copy", failed.stderr)
        # The daily backup itself succeeded and moved the shipping start; no marker was written.
        self.assertEqual(len(self.fulls("daily")), 1)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")
        self.assertEqual(self.keys("monthly"), [])
        self.assertFalse((self.chain_state / "monthly" / "cya_synthetic").exists())
        retried = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(len(self.fulls("daily")), 2)
        self.assertEqual(len(self.keys("monthly")), 1)
        self.assertTrue((self.chain_state / "monthly" / "cya_synthetic").exists())

    def start_held_full(self, **extra):
        """A full backup whose upload matching RCLONE_UPLOAD_BLOCK_MATCH is held open."""
        full = subprocess.Popen(
            ["bash", str(SCRIPTS / "cya-backup-full"), "cya_synthetic"],
            env={**self.env, **extra},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: full.poll() is None and full.kill())
        blocked = self.dir / "upload-blocked"
        for _ in range(300):
            if blocked.exists() or full.poll() is not None:
                break
            time.sleep(0.1)
        self.assertTrue(blocked.exists(), "the full backup's upload never started")
        return full

    def ship_two_logs_meanwhile(self):
        """The full started mariadb-bin.000005 and is still uploading: shipping goes on."""
        shipped = self.run_script("cya-backup-binlog")
        self.assertEqual(shipped.returncode, 0, shipped.stderr)
        self.binlog("mariadb-bin.000005")
        (self.dir / "current").write_text("mariadb-bin.000006\n")
        shipped = self.run_script("cya-backup-binlog")
        self.assertEqual(shipped.returncode, 0, shipped.stderr)
        self.assertEqual(
            self.lines(f"state/{SOURCE_ID}/shipped"),
            [f"{SOURCE_ID}:mariadb-bin.000004", f"{SOURCE_ID}:mariadb-bin.000005"],
        )

    def release(self, full):
        (self.dir / "upload-release").touch()
        _out, err = full.communicate(timeout=60)
        return full.returncode, err

    def test_logs_keep_shipping_while_a_full_backup_uploads(self):
        # Codex finding on #390: a slow full upload must not hold up shipping (DEP-6's RPO).
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        full = self.start_held_full(RCLONE_UPLOAD_BLOCK_MATCH="daily/")
        self.ship_two_logs_meanwhile()
        self.assertIsNone(full.poll())
        self.assertEqual(self.fulls("daily"), [])
        # The old start stays in force until the upload succeeds.
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000004\n")
        returncode, err = self.release(full)
        self.assertEqual(returncode, 0, err)
        self.assertEqual(len(self.fulls("daily")), 1)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")

    def test_logs_keep_shipping_while_the_monthly_copy_uploads(self):
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        full = self.start_held_full(RCLONE_UPLOAD_BLOCK_MATCH="monthly/")
        self.ship_two_logs_meanwhile()
        self.assertIsNone(full.poll())
        returncode, err = self.release(full)
        self.assertEqual(returncode, 0, err)
        self.assertEqual(len(self.keys("monthly")), 1)

    def test_a_slow_upload_that_fails_keeps_the_old_chain(self):
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        full = self.start_held_full(
            RCLONE_UPLOAD_BLOCK_MATCH="daily/", RCLONE_UPLOAD_FAIL_MATCH="daily/"
        )
        self.ship_two_logs_meanwhile()
        returncode, _err = self.release(full)
        self.assertNotEqual(returncode, 0)
        self.assertEqual(self.fulls("daily"), [])
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000004\n")
        # Shipping goes on from the old start: the previous full's chain stays whole.
        self.binlog("mariadb-bin.000006")
        (self.dir / "current").write_text("mariadb-bin.000007\n")
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)
        self.assertEqual(len(self.lines(f"state/{SOURCE_ID}/shipped")), 3)

    def test_full_backups_run_one_at_a_time(self):
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        first = self.start_held_full(RCLONE_UPLOAD_BLOCK_MATCH="daily/")
        second = subprocess.Popen(
            ["bash", str(SCRIPTS / "cya-backup-full"), "cya_synthetic"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: second.poll() is None and second.kill())
        time.sleep(1)
        self.assertIsNone(second.poll())
        self.assertEqual(self.lines("flushes"), ["flush"])  # the second waits before its FLUSH
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)  # shipping does not
        returncode, err = self.release(first)
        self.assertEqual(returncode, 0, err)
        _out, err = second.communicate(timeout=60)
        self.assertEqual(second.returncode, 0, err)
        self.assertEqual(len(self.fulls("daily")), 2)

    def test_the_shipping_start_never_skips_an_unshipped_log_nor_moves_back(self):
        self.binlog("mariadb-bin.000003")
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        # 000003 failed to ship; 000004 shipped. The full starts 000005.
        (self.chain_state / "shipped").write_text(f"{SOURCE_ID}:mariadb-bin.000004\n")
        full = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("mariadb-bin.000003 is not shipped yet", full.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)
        self.assertEqual(self.run_script("cya-backup-full", "cya_synthetic").returncode, 0)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")
        # Another full that started an older log (a concurrent run) never moves it back.
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000009\n")
        self.assertEqual(self.run_script("cya-backup-full", "cya_synthetic").returncode, 0)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000009\n")

    def long_ledger(self, entries):
        """A shipped ledger of `entries` logs, mariadb-bin.000001 on, as years of shipping leave."""
        ledger = self.chain_state / "shipped"
        ledger.write_text(
            "".join(f"{SOURCE_ID}:mariadb-bin.{n:06d}\n" for n in range(1, entries + 1))
        )
        return ledger

    def test_the_shipped_ledger_is_compacted_when_the_start_moves(self):
        # Codex on #390: the ledger was append-only and scanned once per log. 200,000 entries
        # are about 9 months at the 728-log daily ceiling.
        ledger = self.long_ledger(200_000)
        for n in (200_001, 200_002, 200_003, 200_004):
            self.binlog(f"mariadb-bin.{n:06d}")
        with ledger.open("a") as f:  # 200003 failed to ship; the others shipped
            f.write(f"{SOURCE_ID}:mariadb-bin.200001\n{SOURCE_ID}:mariadb-bin.200002\n")
            f.write(f"{SOURCE_ID}:mariadb-bin.200004\n")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.200001\n")
        (self.dir / "current").write_text("mariadb-bin.200005\n")
        full = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(full.returncode, 0, full.stderr)
        # The start stays at the unshipped log, and the ledger keeps only what it may still need.
        self.assertIn("mariadb-bin.200003 is not shipped yet", full.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.200003\n")
        self.assertEqual(
            self.lines(f"state/{SOURCE_ID}/shipped"), [f"{SOURCE_ID}:mariadb-bin.200004"]
        )
        self.assertFalse((self.chain_state / "shipped.new").exists())
        # Shipping sends 200003 alone (200004 is still recorded), and the next full moves on.
        (self.dir / "current").write_text("mariadb-bin.200006\n")
        self.binlog("mariadb-bin.200005")
        ship = self.run_script("cya-backup-binlog")
        self.assertEqual(ship.returncode, 0, ship.stderr)
        self.assertIn("shipped=2", ship.stdout)  # 200003 and 200005
        self.assertEqual(
            sorted(k.split("--")[0][-6:] for k in self.keys("binlog")), ["200003", "200005"]
        )
        full = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.200006\n")
        self.assertEqual(self.lines(f"state/{SOURCE_ID}/shipped"), [])

    def test_a_failed_compaction_leaves_the_old_ledger(self):
        # A crash or failure before the rename leaves the old ledger whole; the run warns.
        ledger = self.long_ledger(1000)
        before = ledger.read_text()
        (self.chain_state / "binlog-from").write_text("mariadb-bin.001001\n")
        (self.chain_state / "shipped.new").write_text("left by a crash\n")
        failing = self.dir / "bin" / "sync"
        failing.write_text("#!/bin/bash\nexit 1\n")
        failing.chmod(0o700)
        full = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("could not compact the shipped ledger; it is unchanged", full.stderr)
        self.assertEqual(ledger.read_text(), before)
        self.assertFalse((self.chain_state / "shipped.new").exists())
        # The next run compacts it.
        failing.unlink()
        full = self.run_script("cya-backup-full", "cya_synthetic")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertEqual(self.lines(f"state/{SOURCE_ID}/shipped"), [])

    def test_a_long_ledger_is_read_once_per_shipping_run(self):
        # 200,000 entries, 30 logs to ship: one pass over the ledger, not one per log.
        self.long_ledger(200_000)
        (self.chain_state / "binlog-from").write_text("mariadb-bin.200001\n")
        for n in range(200_001, 200_031):
            self.binlog(f"mariadb-bin.{n:06d}")
        (self.dir / "current").write_text("mariadb-bin.200031\n")
        ship = self.run_script("cya-backup-binlog")
        self.assertEqual(ship.returncode, 0, ship.stderr)
        self.assertIn("shipped=30", ship.stdout)
        script = (SCRIPTS / "cya-backup-binlog").read_text()
        self.assertNotIn("grep", script)  # no per-log scan of the ledger

    def test_a_failed_log_listing_never_moves_the_shipping_start(self):
        # Fresh-eyes finding: the listing that guards unshipped logs must not fail silently.
        self.binlog("mariadb-bin.000003")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        result = self.run_script("cya-backup-full", "cya_synthetic", SHOW_LOGS_FAIL=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")

    def test_a_failed_log_listing_fails_the_shipping_run(self):
        # Codex on #390: the listing was a for list, where a failed query gave an empty list and
        # a successful run with shipped=0.
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        result = self.run_script("cya-backup-binlog", SHOW_LOGS_FAIL=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("shipped=", result.stdout)
        self.assertEqual(self.keys("binlog"), [])
        result = self.run_script("cya-backup-binlog")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("shipped=1", result.stdout)

    def test_a_full_past_six_hours_from_its_lock_is_not_uploaded(self):
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        # The limit's boundary, scaled down: 4 seconds, against a dump of 0 and of 4.
        quick = self.run_script("cya-backup-full", "cya_synthetic", CYA_BACKUP_FULL_LIMIT=4)
        self.assertEqual(quick.returncode, 0, quick.stderr)
        for key in self.keys("daily"):
            (self.remote / "daily" / key).unlink()
        for key in self.keys("monthly"):
            (self.remote / "monthly" / key).unlink()
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        result = self.run_script(
            "cya-backup-full", "cya_synthetic", CYA_BACKUP_FULL_LIMIT=4, DUMP_SLEEP=4
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("from the lock to the stamp; not uploaded", result.stderr)
        self.assertEqual(self.keys(), [])
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000004\n")

    def test_the_upload_accepts_only_the_three_prefixes(self):
        source = self.dir / "object"
        source.write_text("x")
        marker = "removed/cyaa" + "a" * 32 + "--20261207T142800123456Z"
        for name in (
            "other/x.gpg",
            "daily/sub/x.gpg",
            "../x.gpg",
            "daily/",
            # removed/ takes only a removal marker (TEN-14, issue #335).
            "removed/x.gpg",
            "removed/cyaa" + "a" * 32 + "--20261207T142800Z",
            marker + "x",
            "removed/" + marker,
        ):
            with self.subTest(name):
                result = self.run_script("cya-backup-upload", str(source), name)
                self.assertEqual(result.returncode, 2)
        marked = self.run_script("cya-backup-upload", str(source), marker)
        self.assertEqual(marked.returncode, 0, marked.stderr)
        self.assertIn(marker.removeprefix("removed/"), self.keys("removed"))
        (self.conf / "backup.conf").write_text("STORE=backup@store.example.test:\nRECIPIENT=K\n")
        flat = self.run_script("cya-backup-upload", str(source), "daily/x.gpg")
        self.assertEqual(flat.returncode, 2)  # the legacy SSH store stays flat

    def test_restore_reads_the_prefixed_layout_with_the_default_listing(self):
        self.binlog("mariadb-bin.000005", "log 5")
        full = self.run_script(
            "cya-backup-full", "cya_synthetic", DUMP_POSITION=position("mariadb-bin.000005")
        )
        self.assertEqual(full.returncode, 0, full.stderr)
        for name in ("mariadb-bin.000006", "mariadb-bin.000007"):
            self.binlog(name, f"log {name}")
        (self.dir / "current").write_text("mariadb-bin.000007\n")
        shipped = self.run_script("cya-backup-binlog")
        self.assertEqual(shipped.returncode, 0, shipped.stderr)
        self.assertEqual(len(self.keys("binlog")), 2)
        (self.dir / "rclone-calls").unlink()
        result = self.run_script(
            "cya-restore",
            "backup:synthetic/agency",
            str(self.dir / "gnupg"),
            "cya_synthetic",
            "cya_restored",
            "2099-01-01 00:00:00",
            str(self.conf / "rclone.conf"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        replay = self.args("binlog-args")
        self.assertEqual(
            [Path(p).name for p in replay if not p.startswith("--")],
            ["mariadb-bin.000005", "mariadb-bin.000006"],
        )
        listing, *copies = self.lines("rclone-calls")
        self.assertIn("lsf --files-only --recursive backup:synthetic/agency", listing)
        self.assertNotIn("versions", listing)
        self.assertEqual(len(copies), 3)  # one full (daily or monthly copy) and two logs
        self.assertTrue(any("/binlog/" in line for line in copies))


class PruneTests(StoreCase):
    def prune(self, *args, now=NOW, **extra):
        extra.setdefault("RCLONE_REMOTE_TYPE", "b2")
        return self.run_script("cya-binlog-prune", *args, CYA_BACKUP_NOW=now, **extra)

    def counts(self, result):
        return dict(re.findall(r"(\w+)=(\d+)", result.stdout.strip().splitlines()[-1]))

    def test_the_threshold_is_29_days_12_hours_to_the_second(self):
        due = self.put("binlog/" + log_name(1, NOW - PRUNE_AGE))
        older = self.put("binlog/" + log_name(2, NOW - PRUNE_AGE - DAY))
        young = self.put("binlog/" + log_name(3, NOW - PRUNE_AGE + 1))
        just_young = self.put("binlog/" + log_name(4, NOW - PRUNE_AGE, nanos=1))
        result = self.prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.keys("binlog"), sorted(k[len("binlog/") :] for k in (young, just_young))
        )
        self.assertEqual(self.lines("deleted"), [older[7:], due[7:]])  # oldest first
        self.assertEqual(self.counts(result)["deleted"], "2")
        self.assertIn("--b2-hard-delete", self.lines("rclone-calls")[-1])

    def test_deletes_only_what_it_listed_never_by_name_lookup(self):
        # With --no-traverse, rclone's b2 backend reads each named object with a HEAD by
        # name, which needs readFiles; the delete key has only listFiles and deleteFiles.
        self.put("binlog/" + log_name(1, NOW - PRUNE_AGE - DAY))
        result = self.prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        (delete,) = [line for line in self.lines("rclone-calls") if " delete " in line]
        self.assertNotIn("--no-traverse", delete.split())
        self.assertIn("--files-from-raw", delete.split())
        self.assertTrue(delete.endswith("backup:synthetic/agency/binlog/"))

    def test_deletes_oldest_first_in_batches_and_never_outside_binlog(self):
        ages = [PRUNE_AGE + (n * 7919 % 250) * 60 for n in range(250)]
        for number, age in enumerate(ages):
            self.put("binlog/" + log_name(number, NOW - age))
        self.put("daily/" + full_name(NOW - 40 * DAY))
        self.put("monthly/" + full_name(NOW - 40 * DAY))
        result = self.prune()
        self.assertEqual(result.returncode, 0, result.stderr)
        deleted = self.lines("deleted")
        self.assertEqual(len(deleted), 250)
        stamps = [re.search(r"--(\d{8}T\d{15})Z", name)[1] for name in deleted]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(self.lines("delete-count"), ["3"])  # 100, 100 and 50
        self.assertEqual(self.keys("binlog"), [])
        self.assertEqual(len(self.fulls("daily")) + len(self.keys("monthly")), 2)
        listing = next(line for line in self.lines("rclone-calls") if " lsf " in line)
        self.assertTrue(listing.endswith("backup:synthetic/agency/binlog/"))

    def test_an_interrupted_run_is_finished_by_the_next(self):
        for number in range(250):
            self.put("binlog/" + log_name(number, NOW - PRUNE_AGE - number * 60))
        failed = self.prune(RCLONE_DELETE_FAIL_AFTER=1)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("next run retries", failed.stderr)
        self.assertEqual(self.counts(failed)["deleted"], "100")
        self.assertEqual(len(self.keys("binlog")), 150)
        # The oldest went first: what is left is the youngest of what was due.
        left = sorted(int(re.search(r"\.(\d{6})--", k)[1]) for k in self.keys("binlog"))
        self.assertEqual(left, list(range(150)))
        (self.dir / "delete-count").unlink()
        retried = self.prune()
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(self.keys("binlog"), [])
        again = self.prune()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.counts(again)["due"], "0")

    def test_names_that_do_not_parse_are_kept_and_fail_the_run(self):
        self.put("binlog/" + log_name(1, NOW - 40 * DAY))
        # A real leap day is a valid, due stamp.
        self.put(f"binlog/binlog-{SOURCE_ID}-mariadb-bin.000005--{LEAP_DAY}Z-{UUID_OK}.gz.gpg")
        bad = [
            "binlog/binlog-mariadb-bin.000001.gz.gpg",
            "binlog/" + log_name(2, NOW - 40 * DAY).replace("--2026", "--2026x"),
            "binlog/" + odd_log_name("20261301T000000000000000", UUID_OK),  # month 13
            "binlog/nested/" + log_name(4, NOW - 40 * DAY),
            "binlog/" + odd_log_name("20260231T000000000000000", UUID_OK),  # Feb 31
            "binlog/" + odd_log_name("20250229T000000000000000", UUID_OK),  # not a leap year
            # Codex on #390: zero fields are malformed, kept rather than deleted.
            "binlog/" + odd_log_name("20240100T000000000000000", UUID_OK, 6),  # day 00
            "binlog/" + odd_log_name("20240001T000000000000000", UUID_OK, 7),  # month 00
            "binlog/" + odd_log_name("00000101T000000000000000", UUID_OK, 8),  # year 0000
            "binlog/" + odd_log_name("20260430T000000000000000", "-" * 36),
            "binlog/" + odd_log_name("20260430T000000000000000", UUID_OK.upper()),
            "binlog/" + odd_log_name("20260430T000000000000000", "0" * 32 + "----"),
        ]
        for key in bad:
            self.put(key)
        result = self.prune()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{len(bad)} names under binlog/ are not shipped logs", result.stderr)
        self.assertEqual(self.counts(result)["deleted"], "2")
        self.assertEqual(self.keys("binlog"), sorted(k[len("binlog/") :] for k in bad))

    def test_a_dry_run_deletes_nothing(self):
        for number in range(3):
            self.put("binlog/" + log_name(number, NOW - 40 * DAY))
        result = self.prune("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {k: self.counts(result)[k] for k in ("due", "deleted", "dry_run")},
            {"due": "3", "deleted": "0", "dry_run": "1"},
        )
        self.assertEqual(len(self.keys("binlog")), 3)
        self.assertFalse(any(" delete " in line for line in self.lines("rclone-calls")))

    def test_it_logs_counts_and_time_only(self):
        name = self.put("binlog/" + log_name(1, NOW - 40 * DAY))
        result = self.prune()
        self.assertRegex(
            result.stdout,
            r"^cya-binlog-prune: listed=1 due=1 deleted=1 refused=0 dry_run=0 seconds=\d+\n$",
        )
        self.assertNotIn(name[7:20], result.stdout + result.stderr)

    def test_refusals_delete_nothing(self):
        self.put("binlog/" + log_name(1, NOW - 40 * DAY))
        self.assertEqual(self.prune("--force").returncode, 2)
        # Through B2's S3 interface a delete only hides: refused before listing.
        s3 = self.prune(RCLONE_REMOTE_TYPE="s3")
        self.assertEqual(s3.returncode, 1)
        self.assertIn("native b2 remote", s3.stderr)
        self.prune_config.chmod(0o640)
        shared = self.prune()
        self.assertEqual(shared.returncode, 1)
        self.assertIn("readable only by its owner", shared.stderr)
        self.prune_config.chmod(0o600)
        config = (self.conf / "backup.conf").read_text()
        (self.conf / "backup.conf").write_text(
            config.replace("STORE_TYPE=rclone", "STORE_TYPE=ssh")
        )
        self.assertEqual(self.prune().returncode, 2)
        (self.conf / "backup.conf").write_text(
            "\n".join(line for line in config.splitlines() if "PRUNE_" not in line) + "\n"
        )
        self.assertNotEqual(self.prune().returncode, 0)
        self.assertFalse(any(" lsf " in line for line in self.lines("rclone-calls")))
        self.assertEqual(len(self.keys("binlog")), 1)

    def test_a_dropped_agencys_logs_are_gone_well_inside_30_days(self):
        """TEN-14: logs holding a dropped agency's data, under the hourly timer's worst case."""
        shipped = NOW - 3 * DAY  # the last log with the agency's data
        self.put("binlog/" + log_name(10, shipped))
        self.put("binlog/" + log_name(11, shipped + 2 * HOUR))
        before = self.prune(now=shipped + PRUNE_AGE - 1)
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertEqual(len(self.keys("binlog")), 2)  # not yet due: still needed for 28 days
        # The first run after the threshold starts at most 61 minutes later and must finish in
        # 20; a run that times out is followed by another 61 + 20 minutes.
        latest_run = shipped + PRUNE_AGE + 61 * 60
        self.assertLess(latest_run + 20 * 60, shipped + 29 * DAY + 13 * HOUR + 22 * 60)
        self.assertLess(latest_run + (20 + 61 + 20) * 60, shipped + ALERT_AGE)
        self.assertLess(shipped + ALERT_AGE, shipped + TEN_14)
        run = self.prune(now=latest_run)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.keys("binlog")), 1)  # the later log is 2 hours younger
        self.assertEqual(self.prune(now=shipped + 2 * HOUR + PRUNE_AGE).returncode, 0)
        self.assertEqual(self.keys("binlog"), [])


class HealthyStore(StoreCase):
    """A store as an hour-by-hour history leaves it: daily fulls, monthly copies and logs."""

    DAYS = 45

    def build(self, now=NOW, full_ages=None, log_every=HOUR):
        """Daily fulls at 02:40 for 31 days, monthly copies back to DAYS, logs hourly (every
        5 minutes in the last hour, as the shipping timer leaves them)."""
        today = (now // DAY) * DAY + 2 * HOUR + 40 * 60
        if today > now:
            today -= DAY
        if full_ages is None:
            full_stamps = [today - n * DAY for n in range(self.DAYS)]
        else:
            full_stamps = [now - age for age in full_ages]
        months = {}
        logs = list(enumerate(ship_times(now - PRUNE_AGE + 60, now, log_every), 1000))
        for number, seconds in logs:
            self.put("binlog/" + log_name(number, seconds))
        for seconds in sorted(full_stamps):
            month = datetime.fromtimestamp(seconds, UTC).strftime("%Y%m")
            months.setdefault(month, seconds)
            if now - seconds < 31 * DAY:
                self.put_daily(seconds, start_log(logs, seconds))
        for seconds in months.values():
            self.put("monthly/" + full_name(seconds))
        return full_stamps

    def by_ship_stamp(self):
        return sorted(self.keys("binlog"), key=lambda key: key.split("--")[1])

    def check(self, mode="store", now=NOW, **extra):
        config = self.conf / ("retention-check.conf" if mode == "store" else "backup.conf")
        env = {**self.env, "CYA_BACKUP_NOW": str(now), **extra}
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRIPTS / "cya-backup-retention-check"),
                mode,
                "--config",
                str(config),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def assert_fails(self, result, message):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stdout)


class StoreCheckTests(HealthyStore):
    def test_a_healthy_store_passes_and_nothing_is_changed(self):
        self.build()
        before = self.keys()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("store: ok failures=0", result.stdout)
        self.assertEqual(self.keys(), before)
        calls = self.lines("rclone-calls")
        self.assertFalse(any(" delete " in f" {line} " or "copyto" in line for line in calls))
        self.assertTrue(any("--s3-versions" in line for line in calls))  # the restore key's remote

    def test_a_log_at_29_days_15_hours_fails(self):
        self.build()
        self.put("binlog/" + log_name(999, NOW - ALERT_AGE + 1))
        self.assertEqual(self.check().returncode, 0)
        self.put("binlog/" + log_name(998, NOW - ALERT_AGE))
        self.assert_fails(self.check(), "1 binlog/ objects are past 29 d 15 h")

    def test_a_hidden_version_under_binlog_fails(self):
        self.build()
        (self.dir / "hidden-versions").write_text(
            log_name(5, NOW - DAY).replace(".gz.gpg", "-v2026-12-01-000000-000.gz.gpg") + "\n"
        )
        self.assert_fails(self.check(), "1 hidden or older versions under binlog/")

    def test_a_log_shipped_between_the_listings_is_not_a_hidden_version(self):
        self.build()
        (self.dir / "arriving").mkdir()
        (self.dir / "arriving" / log_name(999, NOW)).write_text("synthetic\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("hidden=0", result.stdout)

    def test_a_log_pruned_during_the_run_is_not_a_hidden_version(self):
        self.build()
        name = sorted(self.keys("binlog"))[-1].rpartition("/")[2]
        (self.dir / "pruned-after-versions").write_text(name + "\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("hidden=0", result.stdout)

    def test_a_gap_in_the_log_chain_fails(self):
        self.build()
        victim = next(k for k in self.keys("binlog") if ".001100--" in k)
        (self.remote / "binlog" / victim).unlink()
        self.assert_fails(self.check(), "has 1 gaps")

    def test_a_chain_that_no_longer_reaches_back_to_its_full_fails(self):
        full_stamps = self.build()
        full = max(s for s in full_stamps if s <= NOW - 28 * DAY)
        for key in self.keys("binlog"):
            if key.split("--")[1][:24] <= stamp(full):  # its start log too, as if pruned early
                (self.remote / "binlog" / key).unlink()
        self.assert_fails(self.check(), "which is not in the store")

    def test_a_full_without_its_start_marker_fails(self):
        full_stamps = self.build()
        later = sorted(s for s in full_stamps if s > NOW - 28 * DAY)[3]  # any full in the window
        (self.remote / "daily" / self.marker_of(later)).unlink()
        self.assert_fails(self.check(), "has no start marker")

    def test_a_new_fulls_start_log_may_take_15_minutes_to_arrive(self):
        # The start log ships at the next shipping run after the full; an hourly check may
        # come between.
        self.build()
        newest = max(int(k.split(".")[1].split("--")[0]) for k in self.keys("binlog"))
        self.put_daily(NOW - 15 * 60 + 1, newest + 1)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assert_fails(
            self.check(now=NOW + 1), f"starts from mariadb-bin.{newest + 1:06d}, which is not"
        )

    def test_a_first_fulls_missing_start_log_fails(self):
        # Codex finding on #390: with only "consecutive from the oldest log", losing the first
        # full's own start log (and the next ones) passed.
        first = NOW - 2 * DAY - HOUR
        logs = list(enumerate(ship_times(first + 600, NOW), 100))
        self.put_daily(first, 100)
        self.put("monthly/" + full_name(first))
        for number, seconds in logs[3:]:  # 000100 to 000102 are gone
            self.put("binlog/" + log_name(number, seconds))
        self.assert_fails(self.check(), "starts from mariadb-bin.000100, which is not in the store")

    def test_a_young_store_passes_from_its_first_full(self):
        now = NOW
        first = now - 2 * DAY - HOUR
        logs = list(enumerate(ship_times(first + 600, now), 100))
        for seconds in (first, first + DAY, first + 2 * DAY):
            self.put_daily(seconds, start_log(logs, seconds))
        self.put("monthly/" + full_name(first))
        for number, seconds in logs:
            self.put("binlog/" + log_name(number, seconds))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_missing_tail_of_shipped_logs_fails(self):
        # Codex draft finding 2 on #390: the chain must reach the present, not stop early.
        self.build()
        # The bound is DEP-6's 15-minute RPO (Codex note on #390).
        newest = self.by_ship_stamp()
        for key in newest[-2:]:  # the newest left was shipped exactly 15 minutes ago
            (self.remote / "binlog" / key).unlink()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        (self.remote / "binlog" / newest[-3]).unlink()  # 20 minutes
        self.assert_fails(
            self.check(), "was shipped 20 minutes ago, more than 15; shipping has stopped"
        )

    def test_a_lost_newest_log_shows_as_a_gap_when_the_next_ships(self):
        self.build()
        lost = self.by_ship_stamp()[-1]
        (self.remote / "binlog" / lost).unlink()
        number = int(lost.split("--")[0].rsplit(".", 1)[1])
        self.put("binlog/" + log_name(number + 1, NOW - 60))
        self.assert_fails(self.check(), "has 1 gaps")

    def test_a_retried_upload_whose_success_was_lost_is_not_a_broken_chain(self):
        # Codex note on #390: the upload stored the object but its response was lost, so the
        # log was not recorded as shipped and the next run stored it again under a new name.
        real_now = int(time.time())
        self.put_daily(real_now - HOUR, 4)
        self.put("monthly/" + full_name(real_now - HOUR))
        self.binlog("mariadb-bin.000004")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000004\n")
        lost = self.run_script("cya-backup-binlog", RCLONE_FAIL=1, RCLONE_FAIL_AFTER_WRITE=1)
        self.assertNotEqual(lost.returncode, 0)
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)
        self.binlog("mariadb-bin.000005")
        (self.dir / "current").write_text("mariadb-bin.000006\n")
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)
        logs = self.keys("binlog")
        self.assertEqual([".000004--" in key for key in logs].count(True), 2)
        self.assertEqual(len(logs), 3)
        result = self.check(now=real_now)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("duplicates=1", result.stdout)
        # A real gap next to a duplicate still fails.
        (self.remote / "binlog" / next(k for k in logs if ".000005--" in k)).unlink()
        self.binlog("mariadb-bin.000006")
        (self.dir / "current").write_text("mariadb-bin.000007\n")
        self.assertEqual(self.run_script("cya-backup-binlog").returncode, 0)
        self.assert_fails(self.check(now=real_now), "has 1 gaps")

    def test_a_reused_source_id_is_not_taken_for_retried_uploads(self):
        # Fresh-eyes finding: a new binary-log history under the old source ID reuses numbers.
        self.build()
        for number in (1000, 1001, 1002):
            self.put("binlog/" + log_name(number, NOW - 600 + number - 1000))
        self.assert_fails(self.check(), "numbers were reused")

    def test_a_reused_source_id_past_the_old_highest_number_fails(self):
        # Codex findings on #390: once a new history under the same source ID has passed the old
        # highest number, the newest copy of every number rises again; and the new history's
        # 000100 ships after the old first full began, so matching the marker (000100) by ship
        # time alone accepts it. Fails closed: a number may repeat only as a retry, next to its
        # first copy in ship order.
        first = NOW - 2 * DAY - HOUR
        reset = NOW - 14 * HOUR
        old = list(enumerate(ship_times(first + 600, reset, HOUR), 100))
        new = list(enumerate(range(reset + 300, NOW, 300), 1))
        self.assertGreater(new[-1][0], old[-1][0])  # past the old maximum
        self.assertGreater(dict(new)[100], first)  # the new 000100 ships after the old full
        logs = old + new
        for number, seconds in logs:
            self.put("binlog/" + log_name(number, seconds))
        for seconds in (first, first + DAY, first + 2 * DAY):
            self.put_daily(seconds, start_log(logs, seconds))
        self.put("monthly/" + full_name(first))
        self.assert_fails(self.check(), "numbers were reused")

    def test_logs_of_a_source_with_no_full_fail_closed(self):
        # Codex note on #390: a source whose identity can't be established fails.
        self.build()
        other = "f" * 32
        for number in (1, 2):
            self.put("binlog/" + log_name(number, NOW - 600 + number, source=other))
        self.assert_fails(self.check(), "2 binlog/ objects of source ffffffff have no full backup")

    def test_a_start_log_shipped_before_its_full_began_is_another_log(self):
        full_stamps = self.build()
        full = sorted(s for s in full_stamps if s > NOW - 28 * DAY)[3]
        marker = self.remote / "daily" / self.marker_of(full)
        earlier = sorted(
            k for k in self.keys("binlog") if k.split("--")[1][:24] < stamp(full - 7 * HOUR)
        )[-1]
        number = int(earlier.split("--")[0].rsplit(".", 1)[1])
        # The marker names a log that is in the store, but one shipped before the full began.
        renamed = marker.name.split(".start-")[0] + f".start-mariadb-bin.{number:06d}"
        marker.rename(marker.with_name(renamed))
        self.assert_fails(self.check(), "were all shipped before the full began")

    def test_shipping_that_stopped_fails(self):
        self.build(now=NOW - 2 * HOUR)  # nothing shipped for two hours
        self.assert_fails(self.check(), "was shipped 125 minutes ago")

    def test_more_than_30_hours_between_daily_fulls_fails(self):
        self.build(full_ages=[2 * HOUR + n * DAY for n in range(45) if n != 10])
        self.assert_fails(self.check(), "48.0 h between a daily full and the next")

    def test_30_hours_since_the_newest_full_fails(self):
        self.build(full_ages=[30 * HOUR + 1 + n * DAY for n in range(45)])
        self.assert_fails(self.check(), "between a daily full and now")

    def test_exactly_30_hours_between_fulls_passes(self):
        ages = [2 * HOUR + n * DAY for n in range(45)]
        ages[5] -= 6 * HOUR  # 30 h after the one before, 18 h before the next
        self.build(full_ages=ages)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_too_many_logs_in_24_hours_fails(self):
        self.build(log_every=DAY)  # a sparse but consecutive history...
        ceiling = 2 * (289 + capacity.MAX_SUPPORTED_AGENCIES) + capacity.MAX_BINLOG_GIB_PER_DAY
        first = 5000
        for n in range(ceiling + 1):
            self.put("binlog/" + log_name(first + n, NOW - DAY + 60 + n * 60))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertRegex(
            result.stdout, rf"\d+ logs shipped in 24 hours, above the rehearsed {ceiling}"
        )

    def test_a_missing_monthly_fails(self):
        self.build()
        november = next(k for k in self.keys("monthly") if "-202611" in k)
        (self.remote / "monthly" / november).unlink()
        self.assert_fails(self.check(), "cya_synthetic: no monthly full for 2026-11")

    def test_fewer_than_30_dailies_once_31_days_old_fails(self):
        self.build()
        for key in self.fulls("daily")[:3]:  # the three oldest, so no gap opens
            (self.remote / "daily" / key).unlink()
        self.assert_fails(self.check(), "daily fulls in 31 days, fewer than 30")

    def test_unknown_objects_are_listed_and_left(self):
        self.build()
        unknown = [
            self.put("notes.txt"),
            self.put("binlog/binlog-mariadb-bin.000001.gz.gpg"),
            self.put("archive/" + full_name(NOW - DAY)),
            self.put("binlog/" + odd_log_name("20260231T000000000000000", UUID_OK)),
            self.put("binlog/" + odd_log_name("20261130T000000000000000", "-" * 36)),
            self.put(f"daily/full-cya_synthetic-{SOURCE_ID}-{stamp(NOW - DAY)}Z-{UUID_OK}.start-x"),
            self.put(
                f"daily/full-cya_synthetic-{SOURCE_ID}-{stamp(NOW - DAY)}Z-{UUID_OK.upper()}"
                ".sql.gz.gpg"
            ),
        ]
        # Backup objects of a database no complete cycle expects are counted, not unknown.
        others = [
            self.put("daily/" + full_name(NOW - DAY, database="cya_other")),
            self.put(
                f"daily/full-cya_other-{SOURCE_ID}-{stamp(NOW - DAY)}Z-{UUID_OK}"
                ".start-mariadb-bin.000001"
            ),
        ]
        result = self.check()
        for key in unknown:
            self.assertIn(f"FAIL unknown object {key} (left in place)", result.stdout)
            self.assertTrue((self.remote / key).exists())
        for key in others:
            self.assertNotIn(f"unknown object {key}", result.stdout)
            self.assertTrue((self.remote / key).exists())
        self.assertIn("other_database_objects=2", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_a_stamp_in_the_future_fails(self):
        self.build()
        self.put("binlog/" + log_name(99999, NOW + DAY))
        self.assert_fails(self.check(), "is stamped in the future")

    def test_a_configuration_error_is_not_a_pass(self):
        self.build()
        (self.conf / "retention-check.conf").write_text("STORE=backup:synthetic/agency\n")
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn("RCLONE_CONFIG is not set", result.stderr)
        usage = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "cya-backup-retention-check"), "both"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(usage.returncode, 2)


class TwentyEightDayBoundaryTests(HealthyStore):
    """DEP-8: any instant in the last 28 days restores while the nightly fulls succeed."""

    def history(self, start_age):
        """A full whose dump started start_age ago and took 6 h, then nightly fulls to now."""
        start = NOW - start_age
        stamp_e = start + 6 * HOUR  # the dump took the whole 6 hours
        logs = []
        # Logs shipped before the backup started (it flushes at its start: 000100 begins there).
        for number, seconds in ((97, start - 7 * HOUR), (98, start - 4 * HOUR), (99, start - 300)):
            logs.append((number, seconds))
        # Shipping goes on while the dump runs: 000100, the full's own log, ships 5 minutes in.
        seconds, number = start + 300, 100
        while seconds < NOW:
            logs.append((number, seconds))
            if seconds < stamp_e + HOUR or NOW - seconds <= HOUR:
                step = 300  # during the dump, just after it, and in the last hour: every 5 minutes
            else:
                step = min(6 * HOUR, NOW - HOUR - seconds)
            number, seconds = number + 1, seconds + step
        for number, seconds in logs:
            self.put("binlog/" + log_name(number, seconds), f"log mariadb-bin.{number:06d}")
        later = [NOW - 28 * DAY + 60 + n * DAY for n in range(28)]
        stamps = [stamp_e, *later]
        content = position("mariadb-bin.000100") + "CREATE TABLE boundary_full (id int);\n"
        self.put_daily(stamp_e, 100, content)
        self.put("monthly/" + full_name(stamp_e), content)
        for seconds in later:
            self.put_daily(seconds, start_log(logs, seconds), position("mariadb-bin.000999"))
        month = datetime.fromtimestamp(NOW, UTC).strftime("%Y%m")
        first_this_month = min(
            s for s in stamps if f"{datetime.fromtimestamp(s, UTC):%Y%m}" == month
        )
        self.put("monthly/" + full_name(first_this_month))
        return stamp_e

    def test_a_target_exactly_28_days_old_restores_after_the_latest_prune(self):
        self.history(29 * DAY + 6 * HOUR)  # 24 h + the 6 h timeout before the target
        target = NOW - 28 * DAY
        pruned = self.run_script(
            "cya-binlog-prune", CYA_BACKUP_NOW=NOW + HOUR, RCLONE_REMOTE_TYPE="b2"
        )
        self.assertEqual(pruned.returncode, 0, pruned.stderr)
        (deleted,) = self.lines("deleted")  # 000098, 29 d 10 h old, is still kept
        self.assertTrue(deleted.startswith(f"binlog-{SOURCE_ID}-mariadb-bin.000097--"))
        checked = self.check()
        self.assertEqual(checked.returncode, 0, checked.stdout)
        result = self.run_script(
            "cya-restore",
            "backup:synthetic/agency",
            str(self.dir / "gnupg"),
            "cya_synthetic",
            "cya_restored",
            utc(target),
            str(self.conf / "rclone.conf"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        loaded = sorted(p for p in self.dir.iterdir() if p.name.startswith("loaded.cya_restored"))
        self.assertIn("boundary_full", loaded[0].read_text())
        replay = [Path(p).name for p in self.args("binlog-args") if not p.startswith("--")]
        self.assertEqual(replay[0], "mariadb-bin.000100")  # from the full's own log, unbroken
        self.assertIn(f"--stop-datetime={utc(target)}", self.args("binlog-args"))

    def test_the_recorded_start_log_proves_the_chain(self):
        # The full's marker names 000100, the log it started; earlier logs are not needed, and
        # 000100 itself is, though it shipped while the full ran.
        self.history(29 * DAY + 6 * HOUR)
        for key in self.keys("binlog"):
            if re.search(r"\.0000(97|98|99)--", key):
                (self.remote / "binlog" / key).unlink()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        (self.remote / "binlog" / next(k for k in self.keys("binlog") if ".000100--" in k)).unlink()
        self.assert_fails(self.check(), "starts from mariadb-bin.000100, which is not in the store")

    def test_a_full_started_past_the_bound_is_reported(self):
        self.history(29 * DAY + 13 * HOUR)
        self.assert_fails(self.check(), "h between a daily full and the next")


class HostCheckTests(HealthyStore):
    STUB = r"""#!/bin/bash
query=""
while [ $# -gt 0 ]; do case "$1" in -e) query=$2; shift ;; esac; shift; done
case "$query" in
  "SELECT @@binlog_format"*) printf '%s\t%s\t%s\t%s\n' "${HOST_FORMAT:-ROW}" \
    "${HOST_EXPIRE:-2548800}" "${HOST_SIZE:-1073741824}" "$STUB_DIR/binlogs/mariadb-bin" ;;
  "SELECT COUNT(*) FROM \`cya_synthetic\`.\`routing_agency\` WHERE state <> 'CLOSED'")
    echo "${HOST_AGENCIES:-1}" ;;
  "SHOW BINARY LOGS") for f in $(ls "$STUB_DIR/binlogs" | sort); do printf '%s\t9\n' "$f"; done ;;
  *) echo "unexpected query" >&2; exit 1 ;;
esac
"""

    def setUp(self):
        super().setUp()
        (self.dir / "bin" / "mariadb").write_text(self.STUB)
        self.chain_state.mkdir(parents=True, exist_ok=True)
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000001\n")
        self.shipped = self.chain_state / "shipped"
        self.shipped.write_text("")
        for number in range(1, 25):
            self.host_log(number, NOW - (25 - number) * HOUR)

    def host_log(self, number, mtime, size=None, shipped=True):
        """A host log; cya-backup-binlog's record of it as uploaded, unless shipped=False."""
        path = self.dir / "binlogs" / f"mariadb-bin.{number:06d}"
        path.write_text("binary log")
        if size is not None:
            os.truncate(path, size)
        os.utime(path, (mtime, mtime))
        if shipped:
            with self.shipped.open("a") as record:
                record.write(f"{SOURCE_ID}:{path.name}\n")

    def test_a_healthy_host_passes(self):
        result = self.check("host")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The oldest of the 24 was written exactly 24 hours ago, so it is outside the window.
        self.assertIn("host: ok failures=0 agencies=1 host_logs=24 written_24h=23", result.stdout)

    def test_server_settings_must_match_the_template(self):
        cases = {
            "binlog_format is MIXED, not ROW": {"HOST_FORMAT": "MIXED"},
            "binlog_expire_logs_seconds is 0, not 2548800": {"HOST_EXPIRE": "0"},
            "max_binlog_size is 2147483648, above 1 GiB": {"HOST_SIZE": "2147483648"},
        }
        for message, extra in cases.items():
            with self.subTest(message):
                self.assert_fails(self.check("host", **extra), message)

    def test_more_agencies_than_the_cap_fails(self):
        cap = capacity.MAX_SUPPORTED_AGENCIES
        self.assertEqual(self.check("host", HOST_AGENCIES=str(cap)).returncode, 0)
        self.assert_fails(
            self.check("host", HOST_AGENCIES=str(cap + 1)),
            f"{cap + 1} agencies are not CLOSED, above the supported {cap}",
        )

    def test_a_host_log_at_29_days_15_hours_fails(self):
        self.host_log(0, NOW - ALERT_AGE + 1)
        self.assertEqual(self.check("host").returncode, 0)
        self.host_log(0, NOW - ALERT_AGE)
        self.assert_fails(self.check("host"), "1 host binary logs were last written 29 d 15 h")

    def test_the_current_log_is_never_counted_as_old(self):
        for path in (self.dir / "binlogs").iterdir():
            path.unlink()
        self.host_log(1, NOW - 40 * DAY)  # the only log is the one being written
        self.assertEqual(self.check("host").returncode, 0)

    def test_the_daily_log_count_follows_the_agency_count(self):
        limit = 2 * (289 + 0) + capacity.MAX_BINLOG_GIB_PER_DAY
        for number in range(100, 100 + limit - 23):  # with the 23 recent ones: exactly the limit
            self.host_log(number, NOW - HOUR)
        self.assertEqual(self.check("host", HOST_AGENCIES="0").returncode, 0)
        self.host_log(99, NOW - HOUR)
        self.assert_fails(self.check("host", HOST_AGENCIES="0"), f"above {limit}")
        self.assertEqual(self.check("host", HOST_AGENCIES="1").returncode, 0)

    def test_newest_closed_logs_missing_from_the_shipped_record_fail(self):
        # Codex draft finding 2 on #390: the host compares its closed logs with what was shipped.
        lines = self.shipped.read_text().splitlines()
        self.shipped.write_text("".join(f"{line}\n" for line in lines[:-3]))  # 22, 23, 24
        self.assert_fails(self.check("host"), "2 closed binary logs are not recorded as shipped")

    def test_a_log_closed_less_than_10_minutes_ago_may_still_be_shipping(self):
        # 10 minutes after closing, plus the 5 minutes of writes it holds: DEP-6's 15-minute RPO.
        self.host_log(25, NOW - 10 * 60, shipped=False)
        self.host_log(26, NOW - 60)  # the one being written
        self.assertEqual(self.check("host").returncode, 0)
        self.host_log(25, NOW - 10 * 60 - 1, shipped=False)
        self.assert_fails(self.check("host"), "1 closed binary logs are not recorded as shipped")

    def test_logs_before_binlog_from_are_not_expected(self):
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000024\n")
        self.shipped.write_text("")
        self.assertEqual(self.check("host").returncode, 0)

    def test_no_binlog_from_fails(self):
        (self.chain_state / "binlog-from").unlink()
        self.assert_fails(self.check("host"), "no binlog-from in the shipping state")

    def test_more_than_the_daily_volume_fails(self):
        gib = 1024**3
        self.host_log(30, NOW - HOUR, size=capacity.MAX_BINLOG_GIB_PER_DAY * gib + 1)
        self.assert_fails(self.check("host"), "GiB of binary logs in 24 hours, above 50")


AGENCIES = ["cyaa" + letter * 32 for letter in "abc"]
DROPPED = "cyaa" + "d" * 32  # a CLOSED agency whose database was dropped (#336)


class CycleTests(StoreCase):
    """cya-backup-full-all: the routing database and each agency database, one cycle (#370)."""

    def test_an_agency_whose_drop_begins_during_the_cycle_is_not_backed_up(self):
        """Codex on #463: the cycle reads the routing table once, hours before it reaches an
        agency; cya-backup-full re-reads the drop-begun records under the agency's barrier."""
        (self.dir / "dropping").write_text(f"{AGENCIES[1]}\n")
        result = self.cycle()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", AGENCIES[0], AGENCIES[2]])
        self.assertFalse([key for key in self.keys("daily") if f"full-{AGENCIES[1]}-" in key])
        self.assertIn("succeeded=3 failed=0", self.summary(result))
        self.assertIn("dropping=1", self.summary(result))
        self.assertIn(f"{AGENCIES[1]}'s offboarding drop has begun; not backed up", result.stdout)
        self.assertEqual(
            self.lines("drop-queries")[0],
            "SELECT database_name FROM `cya_synthetic`.`routing_agency_drop`",
        )

    def test_an_agency_backup_holds_its_barrier_until_its_last_upload(self):
        """The drop's backup_barrier (run_offboarding) cannot be taken while the full uploads."""
        agency = AGENCIES[0]
        process = subprocess.Popen(
            ["bash", str(SCRIPTS / "cya-backup-full"), agency],
            env={**self.env, "RCLONE_UPLOAD_BLOCK_MATCH": ".sql.gz.gpg"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        for _ in range(300):
            if (self.dir / "upload-blocked").exists():
                break
            time.sleep(0.1)
        self.assertTrue((self.dir / "upload-blocked").exists())
        barrier = self.state / "agency" / f"{agency}.lock"
        self.assertEqual(oct((self.state / "agency").stat().st_mode & 0o777), oct(0o700))
        descriptor = os.open(barrier, os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (self.dir / "upload-release").touch()
        _out, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, err)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free once the run ends

    def test_an_agency_backup_stops_if_the_drop_records_cannot_be_read(self):
        result = self.run_script("cya-backup-full", AGENCIES[0], DROP_LIST_FAIL="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not read whether", result.stderr)
        self.assertFalse((self.dir / "dump-args").exists())
        self.assertEqual(self.lines("flushes"), [])

    def setUp(self):
        super().setUp()
        (self.dir / "routing").write_text(
            "".join(f"{name}\tACTIVE\n" for name in AGENCIES) + f"{DROPPED}\tCLOSED\n"
        )
        (self.dir / "schemata").write_text(
            "".join(f"{name}\n" for name in ["information_schema", "cya_synthetic", *AGENCIES])
        )
        self.env["FLUSH_ADVANCES"] = "1"  # routing gets mariadb-bin.000006, agency c 000009

    def cycle(self, **extra):
        return self.run_script("cya-backup-full-all", **extra)

    def summary(self, result):
        (line,) = [row for row in result.stdout.splitlines() if " databases=" in row]
        return line

    def cycle_keys(self):
        return [key for key in self.keys("daily") if key.startswith("cycle-")]

    def test_every_database_is_backed_up_in_order_and_the_start_moves_once(self):
        result = self.cycle()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", *AGENCIES])
        for name in ["cya_synthetic", *AGENCIES]:
            with self.subTest(name):
                self.assertEqual(len([k for k in self.fulls("daily") if f"full-{name}-" in k]), 1)
        # The earliest fresh log of the cycle: the routing database's, not agency c's.
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000006\n")
        self.assertIn(
            "databases=4 succeeded=4 failed=0 skipped=0 closed_without_database=1 "
            "open_without_database=0 earliest=mariadb-bin.000006",
            self.summary(result),
        )
        self.assertEqual(
            self.lines("routing-queries"),
            [
                "SELECT database_name, state, EXISTS (SELECT 1 FROM "
                "`cya_synthetic`.`routing_agency_drop` d JOIN "
                "`cya_synthetic`.`routing_agency_offboarding` o ON o.id = d.offboarding_id "
                "WHERE o.agency_id = a.id) FROM `cya_synthetic`.`routing_agency` a "
                "ORDER BY database_name"
            ],
        )
        self.assertFalse(list(self.state.glob("cycle.*")))  # the cycle's records are removed

    def test_the_cycle_records_its_databases_before_any_dump(self):
        self.assertEqual(self.cycle().returncode, 0)
        keys = self.cycle_keys()
        (prefix,) = {key.rpartition(".")[0] for key in keys}
        self.assertRegex(prefix, rf"^cycle-{SOURCE_ID}-\d{{8}}T\d{{15}}Z-[0-9a-f-]{{36}}$")
        self.assertEqual(
            sorted(key.rpartition(".")[2] for key in keys),
            sorted(["complete-4", "db-cya_synthetic", *(f"db-{name}" for name in AGENCIES)]),
        )
        calls = [line for line in self.lines("rclone-calls") if "copyto" in line]
        first_full = next(i for i, line in enumerate(calls) if ".sql.gz.gpg" in line)
        complete = next(i for i, line in enumerate(calls) if ".complete-" in line)
        self.assertLess(complete, first_full)
        self.assertTrue(all(".db-" in line for line in calls[:complete]))

    def test_a_failed_database_does_not_stop_the_others(self):
        result = self.cycle(DUMP_FAIL_MATCH=AGENCIES[1])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", *AGENCIES])
        self.assertIn(f"the full backup of {AGENCIES[1]} failed", result.stderr)
        uploaded = {k.split("-")[1] for k in self.fulls("daily")}
        self.assertEqual(uploaded, {"cya_synthetic", AGENCIES[0], AGENCIES[2]})
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000006\n")
        self.assertIn("databases=4 succeeded=3 failed=1", self.summary(result))
        self.assertIn("complete-4", " ".join(self.cycle_keys()))  # still expected

    def test_the_routing_databases_failure_still_moves_the_start_to_the_earliest_success(self):
        result = self.cycle(DUMP_FAIL_MATCH="cya_synthetic")
        self.assertEqual(result.returncode, 1)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000007\n")

    def test_when_every_database_fails_the_start_does_not_move(self):
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        result = self.cycle(DUMP_FAIL="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")
        self.assertIn("the shipping start is unchanged", result.stderr)
        self.assertIn("succeeded=0 failed=4", self.summary(result))

    def test_logs_not_yet_shipped_keep_the_start(self):
        """The shipper runs between the databases' dumps: --advance never passes a log it has
        not recorded, and never moves the start backwards."""
        for number in range(3, 10):
            self.binlog(f"mariadb-bin.{number:06d}")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        (self.chain_state / "shipped").write_text(
            f"{SOURCE_ID}:mariadb-bin.000003\n{SOURCE_ID}:mariadb-bin.000005\n"
        )
        result = self.cycle()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000004\n")
        self.assertIn("mariadb-bin.000004 is not shipped yet", result.stderr)
        later = self.run_script("cya-backup-full", "--advance", "mariadb-bin.000003")
        self.assertEqual(later.returncode, 0, later.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000004\n")

    def test_an_open_agency_without_its_database_fails_closed(self):
        """Codex on #401: only a CLOSED agency's database may be gone (#336). Any other's
        absence fails the run and leaves the last complete inventory in force."""
        missing = "cyaa" + "f" * 32
        with (self.dir / "routing").open("a") as routing:
            routing.write(f"{missing}\tSUSPENDED\n")
        result = self.cycle()
        self.assertEqual(result.returncode, 1)
        self.assertIn("an agency that is not CLOSED has no database", result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", *AGENCIES])
        self.assertNotIn(".complete-", " ".join(self.cycle_keys()))
        self.assertIn("closed_without_database=1 open_without_database=1", self.summary(result))

    def test_an_agency_whose_drop_has_begun_is_never_backed_up(self):
        """TEN-14 (issue #335): once the drop has begun the database is not backed up, whether
        it still exists or is gone, and its absence is not a fault."""
        dropping, gone = "cyaa" + "e" * 32, "cyaa" + "f" * 32
        with (self.dir / "routing").open("a") as routing:
            routing.write(f"{dropping}\tOFFBOARDING\t1\n{gone}\tOFFBOARDING\t1\n")
        with (self.dir / "schemata").open("a") as schemata:
            schemata.write(f"{dropping}\n")
        result = self.cycle()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", *AGENCIES])
        self.assertNotIn(dropping, " ".join(self.cycle_keys()))
        self.assertIn(".complete-4", " ".join(self.cycle_keys()))
        self.assertIn("open_without_database=0", self.summary(result))
        self.assertIn("dropping=2", self.summary(result))

    def test_advance_only_to_a_log_the_server_has(self):
        """Codex review on #401: a well-formed but absent name leaves the start unchanged."""
        for number in range(3, 7):
            self.binlog(f"mariadb-bin.{number:06d}")
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        (self.chain_state / "shipped").write_text(
            "".join(f"{SOURCE_ID}:mariadb-bin.{n:06d}\n" for n in range(3, 7))
        )
        for absent in ("mariadb-bin.999999", "mariadb-bin.000002", "other-bin.000004"):
            with self.subTest(absent):
                result = self.run_script("cya-backup-full", "--advance", absent)
                self.assertEqual(result.returncode, 1)
                self.assertIn("is not one of the server's binary logs", result.stderr)
                self.assertEqual(
                    (self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n"
                )
        moved = self.run_script("cya-backup-full", "--advance", "mariadb-bin.000005")
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000005\n")

    def test_no_database_starts_past_the_cycle_limit(self):
        # Whole seconds: the inventory may take up to 2 s before the routing database starts
        # (a 1 s limit was flaky on the test host); its 4 s dump puts the rest past the limit.
        result = self.cycle(CYA_BACKUP_CYCLE_LIMIT="3", DUMP_SLEEP="4")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic"])
        for name in AGENCIES:
            self.assertIn(f"{name} not started: the cycle is past its", result.stderr)
        self.assertIn("succeeded=1 failed=0 skipped=3", self.summary(result))
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000006\n")

    def test_the_limit_applies_to_the_routing_database_too(self):
        """Codex on #401: no database starts past the limit, the first included."""
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        result = self.cycle(CYA_BACKUP_CYCLE_LIMIT="0")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines("dumped"), [])
        self.assertIn("cya_synthetic not started: the cycle is past its", result.stderr)
        self.assertIn("succeeded=0 failed=0 skipped=4", self.summary(result))
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")

    def test_a_held_upload_is_stopped_at_the_database_limit(self):
        """Codex follow-up on #401: the per-database bound covers the uploads, not only the dump.
        The held run is stopped, leaves no spool, and the cycle goes on."""
        result = self.cycle(
            RCLONE_UPLOAD_BLOCK_MATCH=f"daily/full-{AGENCIES[1]}-",
            CYA_BACKUP_DB_LIMIT="3",
            CYA_BACKUP_DB_GRACE="2",
        )
        self.assertEqual(result.returncode, 1)
        self.assertTrue((self.dir / "upload-blocked").exists())
        self.assertIn(f"the full backup of {AGENCIES[1]} did not finish within", result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", *AGENCIES])
        uploaded = {key.split("-")[1] for key in self.fulls("daily")}
        self.assertEqual(uploaded, {"cya_synthetic", AGENCIES[0], AGENCIES[2]})
        self.assertIn("succeeded=3 failed=1", self.summary(result))
        self.assertEqual(list(self.state.glob("full.*")), [])
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000006\n")

    def test_no_agencies_backs_up_the_routing_database(self):
        (self.dir / "routing").write_text("")
        result = self.cycle()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic"])
        self.assertIn("complete-1", " ".join(self.cycle_keys()))

    def test_an_unreadable_routing_table_backs_up_the_routing_database_and_fails(self):
        result = self.cycle(ROUTING_FAIL="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic"])
        self.assertIn("the routing table could not be read", result.stderr)
        # A partial inventory is never complete: the check keeps the last complete one.
        self.assertNotIn(".complete-", " ".join(self.cycle_keys()))
        self.assertIn("db-cya_synthetic", " ".join(self.cycle_keys()))

    def test_an_invalid_routing_row_is_refused(self):
        bad = "cyaa" + "A" * 32
        (self.dir / "routing").write_text(f"{AGENCIES[0]}\n{bad}\n`x`; DROP\n")
        with (self.dir / "schemata").open("a") as schemata:
            schemata.write(f"{bad}\n")
        result = self.cycle()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines("dumped"), ["cya_synthetic", AGENCIES[0]])
        self.assertEqual(result.stderr.count("names an invalid database; refused"), 2)
        self.assertNotIn(".complete-", " ".join(self.cycle_keys()))
        self.assertIn("no completion marker", result.stderr)

    def test_a_failed_marker_upload_leaves_no_completion_marker(self):
        result = self.cycle(RCLONE_UPLOAD_FAIL_MATCH=f".db-{AGENCIES[1]}")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(".complete-", " ".join(self.cycle_keys()))
        self.assertIn("no completion marker", result.stderr)
        self.assertEqual(len(self.fulls("daily")), 4)  # the backups themselves still run

    def test_a_failed_completion_marker_fails_the_run(self):
        result = self.cycle(RCLONE_UPLOAD_FAIL_MATCH=".complete-")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len([k for k in self.cycle_keys() if ".db-" in k]), 4)

    def test_cycle_mode_records_the_fresh_log_and_leaves_shipping_alone(self):
        (self.chain_state / "binlog-from").write_text("mariadb-bin.000003\n")
        (self.chain_state / "shipped").write_text(f"{SOURCE_ID}:mariadb-bin.000003\n")
        records = self.dir / "cycle-records"
        records.mkdir()
        result = self.run_script(
            "cya-backup-full", AGENCIES[0], CYA_BACKUP_CYCLE=records, FLUSH_ADVANCES=""
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((records / AGENCIES[0]).read_text(), "mariadb-bin.000005\n")
        self.assertEqual((self.chain_state / "binlog-from").read_text(), "mariadb-bin.000003\n")
        self.assertEqual(
            (self.chain_state / "shipped").read_text(), f"{SOURCE_ID}:mariadb-bin.000003\n"
        )
        failed = self.run_script(
            "cya-backup-full", AGENCIES[1], CYA_BACKUP_CYCLE=records, DUMP_FAIL="1"
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse((records / AGENCIES[1]).exists())

    def test_arguments_and_settings_are_refused_before_anything_runs(self):
        cases = {
            "no database": ("cya-backup-full",),
            "another database": ("cya-backup-full", "cya_other"),
            "an upper-case agency": ("cya-backup-full", "cyaa" + "A" * 32),
            "two databases": ("cya-backup-full", "cya_synthetic", AGENCIES[0]),
            "a bad log": ("cya-backup-full", "--advance", "../binlog-from"),
            "--advance alone": ("cya-backup-full", "--advance"),
            "an argument to the cycle": ("cya-backup-full-all", "cya_synthetic"),
        }
        for label, (script, *args) in cases.items():
            with self.subTest(label):
                result = self.run_script(script, *args)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.lines("dumped"), [])
        self.assertFalse((self.chain_state / "binlog-from").exists())

    def test_a_database_line_left_in_backup_conf_is_refused(self):
        config = self.conf / "backup.conf"
        config.write_text(config.read_text() + "DATABASE=cya_synthetic\n")
        for script, args in (("cya-backup-full", ["cya_synthetic"]), ("cya-backup-full-all", [])):
            with self.subTest(script):
                result = self.run_script(script, *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("must not set DATABASE", result.stderr)
        self.assertEqual(self.lines("dumped"), [])


class CycleCheckTests(HealthyStore):
    """The restore host's check reads the cycle records instead of the routing table."""

    AGENCY = "cyaa" + "e" * 32

    def remove_cycles(self):
        for path in (self.remote / "daily").glob("cycle-*"):
            path.unlink()

    def test_a_healthy_store_counts_its_cycles(self):
        self.build()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("cycles=31 incomplete_cycles=0 other_database_objects=0", result.stdout)

    def test_no_complete_cycle_fails(self):
        self.build()
        self.remove_cycles()
        self.put_cycle(NOW - HOUR, complete=False)
        self.assert_fails(self.check(), "no complete backup cycle in the store")

    def test_the_newest_complete_cycle_must_be_at_most_30_hours_old(self):
        self.build(full_ages=[n * DAY + 30 * HOUR for n in range(31)])
        self.assertEqual(self.check().returncode, 0)
        self.remove_cycles()
        self.put_cycle(NOW - 30 * HOUR - 1)
        self.assert_fails(self.check(), "the newest complete backup cycle started 30.0 h ago")

    def test_a_cycle_whose_count_does_not_match_is_not_trusted(self):
        self.build()
        self.put_cycle(NOW - HOUR, ["cya_synthetic", self.AGENCY], count=3)
        self.put_cycle(NOW - HOUR, ["cya_synthetic", self.AGENCY], complete=False)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("databases=1 ", result.stdout)
        self.assertIn("incomplete_cycles=2", result.stdout)

    def test_a_database_the_newest_cycle_expects_needs_its_fulls(self):
        self.build()
        self.put_cycle(NOW - HOUR, ["cya_synthetic", self.AGENCY])
        result = self.check()
        self.assert_fails(result, f"{self.AGENCY}: no daily full backup")
        self.assertIn("databases=2 ", result.stdout)

    def test_a_database_that_keeps_failing_stays_expected(self):
        """Its cycle records still name it, however long its backups fail."""
        self.build()
        self.put("daily/" + full_name(NOW - 10 * DAY, self.AGENCY))
        self.put_cycle(NOW - HOUR, ["cya_synthetic", self.AGENCY])
        self.assert_fails(self.check(), f"{self.AGENCY}: ")

    def test_an_incomplete_inventory_leaves_the_last_complete_one_in_force(self):
        """Codex on #401: a cycle that could not read the routing table records no completion
        marker, so an agency the last complete cycle expected is still checked."""
        self.build()
        self.put("daily/" + full_name(NOW - 2 * DAY, self.AGENCY))  # stale: 46 h old
        self.put_cycle(NOW - 2 * HOUR, ["cya_synthetic", self.AGENCY])
        self.put_cycle(NOW - HOUR, ["cya_synthetic"], complete=False)
        result = self.check()
        self.assert_fails(result, f"{self.AGENCY}: ")
        self.assertIn("databases=2 ", result.stdout)
        self.assertIn("incomplete_cycles=1", result.stdout)

    def test_a_dropped_databases_backups_are_counted_not_failed(self):
        self.build()
        for days in (5, 6):
            self.put("daily/" + full_name(NOW - days * DAY, self.AGENCY))
            self.put_cycle(NOW - days * DAY, ["cya_synthetic", self.AGENCY])
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("other_database_objects=2", result.stdout)

    def test_a_removed_database_is_no_longer_expected(self):
        """Issue #335 (Codex on #463): a cycle recorded before an agency's drop began still names
        it, and #336 deletes its fulls; its removal marker ends the expectation."""
        self.build()
        self.put_cycle(NOW - HOUR, ["cya_synthetic", self.AGENCY])
        self.assert_fails(self.check(), f"{self.AGENCY}: no daily full backup")
        dropped = datetime.fromtimestamp(NOW - 30 * 60, UTC).strftime("%Y%m%dT%H%M%S%fZ")
        self.put(f"removed/{self.AGENCY}--{dropped}", "")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("databases=1 ", result.stdout)
        self.assertIn("removed=1", result.stdout)

    def test_malformed_removal_markers_are_unknown(self):
        self.build()
        for key in (
            f"removed/{self.AGENCY}--20261215T113000Z",  # no microseconds
            "removed/cya_synthetic--20261215T113000000000Z",  # not an agency database
            f"removed/{self.AGENCY}--20261215T113000000000Z.gpg",
        ):
            with self.subTest(key):
                self.put(key, "")
                self.assert_fails(self.check(), f"unknown object {key}")
                (self.remote / key).unlink()

    def test_malformed_cycle_records_are_unknown(self):
        self.build()
        prefix = f"daily/cycle-{SOURCE_ID}-{stamp(NOW - HOUR)}Z-{UUID_OK}"
        for key in (f"{prefix}.db-Cya", f"{prefix}.complete-0", f"{prefix}.complete-x"):
            with self.subTest(key):
                path = self.remote / key
                path.write_bytes(b"")
                self.assert_fails(self.check(), f"unknown object {key}")
                path.unlink()


class ConstantTests(SimpleTestCase):
    def test_the_check_runs_on_rocky_9s_python_3_9(self):
        # The units run /usr/bin/python3, which is 3.9 on Rocky Linux 9: no datetime.UTC (3.11)
        # and no zip(strict=) (3.10). Grammar is checked as 3.9 too.
        source = (SCRIPTS / "cya-backup-retention-check").read_text()
        self.assertTrue(source.startswith("#!/usr/bin/python3 -I\n"))
        tree = ast.parse(source, feature_version=(3, 9))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "datetime":
                self.assertNotIn("UTC", [alias.name for alias in node.names])
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "UTC")
            if isinstance(node, ast.Call):
                self.assertNotIn("strict", [keyword.arg for keyword in node.keywords])

    def test_the_check_carries_the_capacity_modules_limits(self):
        text = (SCRIPTS / "cya-backup-retention-check").read_text()
        for name in ("MAX_SUPPORTED_AGENCIES", "MAX_BINLOG_GIB_PER_DAY"):
            with self.subTest(name):
                (value,) = re.findall(rf"^{name} = (\d+)$", text, re.MULTILINE)
                self.assertEqual(int(value), getattr(capacity, name))
        self.assertEqual(capacity.MAX_SUPPORTED_AGENCIES, 50)
        self.assertEqual(capacity.MAX_BINLOG_GIB_PER_DAY, 50)

    def test_the_host_and_store_thresholds_agree_and_fit_ten_14(self):
        prune = (SCRIPTS / "cya-binlog-prune").read_text()
        (threshold,) = re.findall(r"^THRESHOLD_SECONDS=(\d+)$", prune, re.MULTILINE)
        cnf = (DEPLOY / "rocky9" / "mariadb-cya.cnf").read_text()
        settings = dict(re.findall(r"^(\w+) = (\S+)$", cnf, re.MULTILINE))
        self.assertEqual(int(threshold), PRUNE_AGE)
        self.assertEqual(settings["binlog_expire_logs_seconds"], str(PRUNE_AGE))
        self.assertEqual(settings["max_binlog_size"], str(1024**3))
        self.assertEqual(settings["binlog_format"], "ROW")
        # The script's own values. With nightly fulls 24 h apart, the 28-day guarantee needs
        # logs up to GUARANTEE + 24 h + FULL_LIMIT old: 6 h short of the prune age. At the
        # 30-hour gap the check allows there is no margin (the chain check then fails).
        check = runpy.run_path(str(SCRIPTS / "cya-backup-retention-check"), run_name="check")
        self.assertEqual(check["PRUNE_AGE"], PRUNE_AGE)
        self.assertEqual(check["ALERT_AGE"], ALERT_AGE)
        needed = check["GUARANTEE"] + DAY + check["FULL_LIMIT"]
        self.assertEqual(PRUNE_AGE - needed, 6 * HOUR)
        latest = check["GUARANTEE"] + check["MAX_FULL_GAP"] + check["FULL_LIMIT"]
        self.assertEqual(PRUNE_AGE - latest, 0)
        full = (SCRIPTS / "cya-backup-full").read_text()
        self.assertIn("FULL_LIMIT=${CYA_BACKUP_FULL_LIMIT:-21600}", full)
        self.assertEqual(check["FULL_LIMIT"], 21600)
        self.assertLess(PRUNE_AGE + (61 + 20) * 2 * 60, ALERT_AGE)
        self.assertLess(ALERT_AGE, TEN_14)

    def test_the_units(self):
        def settings(name):
            found = {}
            for line in (SCRIPTS / name).read_text().splitlines():
                if "=" in line and not line.startswith("#"):
                    key, _, value = line.partition("=")
                    found[key] = value
            return found

        prune = settings("cya-binlog-prune.service")
        self.assertEqual(
            (prune["Type"], prune["TimeoutStartSec"], prune["ExecStart"]),
            ("oneshot", "20min", "/usr/local/sbin/cya-binlog-prune"),
        )
        for timer in (
            "cya-binlog-prune.timer",
            "cya-backup-retention-check.timer",
            "cya-backup-retention-check-host.timer",
        ):
            with self.subTest(timer):
                values = settings(timer)
                self.assertEqual(
                    (values["OnCalendar"], values["AccuracySec"], values["Persistent"]),
                    ("hourly", "1min", "true"),
                )
        self.assertTrue(
            settings("cya-backup-retention-check.service")["ExecStart"].endswith(" store")
        )
        self.assertTrue(
            settings("cya-backup-retention-check-host.service")["ExecStart"].endswith(" host")
        )
        # The nightly timer starts the whole cycle; there is no per-database unit to start.
        timer = settings("cya-backup-full.timer")
        self.assertEqual(
            (timer["OnCalendar"], timer["Persistent"], timer["Unit"]),
            ("*-*-* 02:30:00", "true", "cya-backup-full-all.service"),
        )
        cycle = settings("cya-backup-full-all.service")
        self.assertEqual(
            (cycle["Type"], cycle["ExecStart"], cycle["Requires"], cycle["TimeoutStartSec"]),
            ("oneshot", "/usr/local/sbin/cya-backup-full-all", "mariadb.service", "23h30min"),
        )
        # The cycle bound: the last database starts by 17 h and is stopped by 23 h 10 min (6 h,
        # then 10 minutes' grace), inside the unit's backstop and before the next night's start.
        orchestrator = (SCRIPTS / "cya-backup-full-all").read_text()
        for line in (
            "CYCLE_LIMIT=${CYA_BACKUP_CYCLE_LIMIT:-61200}",
            "DB_LIMIT=${CYA_BACKUP_DB_LIMIT:-21600}",
            "DB_GRACE=${CYA_BACKUP_DB_GRACE:-600}",
        ):
            self.assertIn(line, orchestrator)
        self.assertLess(61200 + 21600 + 600, 23 * HOUR + 30 * 60)
        self.assertLess(23 * HOUR + 30 * 60, DAY)
        self.assertFalse((SCRIPTS / "cya-backup-full.service").exists())
        for path in [*SCRIPTS.iterdir(), *(DEPLOY / "monitoring").iterdir()]:
            if path.is_file():
                with self.subTest(path.name):
                    self.assertNotIn("cya-backup-full.service", path.read_text())
