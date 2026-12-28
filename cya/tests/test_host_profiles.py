"""The Ubuntu host profile reuses the Rocky Linux 9 nginx configuration (issue #6).

deploy/ubuntu2604/nginx.conf is the deploy/rocky9 file with only the worker user and the
dynamic-modules path changed for Ubuntu's package, so a change to one must reach the other.

The recurring application jobs in deploy/rocky9 (both profiles install them) run as the
unprivileged identity with the runtime environment (the zone-change job with the schema owner's,
issue #481), never two at once, from a timer, and are watched by the operations alerts (issues #6,
#8, #222).
"""

import json
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

DEPLOY = Path(settings.BASE_DIR) / "deploy"
# The only directives that differ: Rocky's value, then Ubuntu's.
UBUNTU_CHANGES = {
    "user nginx;": "user www-data;",
    "include /usr/share/nginx/modules/*.conf;": "include /etc/nginx/modules-enabled/*.conf;",
}


def directives(path):
    """The configuration lines without comments, as Ubuntu would receive them."""
    lines = []
    for line in path.read_text().splitlines():
        if line.lstrip().startswith("#"):
            continue
        lines.append(UBUNTU_CHANGES.get(line, line))
    return lines


class UbuntuNginxProfileTests(SimpleTestCase):
    def test_ubuntu_nginx_conf_is_the_rocky_file_with_only_the_ubuntu_lines_changed(self):
        rocky = directives(DEPLOY / "rocky9" / "nginx.conf")
        ubuntu = directives(DEPLOY / "ubuntu2604" / "nginx.conf")
        self.assertEqual(ubuntu, rocky)

    def test_each_ubuntu_change_applies_to_exactly_one_rocky_line(self):
        rocky = (DEPLOY / "rocky9" / "nginx.conf").read_text().splitlines()
        ubuntu = (DEPLOY / "ubuntu2604" / "nginx.conf").read_text().splitlines()
        for old, new in UBUNTU_CHANGES.items():
            with self.subTest(old):
                self.assertEqual(rocky.count(old), 1)
                self.assertEqual(ubuntu.count(new), 1)
                self.assertNotIn(old, ubuntu)


