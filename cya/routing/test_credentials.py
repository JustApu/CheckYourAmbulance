"""Reading an agency's runtime credentials file (SPEC 9.0.0 TEN-10; issue #439)."""

import os
import shutil
import tempfile
import uuid
from unittest import mock

from django.test import SimpleTestCase, override_settings

from cya.routing import context, names


class RuntimeCredentialsTests(SimpleTestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        os.chmod(self.directory, 0o700)
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.name = names.database_name(str(uuid.uuid4()))
        self.path = os.path.join(self.directory, self.name + ".env")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("CYA_DB_USER=synthetic_user\nCYA_DB_PASSWORD=synthetic-password\n")
        os.chmod(self.path, 0o600)
        settings = override_settings(CYA_AGENCY_CREDENTIALS_DIR=self.directory)
        settings.enable()
        self.addCleanup(settings.disable)

    def read_as(self, euid, *, directory_uid=None, file_uid=None):
        """Read the file as if this process had euid, with the owners the test names."""
        real_lstat = os.lstat
        owners = {self.directory: directory_uid, self.path: file_uid}

        def lstat(path):
            status = real_lstat(path)
            uid = owners.get(os.fspath(path))
            if uid is None:
                return status
            values = list(status)
            values[4] = uid  # st_uid
            return os.stat_result(values)

        with mock.patch("os.geteuid", return_value=euid), mock.patch("os.lstat", lstat):
            return context.runtime_credentials(self.name)

    def test_the_service_user_reads_its_own_file(self):
        self.assertEqual(
            context.runtime_credentials(self.name), ("synthetic_user", "synthetic-password")
        )

    def test_root_reads_a_file_the_service_user_owns(self):
        # The host-alert relay export runs as root to write its root-only host copy (#439).
        self.assertEqual(
            self.read_as(0, directory_uid=0, file_uid=4242),
            ("synthetic_user", "synthetic-password"),
        )

    def test_another_user_is_still_refused(self):
        with self.assertRaisesMessage(context.AgencyCredentialsMissing, "not owned by the service"):
            self.read_as(4243, directory_uid=0, file_uid=4242)

    def test_root_still_needs_a_root_owned_directory(self):
        with self.assertRaisesMessage(context.AgencyCredentialsMissing, "not protected"):
            self.read_as(0, directory_uid=4242, file_uid=4242)

    def test_root_still_refuses_a_file_others_can_read(self):
        os.chmod(self.path, 0o640)
        with self.assertRaisesMessage(context.AgencyCredentialsMissing, "readable by others"):
            self.read_as(0, directory_uid=0, file_uid=4242)
