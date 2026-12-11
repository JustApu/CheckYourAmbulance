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


def unit_settings(path):
    """Each `Key=value` line of a systemd unit, as {key: [values]} (a key may repeat)."""
    found = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith(("#", ";", "[")):
            key, value = line.split("=", 1)
            found.setdefault(key.strip(), []).append(value.strip())
    return found


class RecurringJobUnitTests(SimpleTestCase):
    JOBS = sorted(
        path
        for path in (DEPLOY / "rocky9").glob("cya-*.service")
        # The application itself, and the provisioning job, which runs as root in the
        # schema-owner role (PrivilegedJobUnitTests), are not runtime jobs.
        if path.name not in ("cya.service", "cya-provisioning.service")
    )
    # Jobs that write what only the schema owner may write: the same unprivileged identity, with
    # the schema owner's environment, as `cya-manage owner` runs a command (issue #481).
    OWNER_JOBS = {"cya-zone-changes.service"}

    def test_the_notification_jobs_are_present(self):
        names = {path.stem for path in self.JOBS}
        for name in ("cya-notify-delivery", "cya-notify-overdue", "cya-notify-check-due"):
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
