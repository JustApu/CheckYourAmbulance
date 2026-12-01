"""Default app-host email configuration parsing (SPEC DEP-13, issue #338)."""

import os
import runpy
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

SETTINGS_FILE = Path(settings.BASE_DIR) / "cya" / "settings.py"


def load_settings(mail_default_from):
    environment = {
        "CYA_SECRET_KEY": "synthetic-test-secret",
        "CYA_DB_USER": "synthetic-test-user",
        "CYA_DB_PASSWORD": "synthetic-test-password",
    }
    if mail_default_from is not None:
        environment["CYA_MAIL_DEFAULT_FROM"] = mail_default_from
    with mock.patch.dict(os.environ, environment, clear=True):
        return runpy.run_path(str(SETTINGS_FILE))


class MailSettingsTests(SimpleTestCase):
    def test_empty_default_sender_disables_default_delivery(self):
        loaded = load_settings("")
        self.assertEqual(loaded["CYA_MAIL_DEFAULT_FROM"], "")
        self.assertEqual(loaded["DEFAULT_FROM_EMAIL"], "")

    def test_valid_default_sender_is_used(self):
        loaded = load_settings("notifications@example.test")
        self.assertEqual(loaded["CYA_MAIL_DEFAULT_FROM"], "notifications@example.test")
        self.assertEqual(loaded["DEFAULT_FROM_EMAIL"], "notifications@example.test")

    def test_invalid_default_sender_fails_configuration(self):
        with self.assertRaisesRegex(
            ImproperlyConfigured, "CYA_MAIL_DEFAULT_FROM must be a valid email address"
        ):
            load_settings("not-an-address")
