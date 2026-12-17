"""The photo retention command also runs the retention jobs other apps register (issue #617)."""

from contextlib import contextmanager
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from cya.deficiencies.photo_lifecycle import PhotoRetentionReport

COMMAND = "cya.deficiencies.management.commands.prune_closed_deficiency_photo_copies"
ORGANIZATION_ID = "00000000-0000-4000-8000-000000000617"


@contextmanager
def _no_agency(organization_id, name):
    yield


class PhotoRetentionCommandTests(SimpleTestCase):
    def run_command(self, own, jobs, *, limit=7):
        out = StringIO()
        with (
            mock.patch(f"{COMMAND}.use_agency", side_effect=_no_agency) as agency,
            mock.patch(f"{COMMAND}.remove_expired_server_copies", return_value=own) as photos,
            mock.patch(f"{COMMAND}.registered_retention_jobs", return_value=tuple(jobs)),
        ):
            try:
                call_command(
                    "prune_closed_deficiency_photo_copies",
                    organization_id=ORGANIZATION_ID,
                    limit=limit,
                    stdout=out,
                )
            finally:
                self.output = out.getvalue()
        return agency, photos

    def test_adds_registered_jobs_to_the_photo_report(self):
        incident_job = mock.Mock(return_value=PhotoRetentionReport(removed=2, skipped=1))
        other_job = mock.Mock(return_value=PhotoRetentionReport(already=3))

        agency, photos = self.run_command(
            PhotoRetentionReport(removed=1, already=1), [incident_job, other_job]
        )

        agency.assert_called_once()
        self.assertEqual(agency.call_args.args[0], ORGANIZATION_ID)
        photos.assert_called_once_with(ORGANIZATION_ID, limit=7)
        incident_job.assert_called_once_with(ORGANIZATION_ID, limit=7)
        other_job.assert_called_once_with(ORGANIZATION_ID, limit=7)
        self.assertEqual(
            self.output.strip(),
            f"{ORGANIZATION_ID}: removed=3 already=4 skipped=1 errors=0",
        )

    def test_an_error_in_a_registered_job_fails_the_command(self):
        job = mock.Mock(return_value=PhotoRetentionReport(errors=1))

        with self.assertRaisesMessage(CommandError, "could not be removed safely"):
            self.run_command(PhotoRetentionReport(removed=1), [job])

        self.assertIn("removed=1 already=0 skipped=0 errors=1", self.output)

    def test_no_registered_jobs_keeps_the_photo_report(self):
        self.run_command(PhotoRetentionReport(skipped=2), [])

        self.assertIn("removed=0 already=0 skipped=2 errors=0", self.output)

    def test_a_malformed_organization_runs_no_job(self):
        job = mock.Mock()
        with (
            mock.patch(f"{COMMAND}.remove_expired_server_copies") as photos,
            mock.patch(f"{COMMAND}.registered_retention_jobs", return_value=(job,)),
            self.assertRaisesMessage(CommandError, "canonical UUID"),
        ):
            call_command(
                "prune_closed_deficiency_photo_copies",
                organization_id=ORGANIZATION_ID.replace("0617", "0617-x"),
                stdout=StringIO(),
            )
        photos.assert_not_called()
        job.assert_not_called()
