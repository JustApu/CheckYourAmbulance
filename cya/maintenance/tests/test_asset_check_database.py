"""The database rules for a check of an asset, written past the commands (issue #837).

As in test_asset_problem_database, the valid row is accepted first, so that each refusal is about
the one thing the test changed.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from cya.accounts.fields import new_ordered_id
from cya.checks.models import CheckEvent, CheckRecord
from cya.core import admin_pages
from cya.deficiencies.models import DeficiencyEvidence
from cya.equipment_maintenance import checklist_commands
from cya.maintenance import assets
from cya.maintenance.tests.test_asset_session_database import AssetSessionDatabaseCase
from cya.testing.equipment_checks import confirm

ITEMS = (
    {"kind": "condition"},
    {"kind": "count", "expected_count": 4, "unit": "each"},
    {
        "kind": "measurement",
        "unit": "psi",
        "minimum": "500",
        "maximum": "2000.5",
    },
    {"kind": "measurement", "unit": "hours"},
    {"kind": "expiration_date"},
)
NO_PLACE = {"place_kind": "UNKNOWN"}
MISFIT = "check result does not fit the item"


class AssetCheckDatabaseCase(AssetSessionDatabaseCase):
    def setUp(self):
        super().setUp()
        self.asset_id, self.pins = self.monitor
        self.power, self.leads = self.pins

    def check(self, pin, at=None, before=None, actor=None, stamp=None, **fields):
        """One check row with its receipt; `before` is the check that it corrects."""
        row = {"outcome": "PASSED", "purpose": "ROUTINE", **NO_PLACE, **pin, **fields}
        with transaction.atomic():
            stamp = stamp or self.stamped(
                "CHECK_CORRECTION" if before else "CHECK_RECORD", at, actor
            )
            pk = new_ordered_id()
            return CheckRecord.all_subjects.create(
                pk=pk,
                operation_id=stamp["command"].operation_id,
                root_check_id=before.root_check_id if before else pk,
                predecessor_check=before,
                **row,
                **stamp,
            )

    def mixed(self):
        """An asset whose checklist has an item of each kind: its pins in the order of ITEMS."""
        asset_id = assets.create_equipment_asset(
            values={"asset_tag": "MIX-1", "name": "Synthetic mixed asset"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=asset_id,
            checklist_id=None,
            source_version_id=None,
            expected_draft_id=None,
            expected_revision=0,
            items=[
                {
                    "name": f"Item {number}",
                    "instructions": "",
                    "draft_item_id": str(uuid4()),
                    **item,
                }
                for number, item in enumerate(ITEMS)
            ],
            **admin_pages.context_ids(self.admin),
        )
        version = self.publish_asset(asset_id)
        rows = checklist_commands.EquipmentChecklistVersionItem.objects.filter(version_id=version)
        return [self.pin(asset_id, row.item_id, version) for row in rows.order_by("position")]

    def retire(self, asset_id):
        assets.retire_equipment_asset(
            asset_id=asset_id,
            revision=1,
            reason="Synthetic retirement",
            **admin_pages.context_ids(self.admin),
        )

    def end_checklist(self):
        confirm(
            checklist_commands.end_checklist,
            user=self.admin,
            asset_id=self.asset_id,
            checklist_id=str(self.subject(self.monitor)["equipment_checklist_id"]),
            reason="Synthetic end",
            **admin_pages.context_ids(self.admin),
        )


class CheckSubjectTests(AssetCheckDatabaseCase):
    def test_a_check_names_exactly_one_whole_subject(self):
        self.takes(lambda: self.check(self.power))
        for wrong, refusal in (
            ({"vehicle": self.vehicles[0]}, "check_one_subject"),
            ({"kit_presence": True}, "check_one_subject"),
            ({"outcome": "NOT_APPLICABLE"}, "check_one_subject"),
            ({"place_kind": None}, "check place is not the place of the asset"),
            ({"asset_item_id": None}, "check item is not in the version"),
            ({"asset_item_version_id": None}, "check item is not in the version"),
            ({"asset_id": None}, ""),
        ):
            with self.subTest(wrong=wrong):
                self.refuses(lambda wrong=wrong: self.check({**self.power, **wrong}), refusal)

    def test_the_item_belongs_to_the_asset_and_its_version(self):
        battery = self.pump[1][0]
        self.takes(lambda: self.check(battery))
        for name, value in battery.items():
            with self.subTest(name):
                self.refuses(
                    lambda name=name, value=value: self.check({**self.power, name: value}),
                    "check item is not in the version",
                )

    def test_the_version_is_the_one_in_force(self):
        newer = self.edited(*self.monitor)
        self.takes(lambda: self.check(newer[0]))
        self.refuses(lambda: self.check(self.power), "check version is not in force")

    def test_a_session_keeps_its_version(self):
        session = self.start(**self.subject(self.monitor))
        newer = self.edited(*self.monitor)
        self.takes(lambda: self.check(self.power, session=session))
        self.refuses(
            lambda: self.check(newer[0], session=session),
            "check session is not this vehicle and version",
        )
        self.refuses(
            lambda: self.check(self.pump[1][0], session=session),
            "check session is not this vehicle and version",
        )

    def test_a_retired_asset_and_an_ended_checklist_take_no_new_check(self):
        session = self.start(**self.subject(self.monitor))
        self.end_checklist()
        self.refuses(lambda: self.check(self.power), "checklist has ended")
        self.refuses(lambda: self.check(self.power, session=session), "checklist has ended")
        battery = self.pump[1][0]
        self.takes(lambda: self.check(battery))
        self.retire(self.pump[0])
        self.refuses(lambda: self.check(battery), "checked asset is not in use")

    def test_a_check_names_the_place_where_the_asset_is(self):
        assets.move_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            place_kind="NAMED",
            place_name="Synthetic boat house",
            **admin_pages.context_ids(self.admin),
        )
        there = {"place_kind": "NAMED", "place_name": "Synthetic boat house"}
        self.takes(lambda: self.check(self.power, **there))
        for wrong in (
            {},
            {**there, "place_name": "Elsewhere"},
            {**there, "place_name": "Synthetic Boat House"},
            {**there, "place_name": "Synthetic boat house "},
        ):
            with self.subTest(wrong=wrong):
                self.refuses(
                    lambda wrong=wrong: self.check(self.power, **wrong),
                    "check place is not the place of the asset",
                )


class CheckResultTests(AssetCheckDatabaseCase):
    def test_each_kind_holds_its_own_result(self):
        condition, count, limited, free, expires = self.mixed()
        psi, hours = {"measurement_unit": "psi"}, {"measurement_unit": "hours"}
        read = {"observed_date": date(2027, 1, 31)}
        reason = {"outcome": "UNABLE_TO_INSPECT", "explanation": "Synthetic reason"}

        def value(number, unit):
            return {"measurement_value": Decimal(number), **unit}

        good = (
            (condition, "PASSED", {}),
            (condition, "FAILED", {}),
            (count, "PASSED", {"quantity": 4}),
            (count, "FAILED", {"quantity": 3}),
            (count, "FAILED", {"quantity": 5}),
            (count, "FAILED", {"quantity": 0}),
            (limited, "PASSED", value("500", psi)),
            (limited, "PASSED", value("2000.5", psi)),
            (limited, "FAILED", value("499.9999", psi)),
            (limited, "FAILED", value("2000.5001", psi)),
            (free, "PASSED", value("-3", hours)),
            (free, "FAILED", value("212.4", hours)),
            (expires, "PASSED", read),
            (expires, "FAILED", read),
            (expires, "FAILED", {}),
            *((pin, None, reason) for pin in (condition, count, limited, free, expires)),
        )
        bad = (
            (condition, "PASSED", {"quantity": 1}),
            (condition, "PASSED", read),
            (count, "PASSED", {}),
            (count, "FAILED", {}),
            (count, "PASSED", {"quantity": 3}),
            (count, "FAILED", {"quantity": 4}),
            (limited, "PASSED", {}),
            (limited, "FAILED", value("500", psi)),
            (limited, "FAILED", value("2000.5", psi)),
            (limited, "PASSED", value("499.9999", psi)),
            (limited, "PASSED", value("600", hours)),
            (limited, "PASSED", value("600", {"measurement_unit": "PSI"})),
            (free, "PASSED", {"quantity": 1}),
            (expires, "PASSED", {}),
            (expires, "FAILED", {"quantity": 1}),
            *((pin, None, {**reason, **read}) for pin in (condition, count, limited, expires)),
        )
        for accepted, rows in ((True, good), (False, bad)):
            for pin, outcome, fields in rows:
                row = {**({"outcome": outcome} if outcome else {}), **fields}
                with self.subTest(position=pin["asset_item_id"], row=row, accepted=accepted):
                    write = lambda pin=pin, row=row: self.check(pin, **row)  # noqa: E731
                    self.takes(write) if accepted else self.refuses(write, MISFIT)
        self.refuses(
            lambda: self.check(condition, outcome="UNABLE_TO_INSPECT"), "check_unable_reason"
        )


class CheckChainTests(AssetCheckDatabaseCase):
    def test_a_correction_keeps_everything_but_the_result(self):
        first = self.check(self.power)
        self.takes(lambda: self.check(self.power, before=first, outcome="FAILED"))
        for wrong in (self.leads, self.pump[1][0], {**self.power, "place_kind": "NAMED"}):
            with self.subTest(wrong=wrong):
                self.refuses(
                    lambda wrong=wrong: self.check(wrong, before=first),
                    "check predecessor scope mismatch",
                )
        self.refuses(
            lambda: self.check(self.power, before=first, actor=self.admin),
            "check predecessor scope mismatch",
        )

    def test_a_correction_follows_a_move_an_end_and_a_retirement(self):
        first = self.check(self.power)
        assets.move_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            place_kind="NAMED",
            place_name="Synthetic boat house",
            **admin_pages.context_ids(self.admin),
        )
        self.takes(lambda: self.check(self.power, before=first, outcome="FAILED"))
        there = {"place_kind": "NAMED", "place_name": "Synthetic boat house"}
        second = self.check(self.power, **there)
        self.takes(lambda: self.check(self.power, before=second, outcome="FAILED", **there))
        self.refuses(
            lambda: self.check(
                self.power, before=second, **{**there, "place_name": "Synthetic Boat House"}
            ),
            "check predecessor scope mismatch",
        )
        self.edited(*self.monitor)
        self.end_checklist()
        self.takes(lambda: self.check(self.power, before=first, outcome="FAILED"))
        battery = self.pump[1][0]
        other = self.check(battery)
        self.retire(self.pump[0])
        self.takes(lambda: self.check(battery, before=other, outcome="FAILED"))

    def test_the_basis_is_an_earlier_check_of_the_same_item(self):
        first = self.check(self.power)
        newer = self.edited(*self.monitor)
        elsewhere = self.check(self.pump[1][0])
        for name, refusal in (
            ("basis_check", "check basis is not an earlier check of this item"),
            ("acknowledges_check", "acknowledged check is not an earlier check of this item"),
        ):
            with self.subTest(name):
                self.takes(lambda name=name: self.check(newer[0], **{name: first}))
                self.refuses(lambda name=name: self.check(newer[1], **{name: first}), refusal)
                self.refuses(lambda name=name: self.check(newer[0], **{name: elsewhere}), refusal)

    def test_only_an_administrator_invalidates(self):
        first = self.check(self.power, outcome="FAILED")

        def invalidate(actor, roles):
            stamp = self.stamp("CHECK_INVALIDATION", actor, roles)
            CheckEvent.objects.create(
                root_check=first,
                selected_check=first,
                event_type="INVALIDATION",
                explanation="Synthetic invalidation",
                **stamp,
            )

        self.takes(lambda: invalidate(self.admin, ["ADMINISTRATOR"]))
        self.refuses(lambda: invalidate(self.crew, ["SUPERVISOR"]), "check event scope mismatch")

    def test_a_check_is_activity_of_its_session(self):
        session = self.start(**self.subject(self.monitor))
        later = timezone.now() + timedelta(hours=5)
        self.check(self.power, at=later, session=session)
        next_day = later + timedelta(hours=5)
        self.refuses(
            lambda: self.check(self.leads, at=next_day, session=session), "resume deadline"
        )

    def test_a_check_waits_for_the_end_of_its_session(self):
        """It must not be saved beside an end that is not committed yet."""
        ended = self.start(**self.subject(self.monitor))
        self.end(ended)
        session = self.start(**self.subject(self.monitor))
        late = lambda: self.check(self.power, session=ended)  # noqa: E731
        self.refuses(late, "check session is not open")
        with transaction.atomic():
            self.end(session)
            self.waits(late)
            self.waits(lambda: self.check(self.power, session=session))
        self.refuses(lambda: self.check(self.power, session=session), "check session is not open")

    def test_a_vehicles_reader_never_sees_it(self):
        check = self.check(self.power)
        self.assertEqual(CheckRecord.objects.count(), 0)
        self.assertEqual(CheckRecord.all_subjects.get().pk, check.pk)


class ProblemTests(AssetCheckDatabaseCase):
    def setUp(self):
        super().setUp()
        self.header_row = self.problem([self.power, self.leads], **self.pin(self.asset_id))

    def verify(self, pin, passed=True, event=None, **fields):
        """A verification with the event that follows from it, if any."""
        with transaction.atomic():
            stamp = self.stamp("CHECK_RECORD")
            check = self.check(
                pin,
                stamp=stamp,
                outcome="PASSED" if passed else "FAILED",
                purpose="VERIFICATION",
                verification_for_deficiency=self.header_row,
                **{"verification_scope_revision": 1, **fields},
            )
            if event:
                after = "CLOSED_VERIFIED" if event == "VERIFICATION_CLOSED" else "IN_PROGRESS"
                self.event(
                    self.header_row,
                    stamp,
                    event,
                    "PENDING_VERIFICATION",
                    after,
                    verification_check=check,
                )
        return check

    def test_a_failed_check_of_the_same_asset_is_evidence(self):
        def support(pin, **fields):
            stamp = self.stamp("CHECK_RECORD")
            check = self.check(pin, stamp=stamp, **fields)
            DeficiencyEvidence.objects.create(
                deficiency=self.header_row, check_record=check, **stamp
            )

        refusal = "evidence check does not support the deficiency"
        self.takes(lambda: support(self.power, outcome="FAILED"))
        self.refuses(lambda: support(self.power), refusal)
        self.refuses(lambda: support(self.pump[1][0], outcome="FAILED"), refusal)

    def test_a_verification_is_for_a_scope_item_of_a_pending_problem(self):
        refusal = "verification check is not for a pending scope item"
        self.refuses(lambda: self.verify(self.power), refusal)
        with transaction.atomic():
            self.correct(self.power)
        self.takes(lambda: self.verify(self.power))
        self.refuses(lambda: self.verify(self.leads), refusal)
        self.refuses(lambda: self.verify(self.pump[1][0]), refusal)
        self.refuses(lambda: self.verify(self.power, verification_scope_revision=2), refusal)
        # EQC-5: the item keeps its identity in a newer version of the checklist.
        newer = self.edited(*self.monitor)
        self.takes(lambda: self.verify(newer[0]))

    def test_every_scope_item_passes_before_the_problem_closes(self):
        with transaction.atomic():
            self.correct(self.power, self.leads)
        self.takes(lambda: self.verify(self.power))
        self.refuses(
            lambda: self.verify(self.power, event="VERIFICATION_CLOSED"),
            "verification closure needs every scope row satisfied",
        )
        self.takes(lambda: self.verify(self.power, passed=False, event="VERIFICATION_FAILED"))
        self.verify(self.power)
        self.takes(lambda: self.verify(self.leads, event="VERIFICATION_CLOSED"))

    def test_an_invalidated_verification_reopens_the_problem(self):
        with transaction.atomic():
            self.correct(self.power)
        check = self.verify(self.power, event="VERIFICATION_CLOSED")

        def reopen(invalidated=True):
            stamp = self.stamp("CHECK_INVALIDATION", self.admin, ["ADMINISTRATOR"])
            if invalidated:
                CheckEvent.objects.create(
                    root_check=check,
                    selected_check=check,
                    event_type="INVALIDATION",
                    explanation="Synthetic invalidation",
                    **stamp,
                )
            self.event(
                self.header_row,
                stamp,
                "VERIFICATION_REOPENED",
                "CLOSED_VERIFIED",
                "OPEN",
                verification_check=check,
                explanation="Synthetic invalidation",
            )

        self.takes(reopen)
        self.refuses(lambda: reopen(invalidated=False), "needs a lost Pass")
