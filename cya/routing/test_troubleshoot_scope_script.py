"""Execute the offline troubleshooting scope-field harness when the optional local Node tool is
available (issue #469). The harness lives in cya/routing/tests/, beside console_copy_harness.js.
"""

import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase


class TroubleshootScopeScriptTests(SimpleTestCase):
    @skipUnless(shutil.which("node"), "optional Node client harness is unavailable")
    def test_offline_troubleshoot_scope_regressions(self):
        script = Path(__file__).parent / "tests" / "troubleshoot_scope_harness.js"
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("troubleshoot scope script scenarios passed", result.stdout)
