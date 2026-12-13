"""Monitoring query for purged photo archive objects (#343)."""

from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.core.management.base import CommandError
from django.test import SimpleTestCase
from django.utils import timezone

from cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions import (
    Command,
)


class PendingPhotoArchiveDeletionReportTests(SimpleTestCase):
    def _run(self, rows):
        output = StringIO()
        command = Command(stdout=output)
        with (
            mock.patch(
                "cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions.RoutingPhotoPurge"
            ) as purge_model,
            mock.patch(
                "cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions.RoutingPhotoPurgeArchiveDeletion"
            ) as deletion_model,
        ):
            deletion_model.objects.using.return_value.values.return_value = mock.sentinel.purge_ids
            query = purge_model.objects.using.return_value
            query.exclude.return_value.order_by.return_value.values_list.return_value.__getitem__.return_value = rows
            command.handle(max_age_minutes=15, limit=1000)
        return output.getvalue()

    def test_lists_pending_marker_ids_for_operator_action(self):
        now = timezone.now()
        row = (str(uuid4()), str(uuid4()), str(uuid4()), now - timedelta(minutes=2))
        output = self._run([row])
        self.assertIn(f"purge_id={row[0]}", output)
        self.assertIn(f"file_identifier={row[2]}", output)
        self.assertIn("pending_archive_deletions=1", output)

    def test_returns_failure_for_marker_older_than_threshold(self):
        now = timezone.now()
        row = (str(uuid4()), str(uuid4()), str(uuid4()), now - timedelta(minutes=20))
        output = StringIO()
        command = Command(stdout=output)
        with (
            mock.patch(
                "cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions.RoutingPhotoPurge"
            ) as purge_model,
            mock.patch(
                "cya.routing.management.commands.list_pending_deficiency_photo_archive_deletions.RoutingPhotoPurgeArchiveDeletion"
            ) as deletion_model,
        ):
            deletion_model.objects.using.return_value.values.return_value = mock.sentinel.purge_ids
            query = purge_model.objects.using.return_value
            query.exclude.return_value.order_by.return_value.values_list.return_value.__getitem__.return_value = [row]
            with self.assertRaises(CommandError):
                command.handle(max_age_minutes=15, limit=1000)
        self.assertIn(f"purge_id={row[0]}", output.getvalue())