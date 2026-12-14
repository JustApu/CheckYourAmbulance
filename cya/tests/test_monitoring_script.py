"""deploy/monitoring/cya-alerts, offline (SPEC 4.2.0 DEP-13, AC-38; issue #8).

No network: SMTP is a fake class, the probe's fetch is injected, and systemctl and mariadb-admin
are replaced by callables. openssl is the real one, reading a certificate generated here.
"""

import datetime
import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / "deploy" / "monitoring" / "cya-alerts"
SECRET = "synthetic-relay-password-9"  # synthetic


def load_script():
    loader = importlib.machinery.SourceFileLoader("cya_alerts", str(SCRIPT))
    spec = importlib.util.spec_from_loader("cya_alerts", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


alerts = load_script()
GIB = 1024**3
HOUR = 3600


class FakeSMTP:
    instances = []
    refuse_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.calls = [("connect", host, port)]
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append(("starttls",))

    def login(self, user, password):
        if FakeSMTP.refuse_login:
            raise alerts.smtplib.SMTPAuthenticationError(535, b"no")
        self.calls.append(("login", user))

    def send_message(self, message):
        self.calls.append(("send", message["To"], message["Subject"], message.get_content()))
        return {}


class AlertsCase(SimpleTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.relay_file = os.path.join(self.dir.name, "mail-relay.json")
        self.relay = {
            "host": "smtp-relay.example.test",
            "port": 587,
            "tls_mode": "STARTTLS",
            "auth_mode": "PASSWORD",
            "username": "relay-user",
            "password": SECRET,
            "sender": "alerts@example.test",
            "operator_addresses": ["operator@example.test"],
            "deputy_addresses": ["deputy@example.test"],
        }
        with open(self.relay_file, "w") as handle:
            json.dump(self.relay, handle)
        self.config = {
            **alerts.DEFAULTS,
            "relay_file": self.relay_file,
            "state_file": os.path.join(self.dir.name, "state", "state.json"),
        }
        self.sent = []

    def sender(self, relay, subject, body):
        self.sent.append((subject, body))

    def run_with(self, current, at, keep=None):
        return alerts.run(self.config, current, at, sender=self.sender, keep=keep)


class StateMachineTests(AlertsCase):
    def test_start_once_repeat_after_six_hours_then_clear_once(self):
        # AC-38(4): once at start, no sooner than 6 hours again, once on clear.
        current = {"database": "The database is refusing connections"}
        self.assertEqual(self.run_with(current, 1000.0), 0)
        self.run_with(current, 1000.0 + HOUR)
        self.run_with(current, 1000.0 + 6 * HOUR - 1)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("ALERT: The database is refusing connections", self.sent[0][0])
        self.run_with(current, 1000.0 + 6 * HOUR)
        self.assertIn("STILL ACTIVE", self.sent[1][0])
        self.run_with({}, 1000.0 + 7 * HOUR)
        self.run_with({}, 1000.0 + 8 * HOUR)
        self.assertEqual(
            [s[0].split(":")[0] for s in self.sent][-1], "[Check Your Ambulance] CLEARED"
        )
        self.assertEqual(len(self.sent), 3)

    def test_a_failed_send_is_retried_next_run(self):
        def failing(relay, subject, body):
            raise alerts.SendError("CONNECT_FAILED")

        current = {"disk:/": "Low disk space on /: 5.0% free"}
        alerts.run(self.config, current, 1000.0, sender=failing)
        self.assertEqual(alerts.read_state(self.config["state_file"]), {})
        self.run_with(current, 1300.0)
        self.assertEqual(len(self.sent), 1)

    def test_the_state_file_is_mode_0600(self):
        self.run_with({"database": "x"}, 1000.0)
        mode = stat.S_IMODE(os.stat(self.config["state_file"]).st_mode)
        self.assertEqual(mode, 0o600)

    def test_probe_and_server_keys_do_not_clear_each_other(self):
        self.run_with({"database": "db"}, 1000.0, keep=lambda k: k.startswith("unreachable:"))
        url = "unreachable:https://cya.example.test/"
        self.run_with({url: "down"}, 1100.0, keep=lambda k: k != url)
        self.run_with({}, 1200.0, keep=lambda k: k != "unreachable:https://other.example.test/")
        # Only the run that owns no key here cleared nothing it does not own.
        state = alerts.read_state(self.config["state_file"])
        self.assertEqual(set(state), {"database", url})

    def test_an_unreadable_relay_copy_sends_nothing(self):
        os.unlink(self.relay_file)
        self.assertEqual(self.run_with({"database": "db"}, 1000.0), 2)
        self.assertEqual(self.sent, [])

    def test_alert_text_holds_no_secret_or_relay_setting(self):
        # AC-38(5).
        self.run_with({"database": "The database is refusing connections"}, 1000.0)
        subject, body = self.sent[0]
        for value in (SECRET, "relay-user", "smtp-relay.example.test", "operator@example.test"):
            self.assertNotIn(value, subject + body)


class ConditionTests(AlertsCase):
    def test_5xx_responses_in_the_window_are_counted(self):
        at = datetime.datetime(2026, 11, 16, 12, 0, tzinfo=datetime.UTC).timestamp()
        line = '203.0.113.9 - - [16/Nov/2026:11:{m:02d}:00 +0000] "GET /x HTTP/1.1" {s} 12 "-" "ua"'
        lines = [line.format(m=m, s=502) for m in range(55, 60)]
        lines += [line.format(m=40, s=500), line.format(m=58, s=200), "garbage"]
        self.assertEqual(alerts.errors_in_window(lines, at, 600), 5)

    def test_iso_8601_access_log_times_are_counted(self):
        # Found in the issue #8 rehearsal: the Ubuntu host's nginx logs $time_iso8601.
        at = datetime.datetime(2026, 11, 17, 3, 0, tzinfo=datetime.UTC).timestamp()
        line = '198.51.100.7 [2026-11-17T02:{m:02d}:00+00:00] "GET / HTTP/2.0" {s} 0 0.1 "host"'
        lines = [line.format(m=m, s=502) for m in range(52, 58)] + [line.format(m=40, s=502)]
        lines.append('198.51.100.7 [2026-11-17T02:58:00Z] "GET / HTTP/2.0" 503 0 0.1 "host"')
        self.assertEqual(alerts.errors_in_window(lines, at, 600), 7)

    def test_error_condition_reads_only_the_log_tail(self):
        log = os.path.join(self.dir.name, "access.log")
        now = datetime.datetime.now(datetime.UTC)
        stamp = now.strftime("%d/%b/%Y:%H:%M:%S +0000")
        with open(log, "w") as handle:
            handle.write("x" * 5000 + "\n")
            for _ in range(25):
                handle.write(f'198.51.100.7 - - [{stamp}] "GET / HTTP/1.1" 503 0 "-" "ua"\n')
        config = {**self.config, "access_log": log, "access_log_tail_bytes": 4096}
        found = alerts.error_conditions(config, now.timestamp())
        self.assertEqual(list(found), ["5xx"])

    def test_failed_and_stale_jobs(self):
        at = 100_000.0

        def show(unit, names):
            return {
                "cya-obligations.service": {"LoadState": "loaded", "Result": "exit-code"},
                "cya-backup-full-all.service": {
                    "LoadState": "loaded",
                    "Result": "success",
                    "ExecMainExitTimestamp": f"@{int(at - 30 * HOUR)}",
                },
                "cya-backup-binlog.service": {
                    "LoadState": "loaded",
                    "Result": "success",
                    "ExecMainExitTimestamp": f"@{int(at - 60)}",
                },
            }.get(unit, {"LoadState": "not-found"})

        found = alerts.job_conditions(self.config, at, show=show)
        self.assertEqual(
            set(found), {"job:cya-obligations.service", "stale:cya-backup-full-all.service"}
        )

    def test_healthy_running_job_does_not_create_an_alert(self):
        unit = "cya-photo-restore.service"
        config = {**self.config, "jobs": [unit], "stale_after": {}}

        def show(_unit, _names):
            return {"LoadState": "loaded", "Result": "success", "ActiveState": "activating"}

        self.assertEqual(alerts.job_conditions(config, 1000.0, show=show), {})

    def test_failed_job_alert_survives_a_midrun_check_and_clears_after_success(self):
        unit = "cya-photo-restore.service"
        key = f"job:{unit}"
        title = f"The recurring job {unit} failed on its last run"
        config = {**self.config, "jobs": [unit], "stale_after": {}}
        observed = {"LoadState": "loaded", "Result": "exit-code", "ActiveState": "inactive"}

        def show(_unit, _names):
            return observed

        failed = alerts.job_conditions(config, 1000.0, show=show)
        self.assertEqual(failed, {key: title})
        self.assertEqual(
            alerts.run(config, failed, 1000.0, sender=self.sender, prior_state={}), 0
        )
        self.assertEqual(len(self.sent), 1)
        prior_state = alerts.read_state(config["state_file"])

        for active_state in ("activating", "deactivating"):
            observed.update(Result="success", ActiveState=active_state)
            current = alerts.job_conditions(
                config, 1010.0, show=show, prior_state=prior_state
            )
            self.assertEqual(current, {key: title})
            self.assertEqual(
                alerts.run(
                    config, current, 1010.0, sender=self.sender, prior_state=prior_state
                ),
                0,
            )
            self.assertEqual(len(self.sent), 1)
            prior_state = alerts.read_state(config["state_file"])

        observed.update(Result="success", ActiveState="inactive")
        current = alerts.job_conditions(config, 1020.0, show=show, prior_state=prior_state)
        self.assertEqual(current, {})
        self.assertEqual(
            alerts.run(config, current, 1020.0, sender=self.sender, prior_state=prior_state), 0
        )
        self.assertEqual(len(self.sent), 2)
        self.assertIn("CLEARED", self.sent[1][0])
        self.assertEqual(alerts.read_state(config["state_file"]), {})

    def test_log_shipping_is_stale_after_ten_minutes(self):
        # Owner decision 2026-12-03: shipping runs every 5 minutes and DEP-6 sets a 15-minute
        # RPO, so a shipping run older than 10 minutes alerts.
        self.assertEqual(alerts.DEFAULTS["stale_after"]["cya-backup-binlog.service"], 600)
        at = 100_000.0

        def shown(age):
            def show(unit, names):
                if unit != "cya-backup-binlog.service":
                    return {"LoadState": "not-found"}
                return {
                    "LoadState": "loaded",
                    "Result": "success",
                    "ExecMainExitTimestamp": f"@{int(at - age)}",
                }

            return show

        limit = alerts.DEFAULTS["stale_after"]["cya-backup-binlog.service"]
        config = {**self.config, "jobs": [], "stale_after": {"cya-backup-binlog.service": limit}}
        self.assertEqual(alerts.job_conditions(config, at, show=shown(9 * 60)), {})
        self.assertEqual(
            set(alerts.job_conditions(config, at, show=shown(11 * 60))),
            {"stale:cya-backup-binlog.service"},
        )

    def test_a_job_without_an_exit_time_is_judged_by_its_journal(self):
        # Issue #520: after a reboot, or once systemd unloads an idle unit, ExecMainExitTimestamp
        # is empty although the job ran; the newest success in the journal decides instead.
        at = 100_000.0
        limit = 26 * HOUR
        config = {**self.config, "jobs": [], "stale_after": {"cya-backup-full-all.service": limit}}

        def show(unit, names):
            return {"LoadState": "loaded", "Result": "success", "ExecMainExitTimestamp": ""}

        asked = []

        def recent(unit, since):
            asked.append((unit, since))
            return at - 3 * HOUR

        self.assertEqual(alerts.job_conditions(config, at, show=show, last_success=recent), {})
        self.assertEqual(asked, [("cya-backup-full-all.service", at - limit)])
        self.assertEqual(
            set(alerts.job_conditions(config, at, show=show, last_success=lambda u, s: None)),
            {"stale:cya-backup-full-all.service"},
        )

    def test_an_exit_time_systemd_still_holds_is_used_without_the_journal(self):
        at = 100_000.0
        config = {**self.config, "jobs": [], "stale_after": {"cya-backup-binlog.service": 600}}

        def show(unit, names):
            return {
                "LoadState": "loaded",
                "Result": "success",
                "ExecMainExitTimestamp": f"@{int(at - 60)}",
            }

        def unused(unit, since):
            raise AssertionError("the journal is read only when systemd has no exit time")

        self.assertEqual(alerts.job_conditions(config, at, show=show, last_success=unused), {})

    def test_the_journal_lookup_reads_only_successful_runs_of_that_unit(self):
        unit = "cya-backup-full-all.service"
        line = json.dumps({"UNIT": unit, "__REALTIME_TIMESTAMP": "1797021616190963"})
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=line + "\n"))
        self.assertEqual(alerts.journal_success(unit, 1797000000.9, run=run), 1797021616.190963)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["journalctl", "--unit", unit])
        self.assertIn("@1797000000", command)
        for match in ("_PID=1", "JOB_TYPE=start", "JOB_RESULT=done"):
            self.assertIn(match, command)
        for stdout in ("", "not json\n", json.dumps({"UNIT": "other.service"}) + "\n", "[]\n"):
            with self.subTest(stdout=stdout):
                quiet = mock.Mock(return_value=mock.Mock(returncode=0, stdout=stdout))
                self.assertIsNone(alerts.journal_success(unit, 0, run=quiet))
        missing = mock.Mock(side_effect=FileNotFoundError("journalctl"))
        self.assertIsNone(alerts.journal_success(unit, 0, run=missing))
        # A journalctl that fails, even after printing a matching success, proves nothing.
        failed = mock.Mock(return_value=mock.Mock(returncode=1, stdout=line + "\n"))
        self.assertIsNone(alerts.journal_success(unit, 0, run=failed))

    def test_systemd_times_are_read_as_unix_timestamps(self):
        # Found in the issue #8 rehearsal: there is no ExecMainExitTimestampUSec property, so
        # the check reads ExecMainExitTimestamp with --timestamp=unix ("@<seconds>").
        self.assertEqual(alerts.systemd_time("@1794883609"), 1794883609.0)
        for value in ("", None, "0", "Mon 2026-11-17 02:46:49 UTC", "@0", "@x"):
            self.assertIsNone(alerts.systemd_time(value), value)
        with mock.patch.object(alerts.subprocess, "run") as run:
            run.return_value = mock.Mock(stdout="LoadState=loaded\nExecMainExitTimestamp=@5\n")
            props = alerts.unit_property("x.service", ["LoadState", "ExecMainExitTimestamp"])
        self.assertIn("--timestamp=unix", run.call_args.args[0])
        self.assertEqual(props["ExecMainExitTimestamp"], "@5")

    def test_database_refusing_connections(self):
        ok = mock.Mock(return_value=mock.Mock(returncode=0))
        refused = mock.Mock(return_value=mock.Mock(returncode=1))
        self.assertEqual(alerts.database_conditions(self.config, 0, run=ok), {})
        self.assertEqual(
            list(alerts.database_conditions(self.config, 0, run=refused)), ["database"]
        )
        missing = mock.Mock(side_effect=FileNotFoundError)
        self.assertEqual(
            list(alerts.database_conditions(self.config, 0, run=missing)), ["database"]
        )

    def test_relay_copy_missing_or_old(self):
        at = os.stat(self.relay_file).st_mtime
        self.assertEqual(alerts.relay_copy_conditions(self.config, at + 60), {})
        self.assertEqual(
            list(alerts.relay_copy_conditions(self.config, at + 3 * HOUR)), ["relay-copy"]
        )
        os.unlink(self.relay_file)
        self.assertEqual(list(alerts.relay_copy_conditions(self.config, at)), ["relay-copy"])

    def test_certificate_expiring_within_14_days(self):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "cya.example.test")])
        start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
        paths = {}
        for label, days in (("soon", 5), ("later", 60)):
            cert = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(start)
                .not_valid_after(start + datetime.timedelta(days=days + 1))
                .sign(key, hashes.SHA256())
            )
            paths[label] = os.path.join(self.dir.name, f"{label}.pem")
            with open(paths[label], "wb") as handle:
                handle.write(cert.public_bytes(serialization.Encoding.PEM))
        config = {**self.config, "certificates": [paths["soon"], paths["later"], "/missing.pem"]}
        found = alerts.certificate_conditions(
            config, datetime.datetime.now(datetime.UTC).timestamp()
        )
        self.assertEqual(set(found), {f"certificate:{paths['soon']}", "certificate:/missing.pem"})
        self.assertIn("expires in", found[f"certificate:{paths['soon']}"])

    def disks(self, layout, query=None, **config):
        """disk_conditions with fake file systems: layout maps path -> (device, total, free)."""

        def stat(path):
            if path not in layout:
                raise FileNotFoundError(path)
            return mock.Mock(st_dev=layout[path][0])

        def usage(path):
            if path not in layout:
                raise FileNotFoundError(path)
            _device, total, free = layout[path]
            return mock.Mock(total=total, used=total - free, free=free)

        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if isinstance(query, Exception):
                raise query
            if query is None:
                return mock.Mock(returncode=1, stdout="")
            return mock.Mock(returncode=0, stdout=query)

        config = {**self.config, "database_disks": True, **config}
        with (
            mock.patch.object(alerts.os, "stat", side_effect=stat),
            mock.patch.object(alerts.shutil, "disk_usage", side_effect=usage),
        ):
            return alerts.disk_conditions(config, 0, run=run), calls

    def test_low_disk_space(self):
        found, _ = self.disks({"/": (1, 100 * GIB, 5 * GIB)}, disks=["/"])
        self.assertEqual(list(found), ["disk:/"])
        self.assertIn("5.0% free (5.0 GB)", found["disk:/"])

    def test_enough_space_is_quiet(self):
        found, _ = self.disks({"/": (1, 100 * GIB, 50 * GIB)}, disks=["/"])
        self.assertEqual(found, {})

    def test_the_absolute_floor_catches_a_small_disk(self):
        # 15% free is above the 10% line, but 1.5 GB is under the default 2 GB floor.
        found, _ = self.disks({"/": (1, 10 * GIB, int(1.5 * GIB))}, disks=["/"])
        self.assertEqual(list(found), ["disk:/"])
        found, _ = self.disks({"/": (1, 10 * GIB, int(1.5 * GIB))}, disks=["/"], disk_min_free_gb=0)
        self.assertEqual(found, {})

    def test_a_missing_listed_path_is_a_condition_not_skipped(self):
        found, _ = self.disks({"/": (1, 100 * GIB, 50 * GIB)}, disks=["/", "/var/lib/mysql"])
        self.assertEqual(list(found), ["disk-missing:/var/lib/mysql"])
        self.assertIn("does not exist", found["disk-missing:/var/lib/mysql"])

    def test_the_database_directories_come_from_mariadb(self):
        layout = {
            "/": (1, 100 * GIB, 50 * GIB),
            "/var/lib/mariadb": (2, 20 * GIB, 1 * GIB),
            "/srv/binlog": (3, 20 * GIB, 1 * GIB),
        }
        found, calls = self.disks(
            layout, query="/var/lib/mariadb/\t/srv/binlog/mariadb-bin\n", disks=["/"]
        )
        self.assertEqual(calls, [alerts.DEFAULTS["database_dirs_query"]])
        self.assertEqual(list(found), ["disk:/var/lib/mariadb", "disk:/srv/binlog"])

    def test_no_binary_log_and_a_failed_lookup_add_nothing(self):
        layout = {"/": (1, 100 * GIB, 50 * GIB), "/var/lib/mysql": (2, 20 * GIB, 1 * GIB)}
        found, _ = self.disks(layout, query="/var/lib/mysql/\tNULL\n", disks=["/"])
        self.assertEqual(list(found), ["disk:/var/lib/mysql"])
        for query in (None, OSError("no client"), alerts.subprocess.TimeoutExpired("m", 20)):
            with self.subTest(query=query):
                found, _ = self.disks(layout, query=query, disks=["/"])
                self.assertEqual(found, {})
        found, calls = self.disks(
            layout, query="/var/lib/mysql/\tNULL\n", disks=["/"], database_disks=False
        )
        self.assertEqual((found, calls), ({}, []))

    def test_one_file_system_is_reported_once_with_the_strictest_thresholds(self):
        # The data directory is on the root file system: one alert, under the listed path.
        layout = {"/": (1, 100 * GIB, 8 * GIB), "/var/lib/mysql": (1, 100 * GIB, 8 * GIB)}
        found, _ = self.disks(layout, query="/var/lib/mysql/\tNULL\n", disks=["/"])
        self.assertEqual(list(found), ["disk:/"])
        # A per-path entry raises the floor for that file system only.
        layout = {"/": (1, 100 * GIB, 50 * GIB), "/data": (2, 100 * GIB, 30 * GIB)}
        found, _ = self.disks(
            layout, disks=["/", {"path": "/data", "min_free_percent": 40}], database_disks=False
        )
        self.assertEqual(list(found), ["disk:/data"])
        found, _ = self.disks(
            layout, disks=["/", {"path": "/data", "min_free_gb": 40}], database_disks=False
        )
        self.assertEqual(list(found), ["disk:/data"])

    def test_the_example_configuration_matches_the_new_keys(self):
        example = json.loads((SCRIPT.parent / "monitor.json.example").read_text())
        self.assertEqual(example["disks"], ["/"])
        self.assertIs(example["database_disks"], True)
        self.assertEqual(example["disk_min_free_gb"], 2)
        self.assertEqual(example["tzdata_file"], alerts.DEFAULTS["tzdata_file"])
        self.assertEqual(example["tzdata_max_age_days"], 365)

    def tzdata(self, first_line, age_days, at=1_800_000_000):
        path = os.path.join(self.dir.name, "tzdata.zi")
        with open(path, "w") as handle:
            handle.write(first_line + "\nR x 2000 o - Jan 1 0 0 -\n")
        os.utime(path, (at - age_days * 86400, at - age_days * 86400))
        return alerts.tzdata_conditions({**self.config, "tzdata_file": path}, at)

    def test_time_zone_rules_older_than_a_year_alert(self):
        # Owner decision on #482: warn when the installed rules are more than a year old.
        self.assertEqual(self.tzdata("# version 2026f", 30), {})
        self.assertEqual(self.tzdata("# version 2026f", 365), {})
        self.assertEqual(
            self.tzdata("# version 2024a", 400),
            {"tzdata": "The time-zone rules (tzdata 2024a) are 400 days old"},
        )
        self.assertEqual(
            self.tzdata("# unexpected", 400),
            {"tzdata": "The time-zone rules (tzdata of unknown version) are 400 days old"},
        )

    def test_unreadable_time_zone_rules_are_a_condition(self):
        config = {**self.config, "tzdata_file": os.path.join(self.dir.name, "missing.zi")}
        self.assertEqual(
            alerts.tzdata_conditions(config, 1_800_000_000),
            {"tzdata": "The time-zone rules (tzdata) could not be read"},
        )

    def test_malformed_time_zone_rules_are_an_unreadable_condition(self):
        # Codex on PR #491: invalid bytes must reach the alert path, not abort the checks.
        path = os.path.join(self.dir.name, "tzdata.zi")
        with open(path, "wb") as handle:
            handle.write(b"# version 2026\xff\xfe\nR x 2000 o - Jan 1 0 0 -\n")
        config = {**self.config, "tzdata_file": path}
        self.assertEqual(
            alerts.tzdata_conditions(config, 1_800_000_000),
            {"tzdata": "The time-zone rules (tzdata) could not be read"},
        )

    def test_probe_alerts_after_two_failures_in_a_row(self):
        url = "https://cya.example.test/"
        down = lambda u: 502  # noqa: E731
        self.assertEqual(alerts.probe(self.config, url, 0, fetch=down), {})
        self.assertEqual(
            list(alerts.probe(self.config, url, 0, fetch=down)), [f"unreachable:{url}"]
        )
        self.assertEqual(alerts.probe(self.config, url, 0, fetch=lambda u: 200), {})


