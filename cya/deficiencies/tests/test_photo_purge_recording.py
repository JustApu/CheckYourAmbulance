"""Purge marker recording continues safely across bad records and missing agencies."""

import unittest
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.core.exceptions import ObjectDoesNotExist

from cya.deficiencies import photo_purge
from cya.deficiencies.photo_purge_spool import PhotoPurgeSpoolError

AGENCY_MISSING = "11111111-1111-4111-8111-111111111111"
AGENCY_PRESENT = "22222222-2222-4222-8222-222222222222"
ACTOR = "33333333-3333-4333-8333-333333333333"
FILE_ID = "44444444-4444-4444-8444-444444444444"
PHOTO_ID = "55555555-5555-4555-8555-555555555555"


class PhotoPurgeRecordingTests(unittest.TestCase):
    def test_bad_record_and_deleted_agency_do_not_block_later_agencies(self):
        bad_operation = str(uuid4())
        missing_operation = str(uuid4())
        present_operation = str(uuid4())
        records = [
            (AGENCY_MISSING, bad_operation, None),
            (AGENCY_MISSING, missing_operation, None),
            (AGENCY_PRESENT, present_operation, None),
        ]
        timestamp = datetime(2026, 12, 13, tzinfo=UTC)

        def payload(agency_id, operation_id):
            return {
                "organization_id": agency_id,
                "outbox_id": str(uuid4()),
                "stored_file_id": FILE_ID,
                "photo_id": PHOTO_ID,
                "operation_id": operation_id,
                "reason": "Synthetic purge",
                "actor_user_id": ACTOR,
                "actor_roles_at_time": ["ADMINISTRATOR"],
                "recorded_at": timestamp.isoformat(),
            }

        existing_event = SimpleNamespace(
            pk=str(uuid4()),
            operation_id="",
            actor_kind="AGENCY_USER",
            actor_id=ACTOR,
            target_type="stored_file",
            target_id=FILE_ID,
            action="DEFICIENCY_PHOTO_PURGE",
            agency_id=AGENCY_PRESENT,
            recorded_at=timestamp,
            outcome="SUCCEEDED",
            new_snapshot={},
        )
        marker = SimpleNamespace(audit_event_id=existing_event.pk, audit_event=existing_event)

        class AgencyMissing(ObjectDoesNotExist):
            pass

        class FakeAgency:
            DoesNotExist = AgencyMissing

            def __init__(self, pk):
                self.pk = pk

        class AgencyManager:
            def using(self, _alias):
                return self

            def get(self, *, pk):
                if pk == AGENCY_MISSING:
                    raise AgencyMissing
                return FakeAgency(pk)

        class FakeAgencyModel:
            DoesNotExist = AgencyMissing
            objects = AgencyManager()

        class RoutingMarker:
            def __init__(self, **values):
                self.__dict__.update(values)
                self.audit_event = existing_event
                self.audit_event_id = existing_event.pk

            def save(self, *, using):
                self.saved_using = using

        class MarkerQuery:
            def __init__(self):
                self.calls = 0

            def first(self):
                self.calls += 1
                return None if self.calls == 1 else marker

        class MarkerManager:
            def __init__(self):
                self.query = MarkerQuery()

            def using(self, _alias):
                return self

            def filter(self, **_kwargs):
                return self.query

        marker_manager = MarkerManager()
        event = SimpleNamespace(pk=existing_event.pk, recorded_at=timestamp)

        def record_change(**kwargs):
            kwargs["apply"](event)
            return SimpleNamespace(event=event)

        with (
            mock.patch.object(photo_purge, "pending_purges", return_value=records),
            mock.patch.object(
                photo_purge,
                "read_record",
                side_effect=[
                    PhotoPurgeSpoolError("malformed"),
                    payload(AGENCY_MISSING, missing_operation),
                    payload(AGENCY_PRESENT, present_operation),
                ],
            ) as read_record,
            mock.patch.object(photo_purge, "Agency", FakeAgencyModel),
            mock.patch.object(photo_purge, "RoutingPhotoPurge", RoutingMarker),
            mock.patch.object(RoutingMarker, "objects", marker_manager, create=True),
            mock.patch.object(photo_purge.transaction, "atomic", return_value=nullcontext()),
            mock.patch.object(photo_purge, "record_change", side_effect=record_change) as audit,
            mock.patch.object(photo_purge, "write_record") as write_ack,
            mock.patch.object(photo_purge, "remove_record") as remove_purge,
        ):
            report = photo_purge.record_spooled_purges(limit=3)

        self.assertEqual((report.recorded, report.errors), (1, 2))
        self.assertEqual(read_record.call_count, 3)
        audit.assert_called_once()
        write_ack.assert_called_once()
        remove_purge.assert_called_once()


