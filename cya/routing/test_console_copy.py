"""Execute the offline console copy-button harness when the optional local Node tool is available.

The harness lives in cya/routing/tests/, a plain directory beside this app's tests.py module (no
__init__.py, so Python imports and test discovery ignore it), where CI's harness glob finds it.
"""

import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase


class ConsoleCopyScriptTests(SimpleTestCase):
    @skipUnless(shutil.which("node"), "optional Node client harness is unavailable")
    def test_offline_console_copy_regressions(self):
        script = Path(__file__).parent / "tests" / "console_copy_harness.js"
        result = subprocess.run(
            [shutil.which("node"), str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("console copy script scenarios passed", result.stdout)