class SendTests(AlertsCase):
    def setUp(self):
        super().setUp()
        FakeSMTP.instances, FakeSMTP.refuse_login = [], False

    def test_starttls_login_and_both_recipients(self):
        with mock.patch.object(alerts.smtplib, "SMTP", FakeSMTP):
            alerts.send(self.relay, "subject", "body")
        calls = FakeSMTP.instances[0].calls
        self.assertEqual([c[0] for c in calls], ["connect", "starttls", "login", "send"])
        self.assertEqual(calls[-1][1], "operator@example.test, deputy@example.test")

    def test_ip_authentication_does_not_log_in(self):
        relay = {**self.relay, "auth_mode": "IP", "username": "", "password": ""}
        with mock.patch.object(alerts.smtplib, "SMTP", FakeSMTP):
            alerts.send(relay, "subject", "body")
        self.assertNotIn("login", [c[0] for c in FakeSMTP.instances[0].calls])

    def test_failures_map_to_safe_codes(self):
        FakeSMTP.refuse_login = True
        with mock.patch.object(alerts.smtplib, "SMTP", FakeSMTP):
            with self.assertRaises(alerts.SendError) as caught:
                alerts.send(self.relay, "subject", "body")
        self.assertEqual(str(caught.exception), "AUTH_FAILED")
        refused = mock.Mock(side_effect=ConnectionRefusedError("detail with secrets"))
        with mock.patch.object(alerts.smtplib, "SMTP", refused):
            with self.assertRaises(alerts.SendError) as caught:
                alerts.send(self.relay, "subject", "body")
        self.assertEqual(str(caught.exception), "CONNECT_FAILED")

    def test_a_plaintext_relay_copy_is_refused(self):
        with open(self.relay_file, "w") as handle:
            json.dump({**self.relay, "tls_mode": "NONE"}, handle)
        with self.assertRaises(alerts.SendError):
            alerts.load_relay(self.relay_file)

    def test_the_script_parses_as_python_3_9(self):
        # Found in the issue #8 rehearsal: the probe host's python3 is 3.9 (Rocky Linux 9).
        import ast

        source = SCRIPT.read_text()
        ast.parse(source, feature_version=(3, 9))
        self.assertNotRegex(source, r"from datetime import[^\n]*\bUTC\b")

    def test_the_script_is_executable_and_stdlib_only(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        imports = [
            line.split()[1].split(".")[0]
            for line in SCRIPT.read_text().splitlines()
            if line.startswith(("import ", "from "))
        ]
        self.assertTrue(imports)
        for module in imports:
            self.assertIn(module, sys.stdlib_module_names, module)
