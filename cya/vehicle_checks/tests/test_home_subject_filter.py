from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from cya.deficiencies.transitions import ACTIVE_STATUSES
from cya.vehicle_checks import home_panels


class HomeSubjectFilterTests(SimpleTestCase):
    @patch("cya.inspections.models.SessionProjection.objects")
    @patch("cya.inspections.models.SessionParticipant.objects")
    def test_in_progress_panel_only_reads_vehicle_sessions(self, participants, projections):
        participants.filter.return_value.values.return_value = []
        projections.filter.return_value.select_related.return_value.order_by.return_value = []
        user = SimpleNamespace(organization_id="agency-id", pk="user-id")
        now = object()

        self.assertEqual(home_panels.in_progress(user, now), [])

        projections.filter.assert_called_once_with(
            organization_id="agency-id",
            session__vehicle_id__isnull=False,
            session__in=[],
            state="OPEN",
            ends_at__gt=now,
        )

    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_problem_panel_only_reads_vehicle_owned_problems(self, objects):
        rows = MagicMock()
        rows.count.return_value = 0
        rows.select_related.return_value.order_by.return_value.__getitem__.return_value = []
        objects.filter.return_value = rows
        user = SimpleNamespace(organization_id="agency-id")

        self.assertEqual(home_panels.problems(user), {"rows": [], "total": 0})

        objects.filter.assert_called_once_with(
            organization_id="agency-id",
            deficiency__vehicle_id__isnull=False,
            status__in=ACTIVE_STATUSES,
        )

    @patch("cya.checks.models.CheckRecord.objects")
    def test_last_check_panel_only_reads_vehicle_checks(self, objects):
        rows = MagicMock()
        rows.select_related.return_value.order_by.return_value.first.return_value = None
        objects.filter.return_value = rows
        user = SimpleNamespace(organization_id="agency-id", pk="user-id")

        self.assertIsNone(home_panels.last_check(user))

        objects.filter.assert_called_once_with(
            organization_id="agency-id", actor_user=user, vehicle_id__isnull=False
        )

    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_supervisor_panel_counts_only_vehicle_owned_problems(self, objects):
        rows = MagicMock()
        rows.aggregate.return_value = {"open": 0, "verifying": 0, "unassigned": 0}
        rows.values.return_value.annotate.return_value.values_list.return_value = []
        objects.filter.return_value = rows
        user = SimpleNamespace(organization_id="agency-id")
        picture = SimpleNamespace(vehicles=[], truncated=False)

        with (
            patch("cya.checklists.models.Vehicle.objects.filter") as vehicles,
            patch("cya.operations.service.pending_requests", return_value={"requests": []}),
        ):
            vehicles.return_value.count.return_value = 0
            result = home_panels.supervisor(user, picture)

        self.assertEqual(result["tiles"]["open_problems"], 0)
        objects.filter.assert_called_once_with(
            organization_id="agency-id",
            deficiency__vehicle_id__isnull=False,
            status__in=ACTIVE_STATUSES,
        )

    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_problem_badge_counts_only_vehicle_owned_problems(self, objects):
        rows = MagicMock()
        rows.count.return_value = 3
        objects.filter.return_value = rows
        user = SimpleNamespace(organization_id="agency-id")

        self.assertEqual(home_panels.open_problem_count(user), 3)

        objects.filter.assert_called_once_with(
            organization_id="agency-id",
            deficiency__vehicle_id__isnull=False,
            status__in=ACTIVE_STATUSES,
        )