class PhotoUploadNginxBodyLimitTests(SimpleTestCase):
    def test_larger_body_limit_is_scoped_to_the_file_upload_routes(self):
        config = (DEPLOY / "rocky9" / "nginx-cya.conf").read_text()
        location = (
            'location ~ "^/api/v1/deficiencies/'
            "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            '[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/photos$" {\n'
            "        client_max_body_size 20m;"
        )
        self.assertIn(location, config)
        files = (
            'location ~ "^/(inventory/incidents|vehicle-maintenance/(work|drafts))/'
            "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            '[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/files/$" {\n'
            "        client_max_body_size 20m;"
        )
        self.assertIn(files, config)
        self.assertIn("    client_max_body_size 1m;", config)
        self.assertEqual(config.count("client_max_body_size 20m;"), 2)


def unit_settings(path):
    """Each `Key=value` line of a systemd unit, as {key: [values]} (a key may repeat)."""
    found = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith(("#", ";", "[")):
            key, value = line.split("=", 1)
            found.setdefault(key.strip(), []).append(value.strip())
    return found


class PhotoApplicationUnitTests(SimpleTestCase):
    def test_application_can_write_the_private_photo_store(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya.service")
        self.assertEqual(unit["User"], ["cya"])
        self.assertEqual(unit["Group"], ["cya"])
        self.assertEqual(unit["ProtectSystem"], ["strict"])
        self.assertEqual(unit["ReadWritePaths"], ["-/var/lib/cya/photo-store"])


class RecurringJobUnitTests(SimpleTestCase):
    JOBS = sorted(
        path
        for path in (DEPLOY / "rocky9").glob("cya-*.service")
        # The application itself, and the provisioning job, which runs as root in the
        # schema-owner role (PrivilegedJobUnitTests), are not runtime jobs.
        if path.name
        not in (
            "cya.service",
            "cya-provisioning.service",
            "cya-photo-decode@.service",
        )
    )
    # Jobs that write what only the schema owner may write: the same unprivileged identity, with
    # the schema owner's environment, as `cya-manage owner` runs a command (issue #481).
    OWNER_JOBS = {"cya-zone-changes.service"}

    def test_the_notification_jobs_are_present(self):
        names = {path.stem for path in self.JOBS}
        for name in (
            "cya-notify-delivery",
            "cya-notify-overdue",
            "cya-notify-check-due",
            "cya-notify-expiration-warnings",
            "cya-notify-inventory-digests",
            "cya-notify-maintenance-alerts",
            "cya-notify-inventory-conditions",
            "cya-property-confirmations",
        ):
            with self.subTest(name):
                self.assertIn(name, names)

    def test_each_job_runs_once_at_a_time_as_the_runtime_identity(self):
        for path in self.JOBS:
            with self.subTest(path.name):
                unit = unit_settings(path)
                self.assertEqual(unit["Type"], ["oneshot"])
                self.assertEqual(unit["User"], ["cya"])
                self.assertEqual(unit["Group"], ["cya"])
                environment = "owner" if path.name in self.OWNER_JOBS else "runtime"
                self.assertEqual(
                    unit["EnvironmentFile"], [f"/etc/check-your-ambulance/{environment}.env"]
                )
                self.assertEqual(unit["WorkingDirectory"], ["/srv/cya/current"])
                self.assertEqual(len(unit["TimeoutStartSec"]), 1)
                # systemd ignores RuntimeMaxSec on Type=oneshot ("has no effect"); TimeoutStartSec
                # is the bound, so the setting would only mislead (issue #554).
                self.assertNotIn("RuntimeMaxSec", unit)
                for setting in ("NoNewPrivileges", "ProtectHome", "PrivateTmp", "PrivateDevices"):
                    self.assertEqual(unit[setting], ["yes"], setting)
                self.assertEqual(unit["ProtectSystem"], ["strict"])
                [command] = unit["ExecStart"]
                self.assertTrue(
                    command.startswith("/srv/cya/current/local/venv/bin/python manage.py ")
                )
                self.assertNotIn("owner", command)

    def test_each_job_has_a_timer_that_is_enabled_at_boot(self):
        for path in self.JOBS:
            with self.subTest(path.name):
                timer = unit_settings(path.with_suffix(".timer"))
                self.assertEqual(len(timer["OnCalendar"]), 1)
                self.assertEqual(timer["WantedBy"], ["timers.target"])

    def test_the_operations_alerts_watch_each_job(self):
        config = json.loads((DEPLOY / "monitoring" / "monitor.json.example").read_text())
        for path in self.JOBS:
            with self.subTest(path.name):
                self.assertIn(path.name, config["jobs"])

    def test_the_zone_change_job_runs_in_the_owner_role_often_and_only_with_its_command(self):
        # SPEC 15.1.0 TIME-5 (#481): a later change is applied by this job once it is due.
        self.assertEqual({path.name for path in self.JOBS} & self.OWNER_JOBS, self.OWNER_JOBS)
        unit = unit_settings(DEPLOY / "rocky9" / "cya-zone-changes.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/routing/management/commands/apply_zone_changes.py"],
        )
        self.assertTrue(unit["ExecStart"][0].endswith(" manage.py apply_zone_changes"))
        timer = unit_settings(DEPLOY / "rocky9" / "cya-zone-changes.timer")
        self.assertEqual(timer["OnCalendar"], ["*:0/5"])

    def test_the_check_due_job_is_skipped_on_a_release_without_the_command(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-notify-check-due.service")
        [condition] = unit["ConditionPathExists"]
        self.assertEqual(
            condition, "/srv/cya/current/cya/operations/management/commands/notify_check_due.py"
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- notify_check_due --limit 50"
            )
        )

    def test_the_shared_digest_job_runs_hourly_for_every_module(self):
        # SPEC 13, IRP-1 and MAL-3: one worker delivers eligible events from every module.
        unit = unit_settings(DEPLOY / "rocky9" / "cya-notify-inventory-digests.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/notifications/management/commands/send_inventory_digests.py"],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- send_inventory_digests --limit 50"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-notify-inventory-digests.timer")
        self.assertEqual(timer["OnCalendar"], ["hourly"])

    def test_the_maintenance_alert_job_runs_daily(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-notify-maintenance-alerts.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            [
                "/srv/cya/current/cya/maintenance/management/commands/"
                "notify_maintenance_due_alerts.py"
            ],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- notify_maintenance_due_alerts"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-notify-maintenance-alerts.timer")
        self.assertEqual(timer["OnCalendar"], ["*-*-* 07:05:00"])

    def test_the_inventory_condition_job_runs_hourly_and_only_with_its_command(self):
        # SPEC IRP-1 (issue #602): conditions are read only in agencies with Inventory.
        unit = unit_settings(DEPLOY / "rocky9" / "cya-notify-inventory-conditions.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/inventory/management/commands/notify_inventory_conditions.py"],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- notify_inventory_conditions --limit 50"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-notify-inventory-conditions.timer")
        self.assertEqual(timer["OnCalendar"], ["*-*-* *:20:00"])

    def test_the_property_confirmation_job_runs_hourly_and_only_with_its_command(self):
        # SPEC PROP-7, PROP-8 (issue #614): only in agencies with Inventory.
        unit = unit_settings(DEPLOY / "rocky9" / "cya-property-confirmations.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            [
                "/srv/cya/current/cya/inventory/management/commands/request_property_confirmations.py"
            ],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- request_property_confirmations"
                " --limit 50"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-property-confirmations.timer")
        self.assertEqual(timer["OnCalendar"], ["*-*-* *:35:00"])

    def test_the_inventory_archive_job_runs_daily_and_only_with_its_command(self):
        # SPEC IRP-5 (issue #606): records are archived only in agencies with Inventory.
        unit = unit_settings(DEPLOY / "rocky9" / "cya-archive-inventory-records.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/inventory/management/commands/archive_inventory_records.py"],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- archive_inventory_records"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-archive-inventory-records.timer")
        self.assertEqual(timer["OnCalendar"], ["daily"])

    def test_the_kit_audit_job_runs_hourly_and_only_with_its_command(self):
        # SPEC 18.0.0 KAUD-2 to KAUD-4 (issue #608).
        unit = unit_settings(DEPLOY / "rocky9" / "cya-kit-audits.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/seals/management/commands/select_kit_audits.py"],
        )
        self.assertTrue(
            unit["ExecStart"][0].endswith(
                " manage.py for_agencies --all-agencies -- select_kit_audits"
            )
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-kit-audits.timer")
        self.assertEqual(timer["OnCalendar"], ["*-*-* *:17:00"])

    def test_photo_archive_job_is_bounded_fenced_and_read_only_on_local_files(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-photo-archive.service")
        self.assertEqual(
            unit["ConditionPathExists"],
            ["/srv/cya/current/cya/deficiencies/management/commands/archive_deficiency_photos.py"],
        )
        [command] = unit["ExecStart"]
        self.assertTrue(
            command.endswith(
                " manage.py for_agencies --all-agencies -- archive_deficiency_photos "
                "--organization-id {agency} --limit 25"
            )
        )
        self.assertEqual(
            unit["ReadOnlyPaths"],
            [
                "-/var/lib/cya/photo-store",
                "/etc/check-your-ambulance/photos/rclone.conf",
            ],
        )
        config = json.loads((DEPLOY / "monitoring" / "monitor.json.example").read_text())
        self.assertIn("cya-photo-archive.service", config["jobs"])

    def test_photo_orphan_sweep_has_bounded_cleanup_and_is_monitored(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-photo-orphan-sweep.service")
        [command] = unit["ExecStart"]
        self.assertTrue(
            command.endswith(
                " manage.py for_agencies --all-agencies -- sweep_deficiency_photo_orphans "
                "--organization-id {agency} --limit 100"
            )
        )
        self.assertEqual(unit["ReadWritePaths"], ["-/var/lib/cya/photo-store"])
        timer = unit_settings(DEPLOY / "rocky9" / "cya-photo-orphan-sweep.timer")
        self.assertEqual(timer["OnCalendar"], ["*:0/15"])
        config = json.loads((DEPLOY / "monitoring" / "monitor.json.example").read_text())
        self.assertIn("cya-photo-orphan-sweep.service", config["jobs"])

    def test_photo_decoder_is_socket_limited_and_cannot_reach_app_data_or_network(self):
        socket = unit_settings(DEPLOY / "rocky9" / "cya-photo-decode.socket")
        self.assertEqual(socket["Accept"], ["yes"])
        self.assertEqual(socket["MaxConnections"], ["2"])
        self.assertEqual(socket["SocketGroup"], ["cya"])
        worker = unit_settings(DEPLOY / "rocky9" / "cya-photo-decode@.service")
        self.assertEqual(worker["DynamicUser"], ["yes"])
        self.assertEqual(worker["PrivateNetwork"], ["yes"])
        self.assertEqual(worker["IPAddressDeny"], ["any"])
        self.assertEqual(worker["ProtectProc"], ["invisible"])
        self.assertEqual(worker["MemoryDenyWriteExecute"], ["yes"])
        self.assertIn("/etc/check-your-ambulance", worker["InaccessiblePaths"][0])
        self.assertIn("/var/lib/cya/photo-store", worker["InaccessiblePaths"][0])

    def test_photo_retention_job_is_per_agency_and_only_writes_the_photo_store(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-photo-retention.service")
        [command] = unit["ExecStart"]
        self.assertTrue(
            command.endswith(
                " manage.py for_agencies --all-agencies -- prune_closed_deficiency_photo_copies "
                "--organization-id {agency} --limit 100"
            )
        )
        self.assertEqual(unit["ReadWritePaths"], ["-/var/lib/cya/photo-store"])
        timer = unit_settings(DEPLOY / "rocky9" / "cya-photo-retention.timer")
        self.assertEqual(timer["OnCalendar"], ["*:0/15"])

    def test_photo_restore_job_reads_archive_and_writes_only_photo_store_and_restore_state(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-photo-restore.service")
        [command] = unit["ExecStart"]
        self.assertTrue(
            command.endswith(
                " manage.py for_agencies --all-agencies -- restore_open_deficiency_photo_copies "
                "--organization-id {agency} --limit 100"
            )
        )
        # The cursor has its own state folder; the purge spool stays writable only by the purge
        # jobs, because its records drive server-copy deletion (issue #558).
        self.assertEqual(
            unit["ReadWritePaths"],
            ["-/var/lib/cya/photo-store", "-/var/lib/cya/photo-restore-state"],
        )
        self.assertEqual(
            unit["ReadOnlyPaths"],
            ["/etc/check-your-ambulance/photos/rclone.conf"],
        )
        timer = unit_settings(DEPLOY / "rocky9" / "cya-photo-restore.timer")
        self.assertEqual(timer["OnCalendar"], ["*:0/5"])

    def test_photo_purge_jobs_are_separated_by_database_and_spool_privilege(self):
        for name, command in (
            ("export", "export_deficiency_photo_purges"),
            ("record", "record_deficiency_photo_purges"),
            ("ack", "acknowledge_deficiency_photo_purges"),
        ):
            unit = unit_settings(DEPLOY / "rocky9" / f"cya-photo-purge-{name}.service")
            [exec_start] = unit["ExecStart"]
            self.assertIn(command, exec_start)
            self.assertEqual(unit["User"], ["cya"])
            self.assertEqual(unit["ReadWritePaths"], ["-/var/lib/cya/photo-purge-spool"])
            timer = unit_settings(DEPLOY / "rocky9" / f"cya-photo-purge-{name}.timer")
            self.assertEqual(timer["OnCalendar"], ["*:0/1"])

        cleanup = unit_settings(DEPLOY / "rocky9" / "cya-photo-purge-cleanup.service")
        [exec_start] = cleanup["ExecStart"]
        self.assertIn("cleanup_purged_deficiency_photo_copies", exec_start)
        self.assertEqual(cleanup["ReadWritePaths"], ["-/var/lib/cya/photo-store"])
        self.assertEqual(cleanup["ReadOnlyPaths"], ["-/var/lib/cya/photo-purge-spool"])
        cleanup_timer = unit_settings(DEPLOY / "rocky9" / "cya-photo-purge-cleanup.timer")
        self.assertEqual(cleanup_timer["OnCalendar"], ["*:0/5"])

        config = json.loads((DEPLOY / "monitoring" / "monitor.json.example").read_text())
        for name in ("export", "record", "ack", "cleanup"):
            self.assertIn(f"cya-photo-purge-{name}.service", config["jobs"])


class PrivilegedJobUnitTests(SimpleTestCase):
    """The provisioning job (SPEC 15.0.0 TEN-10, issue #478) is the one job that is not the
    runtime identity: it creates databases and accounts as the schema owner."""

    def test_the_provisioning_job_runs_once_at_a_time_as_the_schema_owner(self):
        unit = unit_settings(DEPLOY / "rocky9" / "cya-provisioning.service")
        self.assertEqual(unit["Type"], ["oneshot"])
        # Root by default, with no User= line: on systemd 259 an explicit User=root with
        # NoNewPrivileges= and PrivateDevices= drops CAP_SETUID, and the job's credentials
        # read-back must drop to the service user (#516).
        self.assertNotIn("User", unit)
        self.assertEqual(
            unit["EnvironmentFile"],
            [
                "/etc/check-your-ambulance/owner.env",
                "/etc/check-your-ambulance/provisioning.env",
            ],
        )
        self.assertEqual(unit["WorkingDirectory"], ["/srv/cya/current"])
        self.assertEqual(len(unit["TimeoutStartSec"]), 1)
        for setting in ("NoNewPrivileges", "PrivateTmp", "PrivateDevices"):
            self.assertEqual(unit[setting], ["yes"], setting)
        [command] = unit["ExecStart"]
        self.assertTrue(
            command.startswith("/srv/cya/current/local/venv/bin/python manage.py run_provisioning ")
        )
        self.assertTrue((DEPLOY / "rocky9" / "cya-provisioning.timer").is_file())