class PurgeOwnerTests(unittest.TestCase):
    """Spool records name their owner (issue #617 part B2); older ones are a photo's JPEG."""

    def test_a_record_without_owner_fields_is_a_deficiency_photo(self):
        self.assertEqual(photo_purge._owner({"photo_id": PHOTO_ID}), ("DEFICIENCY_PHOTO", "JPEG"))

    def test_another_records_file_may_be_a_photo_or_a_document(self):
        for owner in ("PROPERTY_INCIDENT_FILE", "MAINTENANCE_FILE"):
            for kind in ("JPEG", "PDF"):
                with self.subTest(owner=owner, kind=kind):
                    self.assertEqual(
                        photo_purge._owner({"owner_kind": owner, "file_kind": kind}), (owner, kind)
                    )

    def test_an_unknown_owner_or_kind_is_refused(self):
        for payload in (
            {"owner_kind": "DEFICIENCY_PHOTO", "file_kind": "PDF"},
            {"owner_kind": "SOMETHING_ELSE", "file_kind": "JPEG"},
            {"owner_kind": "PROPERTY_INCIDENT_FILE", "file_kind": "PNG"},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                photo_purge._owner(payload)

    def test_only_both_owner_fields_or_neither_are_accepted(self):
        expected = {"photo_id", "reason"}
        self.assertTrue(photo_purge._has_fields({"photo_id": 1, "reason": 2}, expected))
        self.assertTrue(
            photo_purge._has_fields(
                {"photo_id": 1, "reason": 2, "owner_kind": 3, "file_kind": 4}, expected
            )
        )
        self.assertFalse(
            photo_purge._has_fields({"photo_id": 1, "reason": 2, "owner_kind": 3}, expected)
        )

    def test_a_marker_snapshot_names_its_owner(self):
        values = {"reason": "Synthetic"}
        self.assertEqual(
            photo_purge._marker_snapshot("DEFICIENCY_PHOTO", "JPEG", PHOTO_ID, values),
            {"photo_id": PHOTO_ID, "reason": "Synthetic"},
        )
        self.assertEqual(
            photo_purge._marker_snapshot("PROPERTY_INCIDENT_FILE", "PDF", PHOTO_ID, values),
            {"incident_file_id": PHOTO_ID, "file_kind": "PDF", "reason": "Synthetic"},
        )
        self.assertEqual(
            photo_purge._marker_snapshot("MAINTENANCE_FILE", "PDF", PHOTO_ID, values),
            {"maintenance_file_id": PHOTO_ID, "file_kind": "PDF", "reason": "Synthetic"},
        )

    def test_an_outbox_row_names_its_owner(self):
        photo = SimpleNamespace(incident_file_id=None, photo_id=PHOTO_ID)
        incident = SimpleNamespace(incident_file_id=FILE_ID, photo_id=None)
        self.assertEqual(photo_purge._outbox_owner(photo), ("DEFICIENCY_PHOTO", PHOTO_ID))
        self.assertEqual(photo_purge._outbox_owner(incident), ("PROPERTY_INCIDENT_FILE", FILE_ID))
        maintenance = SimpleNamespace(
            incident_file_id=None, photo_id=None, maintenance_file_id=FILE_ID
        )
        self.assertEqual(photo_purge._outbox_owner(maintenance), ("MAINTENANCE_FILE", FILE_ID))


if __name__ == "__main__":
    unittest.main()
