"""The stored facts digest of an obligation projection row (issue #99)."""

import hashlib

from django.db import connection

from cya.obligations.models import ObligationProjection
from cya.obligations.tests.test_generation import GenerationCase


def digest_column():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='obligation_projection' AND COLUMN_NAME='facts_digest'"
        )
        found = cursor.fetchone()
    return None if found is None else found[0]


def stored_rows():
    with connection.cursor() as cursor:
        cursor.execute("SELECT obligation_id, facts, facts_digest FROM obligation_projection")
        return cursor.fetchall()


class ProjectionDigestTests(GenerationCase):
    def assert_digests_match_text(self):
        rows = stored_rows()
        self.assertTrue(rows)
        for oid, text, digest in rows:
            with self.subTest(obligation=oid):
                self.assertEqual(digest, hashlib.sha256(text.encode()).hexdigest())

    def test_the_digest_is_a_stored_generated_column_over_the_facts(self):
        self.assertEqual(self.generate().failures, [])
        self.assertEqual(digest_column(), "STORED GENERATED")
        self.assert_digests_match_text()

    def test_a_refresh_write_keeps_the_digest_in_step_with_the_facts(self):
        self.assertEqual(self.generate().failures, [])
        row = ObligationProjection.objects.order_by("pk").first()
        changed = {**row.facts, "obligation": {**row.facts["obligation"], "explanation": "Marker"}}
        ObligationProjection.objects.filter(pk=row.pk).update(facts=changed)
        self.assert_digests_match_text()
