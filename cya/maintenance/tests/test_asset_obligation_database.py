"""The database rules for what an asset's schedule owes, written past the commands (issue #838).

As in test_asset_problem_database, the valid row is accepted first, so that each refusal is about
the one thing the test changed.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import json
from datetime import time, timedelta
from unittest.mock import patch

from django.db import transaction
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.checks.models import CheckObligationLink
from cya.conditions.models import ObligationDetermination
from cya.core import admin_pages
from cya.core.audit_repository import append_receipt
from cya.equipment_maintenance import checklist_commands, schedules
from cya.equipment_maintenance.models import EquipmentCheckSchedule
from cya.equipment_maintenance.problem_subject import lock
from cya.maintenance import assets
from cya.maintenance.tests.test_asset_check_database import AssetCheckDatabaseCase
from cya.obligations.models import Obligation, ObligationSelection
from cya.testing.equipment_checks import confirm
from tools.command_identity import worker_operation_id

WORKER = "worker.probe"
RECONCILE = "ASSET_OBLIGATIONS_RECONCILE"
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


class AssetObligationDatabaseCase(AssetCheckDatabaseCase):
    """The monitor is checked every day. Hours count from when its schedule was set."""

    def setUp(self):
        super().setUp()
        # These tests write the obligations themselves.
        self.enterContext(
            patch("cya.equipment_maintenance.checklist_commands.asset_schedule_changed")
        )
        self.start_at = timezone.now()
        self.checklist_id = str(self.subject(self.monitor)["equipment_checklist_id"])
        self.schedule = self.set_schedule(0)

    def hour(self, hours):
        return self.start_at + hours * HOUR

    def set_schedule(self, hours, revision=0):
        with patch("django.utils.timezone.now", return_value=self.hour(hours)):
            confirm(
                schedules.set_check_schedule,
                user=self.admin,
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                expected_revision=revision,
                repeat="daily",
                first_date=(self.hour(hours) + timedelta(days=1)).date(),
                due_time=time(7),
                window_seconds=3600,
                grace_seconds=3600 - 60 * revision,
                **admin_pages.context_ids(self.admin),
            )
        return self.latest_schedule()

    def end_schedule(self, hours):
        with patch("django.utils.timezone.now", return_value=self.hour(hours)):
            confirm(
                schedules.end_check_schedule,
                user=self.admin,
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                expected_revision=1,
                reason="Synthetic end",
                **admin_pages.context_ids(self.admin),
            )
        return self.latest_schedule()

    def publish_only_power(self):
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            source_version_id=self.power["asset_item_version_id"],
            expected_draft_id=None,
            expected_revision=0,
            items=[
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "item_id": self.power["asset_item_id"],
                }
            ],
            **admin_pages.context_ids(self.admin),
        )
        return self.publish_asset(self.asset_id)

    def latest_schedule(self):
        return EquipmentCheckSchedule.objects.filter(checklist_id=self.checklist_id).latest(
            "revision"
        )

    def job(self, hours=1, command_type=RECONCILE):
        """What a row of the job says about who wrote it."""
        key = json.dumps(["probe", new_id()], separators=(",", ":"))
        with patch("django.utils.timezone.now", return_value=self.hour(hours)):
            receipt = append_receipt(
                organization=self.org,
                operation_id=str(worker_operation_id(str(self.org.pk), WORKER, command_type, key)),
                command_type=command_type,
                request_digest="0" * 64,
                response_status=200,
                response_body={},
                correlation_id=new_id(),
                service_identity=WORKER,
                job_key=key,
            )
        return {
            "organization_id": self.org.pk,
            "command": receipt,
            "recorded_at": receipt.recorded_at,
            "actor_user": None,
            "actor_roles_at_time": [],
            "service_identity": WORKER,
            "job_key": key,
        }

    def obligation(self, stamp, pin=None, opens=10, **fields):
        """Due an hour after its window opens, with an hour of grace; the next opens a day later."""
        row = {
            "check_schedule_id": self.schedule.pk,
            "early_at": self.hour(opens),
            "due_at": self.hour(opens + 1),
            "grace_at": self.hour(opens + 2),
            "next_opens_at": self.hour(opens + 24),
            "routine": True,
            "basis_at": stamp["recorded_at"],
            **(pin or self.power),
            **fields,
        }
        return Obligation.all_subjects.create(**row, **stamp)

    def select(self, stamp, obligation, last=None, selected=True, **fields):
        row = {
            "asset_id": obligation.asset_id,
            "asset_item_id": obligation.asset_item_id,
            "due_at": obligation.due_at,
            "sequence": last.sequence + 1 if last else 1,
            "selection_type": ("REPLACE" if last else "SELECT") if selected else "RETIRE",
            "selected_obligation_id": obligation.pk if selected else None,
            "previous_selection": last,
            **fields,
        }
        return ObligationSelection.all_subjects.create(**row, **stamp)

    def supersede(self, stamp, obligation, **fields):
        return ObligationDetermination.objects.create(
            **{
                "obligation_id": obligation.pk,
                "due_at": obligation.due_at,
                "determination_type": "SUPERSEDED",
                "explanation": "Synthetic",
                **fields,
            },
            **stamp,
        )

    def owed(self, pin=None, opens=10, hours=1, **fields):
        """An obligation that is in effect: (obligation, its selection)."""
        with transaction.atomic():
            stamp = self.job(hours)
            row = self.obligation(stamp, pin, opens, **fields)
            return row, self.select(stamp, row)

    def linked(self, obligation, hours, pin=None, before=None, ordinal=0, **fields):
        """A check at that hour, or its correction, linked to the obligation."""
        with transaction.atomic():
            stamp = self.stamped(
                "CHECK_CORRECTION" if before else "CHECK_RECORD",
                hours if hasattr(hours, "tzinfo") else self.hour(hours),
            )
            check = self.check(pin or self.power, before=before, stamp=stamp, **fields)
            self.link(check, obligation, stamp, ordinal)
        return check

    @staticmethod
    def link(check, obligation, stamp, ordinal=0):
        return CheckObligationLink.objects.create(
            check_record_id=check.pk, obligation_id=obligation.pk, ordinal=ordinal, **stamp
        )


class ObligationSubjectTests(AssetObligationDatabaseCase):
    def test_an_obligation_names_one_whole_subject(self):
        self.takes(lambda: self.obligation(self.job()))
        for wrong, refusal in (
            ({"vehicle": self.vehicles[0]}, "obligation_one_subject"),
            ({"item": self.suction}, "obligation_one_subject"),
            ({"late_seconds": 3600}, "obligation_one_subject"),
            ({"routine": False}, "obligation"),
            ({"kit_key": new_id()}, "obligation_one_subject"),
            ({"check_schedule_id": None}, "obligation is not of this schedule"),
            ({"asset_item_version_id": None}, "obligation version is not in force"),
            ({"asset_item_id": None}, "obligation_one_subject"),
            ({"asset_id": None}, ""),
        ):
            with self.subTest(wrong=wrong):
                self.refuses(lambda wrong=wrong: self.obligation(self.job(), **wrong), refusal)

    def test_its_window_is_in_order(self):
        opens = self.hour(34)
        # A clock change can open the next window before this check is due.
        self.takes(
            lambda: self.obligation(
                self.job(), grace_at=self.hour(11) - TICK - HOUR / 2, next_opens_at=self.hour(10.5)
            )
        )
        self.takes(lambda: self.obligation(self.job(), next_opens_at=None))
        self.takes(lambda: self.obligation(self.job(), grace_at=opens - TICK))
        self.refuses(lambda: self.obligation(self.job(), grace_at=opens), "obligation_window_order")
        self.refuses(
            lambda: self.obligation(self.job(), early_at=self.hour(12)), "obligation_window_order"
        )

    def test_only_its_own_job_writes_it(self):
        for command_type in ("OBLIGATIONS_RECONCILE", "AD_HOC_INSPECTION_REQUEST"):
            with self.subTest(command_type):
                self.refuses(
                    lambda command_type=command_type: self.obligation(
                        self.job(command_type=command_type)
                    ),
                    "obligation receipt attribution mismatch",
                )

    def test_the_same_content_is_stored_once(self):
        self.owed()
        self.refuses(lambda: self.obligation(self.job()), "Duplicate entry")

    def test_the_item_and_the_schedule_are_of_that_asset(self):
        battery = self.pump[1][0]
        self.refuses(
            lambda: self.obligation(self.job(), battery), "obligation is not of this schedule"
        )
        self.refuses(
            lambda: self.obligation(self.job(), {**self.power, "asset_item_id": new_id()}),
            "foreign key",
        )

    def test_the_version_in_force_at_the_opening_governs(self):
        newer = self.edited(*self.monitor)
        self.takes(lambda: self.obligation(self.job(), newer[0]))
        self.refuses(lambda: self.obligation(self.job()), "obligation version is not in force")

    def test_nothing_is_owed_before_the_schedule_or_after_an_end(self):
        self.takes(lambda: self.obligation(self.job(), early_at=self.schedule.effective_at))
        self.refuses(
            lambda: self.obligation(self.job(), early_at=self.schedule.effective_at - TICK),
            "obligation is not of this schedule",
        )
        ended = self.end_schedule(2)
        self.refuses(
            lambda: self.obligation(self.job(3), check_schedule_id=ended.pk),
            "obligation is not of this schedule",
        )
        self.end_checklist()
        self.refuses(lambda: self.obligation(self.job(3)), "obligation checklist has ended")

    def test_a_retired_asset_owes_nothing_new(self):
        self.retire(self.asset_id)
        self.refuses(lambda: self.obligation(self.job()), "obligation asset is not in use")

    def test_it_never_changes(self):
        row, selection = self.owed()
        for model, pk in ((Obligation, row.pk), (ObligationSelection, selection.pk)):
            rows = model.all_subjects.filter(pk=pk)
            self.refuses(lambda rows=rows: rows.update(due_at=self.hour(12)), "append-only")
            self.refuses(lambda rows=rows: rows._raw_delete(rows.db), "append-only")

    def test_readers_of_vehicles_do_not_see_it(self):
        self.owed()
        self.assertFalse(Obligation.objects.exists())
        self.assertFalse(ObligationSelection.objects.exists())


class SelectionTests(AssetObligationDatabaseCase):
    def test_one_that_was_replaced_may_apply_again(self):
        first, chosen = self.owed()
        newer = self.edited(*self.monitor)

        def replaced(hours, old, new, last, prior=None):
            stamp = self.job(hours)
            row = new or self.obligation(stamp, newer[0])
            ended = self.supersede(stamp, old, prior_determination=prior)
            chosen = self.select(stamp, row, last, supersession_determination=ended)
            return row, chosen

        with transaction.atomic():
            second, last = replaced(2, first, None, chosen)
        with transaction.atomic():
            again, last = replaced(3, second, first, last)
        self.assertEqual((again.pk, last.sequence), (first.pk, 3))
        self.refuses(lambda: replaced(4, first, first, last), "obligation already selected")

    def test_one_that_was_retired_may_apply_again(self):
        row, chosen = self.owed()
        with transaction.atomic():
            stamp = self.job(2)
            ended = self.supersede(stamp, row)
            last = self.select(stamp, row, chosen, selected=False, supersession_determination=ended)
        self.takes(lambda: self.select(self.job(3), row, last))

    def test_a_replacement_needs_the_end_of_the_one_before(self):
        row, chosen = self.owed()
        self.refuses(
            lambda: self.select(self.job(2), row, chosen, selected=False),
            "selection",
        )
        other, _ = self.owed(self.leads)

        def wrong_end():
            stamp = self.job(2)
            ended = self.supersede(stamp, other)
            self.select(stamp, row, chosen, selected=False, supersession_determination=ended)

        self.refuses(wrong_end, "selection supersession mismatch")

    def test_it_is_about_the_item_of_its_obligation(self):
        row, _ = self.owed()
        other, _ = self.owed(self.leads)

        def crossed():
            stamp = self.job(2)
            mine = self.obligation(stamp, opens=34)
            self.select(stamp, mine, selected_obligation_id=other.pk)

        self.refuses(crossed, "foreign key")
        self.refuses(
            lambda: self.select(self.job(2), row, vehicle=self.vehicles[0]),
            "selection_one_subject",
        )

    def test_every_writer_waits_for_the_asset(self):
        row, chosen = self.owed()
        with transaction.atomic():
            lock(str(self.org.pk), self.asset_id)
            for write in (
                lambda: self.obligation(self.job(2), opens=34),
                lambda: self.select(self.job(2), row, chosen),
                lambda: self.supersede(self.job(2), row),
            ):
                self.waits(transaction.atomic(write))


class LinkTests(AssetObligationDatabaseCase):
    LATE = "check is in the next window"
    CHANGED = "check is after a change of schedule"

    def test_a_check_counts_from_the_opening_until_the_next_window(self):
        row, _ = self.owed()
        for hours, refusal in (
            (self.hour(10) - TICK, "check is before the window"),
            (10, None),
            (12, None),
            (self.hour(34) - TICK, None),
            # Also when the obligation of the next window was never created.
            (34, self.LATE),
        ):
            with self.subTest(hours=hours):
                call = lambda hours=hours: self.linked(row, hours)  # noqa: E731
                self.refuses(call, refusal) if refusal else self.takes(call)

    def test_it_is_of_the_command_that_recorded_the_check(self):
        row, _ = self.owed()

        def link(**other):
            stamp = self.stamped("CHECK_RECORD", self.hour(11))
            check = self.check(self.power, stamp=stamp)
            return self.link(check, row, {**stamp, **other})

        def receipt(command_type):
            with transaction.atomic():
                return self.stamped(command_type, self.hour(11))["command"]

        self.takes(link)
        for other in (
            {"actor_user": self.admin},
            {"recorded_at": self.hour(11) + TICK},
            {"command": receipt("CHECK_RECORD")},
            {"command": receipt("ASSET_STATUS_PROBE")},
        ):
            with self.subTest(other=list(other)):
                self.refuses(
                    lambda other=other: link(**other), "check obligation link scope mismatch"
                )

    def test_it_is_about_the_same_item_and_has_one_obligation(self):
        row, _ = self.owed()
        other, _ = self.owed(opens=34)
        self.takes(lambda: self.linked(row, 11))
        self.refuses(
            lambda: self.linked(row, 11, self.leads), "check obligation link scope mismatch"
        )
        self.refuses(
            lambda: self.linked(row, 11, self.pump[1][0]), "check obligation link scope mismatch"
        )
        self.refuses(
            lambda: self.linked(row, 11, ordinal=1), "check of an asset has one obligation"
        )

        def twice():
            stamp = self.stamped("CHECK_RECORD", self.hour(11))
            check = self.check(self.power, stamp=stamp)
            self.link(check, row, stamp)
            self.link(check, other, stamp, 1)

        self.refuses(twice, "check of an asset has one obligation")

    def test_the_obligation_is_the_one_in_effect(self):
        row, chosen = self.owed()
        with transaction.atomic():
            stamp = self.job(2)
            ended = self.supersede(stamp, row)
            self.select(stamp, row, chosen, selected=False, supersession_determination=ended)
        self.refuses(lambda: self.linked(row, 11), "linked obligation is not the one in effect")

        def never_selected():
            other = self.obligation(self.job(3), self.leads)
            self.linked(other, 11, self.leads)

        self.refuses(never_selected, "linked obligation is not the one in effect")

    def test_another_schedule_moves_the_limit_to_its_first_window(self):
        """EQC-9: one already due stays owed until the first window under the new schedule."""
        row, _ = self.owed()
        changed = self.set_schedule(12, revision=1)
        self.takes(lambda: self.linked(row, 40))
        self.owed(opens=60, hours=13, check_schedule_id=changed.pk)
        self.takes(lambda: self.linked(row, self.hour(60) - TICK))
        self.refuses(lambda: self.linked(row, 60), self.CHANGED)

    def test_a_schedule_set_after_the_next_window_does_not_move_it(self):
        row, _ = self.owed()
        self.set_schedule(36, revision=1)
        self.refuses(lambda: self.linked(row, 37), self.LATE)

    def test_the_end_of_the_schedule_ends_it(self):
        row, _ = self.owed()
        self.end_schedule(12)
        self.takes(lambda: self.linked(row, self.hour(12) - TICK))
        self.refuses(lambda: self.linked(row, 12), self.CHANGED)

    def test_an_item_that_left_the_checklist_ends_it(self):
        """A session keeps its version, so its item can still be checked, but nothing owes it."""
        session = self.start(**self.subject(self.monitor))
        pins = {"power": self.power, "leads": self.leads}
        rows = {name: self.owed(pin, opens=0.5, hours=0.2)[0] for name, pin in pins.items()}
        first = self.linked(rows["leads"], 0.6, self.leads, session=session)
        with patch("django.utils.timezone.now", return_value=self.hour(0.8)):
            self.publish_only_power()
        self.takes(lambda: self.linked(rows["power"], 1, session=session))
        self.refuses(
            lambda: self.linked(rows["leads"], 1, self.leads, session=session),
            "check item is no longer on the checklist",
        )
        self.takes(
            lambda: self.linked(
                rows["leads"], 2, self.leads, before=first, session=session, outcome="FAILED"
            )
        )

    def test_nothing_from_before_a_restoration_is_satisfied_afterwards(self):
        """SPEC EQC-13, issue #841: the link, and the completion of a check without one."""
        row, _ = self.owed()
        before = self.check(self.leads, at=self.hour(11), **self.UNABLE)
        for hours, command in (
            (15, assets.retire_equipment_asset),
            (16, assets.restore_equipment_asset),
        ):
            [record] = assets.asset_contexts(self.admin, [self.asset_id]).values()
            with patch("django.utils.timezone.now", return_value=self.hour(hours)):
                command(
                    asset_id=self.asset_id,
                    revision=record.revision,
                    reason="Synthetic",
                    **admin_pages.context_ids(self.admin),
                )
        after = self.check(self.leads, at=self.hour(17), **self.UNABLE)
        refusal = "check is for a due time from before the asset was restored"
        self.refuses(lambda: self.linked(row, 17), refusal)
        unlinked, _ = self.owed(self.leads, hours=40)
        self.refuses(lambda: self.complete(unlinked, after, hours=50), refusal)
        self.takes(lambda: self.complete(unlinked, before, hours=50))

    def test_a_correction_counts_where_its_first_check_did(self):
        row, _ = self.owed()
        first = self.linked(row, 11)
        self.end_schedule(12)
        self.takes(lambda: self.linked(row, 90, before=first, outcome="FAILED"))
        early = self.check(self.leads, at=self.hour(9))
        late, _ = self.owed(self.leads)
        self.refuses(
            lambda: self.linked(late, 11, self.leads, before=early), "check is before the window"
        )

    def test_a_check_waits_for_the_asset(self):
        row, _ = self.owed()
        with transaction.atomic():
            lock(str(self.org.pk), self.asset_id)
            self.waits(lambda: self.linked(row, 11))


