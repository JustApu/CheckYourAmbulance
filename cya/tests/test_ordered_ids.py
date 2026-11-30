"""Time-ordered save-path ids (issue #278 option C): format, ordering and where they are used."""

import re
from unittest import mock
from uuid import UUID

from django.test import SimpleTestCase

from cya.accounts.fields import new_id, new_ordered_id
from cya.checks.models import CheckObligationLink, CheckRecord
from cya.core.models import AuditEvent, CommandReceipt

# The identity CHECK constraints every table applies (for example cya_check_link_identity).
DATABASE_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


class OrderedIdTests(SimpleTestCase):
    def test_is_a_canonical_version_7_rfc_9562_uuid(self):
        for _ in range(1000):
            value = new_ordered_id()
            parsed = UUID(value)
            self.assertEqual(str(parsed), value, "canonical lowercase form")
            self.assertEqual(parsed.version, 7)
            self.assertEqual(parsed.variant, "specified in RFC 4122")
            self.assertRegex(value, DATABASE_PATTERN)

    def test_leading_48_bits_are_unix_milliseconds(self):
        with mock.patch("cya.accounts.fields.time.time_ns", return_value=1_764_000_000_123_456_789):
            value = new_ordered_id()
        self.assertEqual(UUID(value).int >> 80, 1_764_000_000_123)

    def test_ids_from_later_milliseconds_sort_later_as_stored_text(self):
        # CHAR(36) ascii_bin compares bytes, so text order is the index order.
        times = [1_764_000_000_000_000_000 + n * 1_000_000 for n in range(50)]
        with mock.patch("cya.accounts.fields.time.time_ns", side_effect=times):
            ids = [new_ordered_id() for _ in times]
        self.assertEqual(ids, sorted(ids))

    def test_random_bits_keep_ids_distinct_within_a_millisecond(self):
        with mock.patch("cya.accounts.fields.time.time_ns", return_value=1_764_000_000_000_000_000):
            ids = {new_ordered_id() for _ in range(10_000)}
        self.assertEqual(len(ids), 10_000)

    def test_only_the_save_path_tables_default_to_ordered_ids(self):
        for model in (CheckRecord, CheckObligationLink, CommandReceipt, AuditEvent):
            self.assertIs(model._meta.pk.default, new_ordered_id, model.__name__)
        # Everything else keeps random version 4 ids (no global generator switch).
        self.assertEqual(UUID(new_id()).version, 4)
