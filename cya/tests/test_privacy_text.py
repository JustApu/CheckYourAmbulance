"""No user-facing text claims HIPAA or PCI DSS compliance or offers a business associate
agreement (issue #333; privacy policy). CheckYour makes none of these claims; this test fails if
a template, script or application string ever starts to.
"""

import re
from pathlib import Path

from django.test import SimpleTestCase

SOURCE_ROOT = Path(__file__).resolve().parents[1]  # the cya package
CLAIM = re.compile(r"\bHIPAA\b|\bPCI\b|business[ -]associate|\bBAA\b", re.IGNORECASE)
TEXT_SUFFIXES = {".html", ".js", ".txt", ".json", ".py"}


class ComplianceClaimTests(SimpleTestCase):
    def test_no_user_facing_text_claims_hipaa_or_pci_or_offers_a_baa(self):
        found, scanned_templates = [], 0
        for path in SOURCE_ROOT.rglob("*"):
            if path.suffix not in TEXT_SUFFIXES or not path.is_file():
                continue
            parts = set(path.relative_to(SOURCE_ROOT).parts)
            if parts & {"tests", "testing", "migrations"} or path.name.startswith("test"):
                continue
            scanned_templates += "templates" in parts
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if CLAIM.search(line):
                    found.append(f"{path.relative_to(SOURCE_ROOT)}:{number}")
        self.assertEqual(found, [], "a compliance claim appeared in application text")
        self.assertGreater(scanned_templates, 50, "the scan is not vacuous")
