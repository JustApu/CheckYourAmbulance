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


if __name__ == "__main__":
    unittest.main()