class CompletionTests(AssetObligationDatabaseCase):
    UNABLE = {"outcome": "UNABLE_TO_INSPECT", "explanation": "Synthetic reason"}

    def complete(self, row, check, actor=None, roles=None, hours=13):
        """The command decides who may; the database asks for no built-in role (MAZ-6)."""
        with patch("django.utils.timezone.now", return_value=self.hour(hours)):
            stamp = self.stamp("SUPERVISOR_COMPLETE_UNABLE", actor, roles)
        ObligationDetermination.objects.create(
            obligation_id=row.pk,
            due_at=row.due_at,
            determination_type="SUPERVISOR_COMPLETED",
            explanation="Synthetic",
            evaluated_inputs={"check_id": check.pk},
            **stamp,
        )

    def test_unable_to_inspect_is_completed_on_its_linked_check(self):
        row, _ = self.owed()
        unable = self.linked(row, 11, **self.UNABLE)
        self.takes(lambda: self.complete(row, unable))
        other, _ = self.owed(self.leads)
        self.refuses(lambda: self.complete(other, unable), "invalid supervisor completion")
        passed = self.linked(other, 11, self.leads)
        self.refuses(lambda: self.complete(other, passed), "invalid supervisor completion")

    def test_a_check_older_than_its_obligation_completes_it_only_in_its_time(self):
        """The run before the check failed, so it has no link (asset_links.made_before)."""

        def made(hours, pin=None, **values):
            return self.check(pin or self.power, at=self.hour(hours), **self.UNABLE, **values)

        early, unable, other, late = made(9), made(11), made(11, self.leads), made(34)
        row, _ = self.owed(hours=40)
        newer = made(41)
        for check, refusal in (
            (early, "invalid supervisor completion"),
            (other, "invalid supervisor completion"),
            (late, "check is in the next window"),
            (newer, "check is in the next window"),
        ):
            with self.subTest(refusal=refusal, at=check.recorded_at):
                self.refuses(lambda check=check: self.complete(row, check, hours=50), refusal)
        self.takes(lambda: self.complete(row, unable, hours=50))

    def test_a_check_younger_than_its_obligation_needs_a_link(self):
        row, _ = self.owed()
        unlinked = self.check(self.power, at=self.hour(11), **self.UNABLE)
        self.refuses(lambda: self.complete(row, unlinked), "invalid supervisor completion")

    def test_nor_after_the_schedule_ended(self):
        before, after = (
            self.check(self.power, at=self.hour(hours), **self.UNABLE) for hours in (11, 12.5)
        )
        self.end_schedule(12)
        row, _ = self.owed(hours=40)
        self.refuses(
            lambda: self.complete(row, after, hours=50), "check is after a change of schedule"
        )
        self.takes(lambda: self.complete(row, before, hours=50))

    def test_nor_after_another_schedule_opened_a_window(self):
        """The run that creates the obligation creates that of the new schedule too."""
        before, after = (
            self.check(self.power, at=self.hour(hours), **self.UNABLE) for hours in (29, 31)
        )
        changed = self.set_schedule(20, revision=1)
        row, _ = self.owed(hours=40)
        self.owed(opens=30, hours=40, check_schedule_id=changed.pk)
        self.refuses(
            lambda: self.complete(row, after, hours=50), "check is after a change of schedule"
        )
        self.takes(lambda: self.complete(row, before, hours=50))

    def test_nor_after_the_item_left_the_checklist(self):
        session = self.start(**self.subject(self.monitor))
        with patch("django.utils.timezone.now", return_value=self.hour(0.8)):
            self.publish_only_power()
        checks = {
            name: self.check(pin, at=self.hour(1), session=session, **self.UNABLE)
            for name, pin in {"power": self.power, "leads": self.leads}.items()
        }
        power, _ = self.owed(opens=0.5, hours=2)
        leads, _ = self.owed(self.leads, opens=0.5, hours=2)
        self.refuses(
            lambda: self.complete(leads, checks["leads"]),
            "check item is no longer on the checklist",
        )
        self.takes(lambda: self.complete(power, checks["power"]))
