"""What the database itself refuses in Purchasing's tables (SPEC 20.0.0 PUR-4, PAL-1 to PAL-4)."""

from datetime import timedelta
from decimal import Decimal as D

from django.db import DatabaseError, connection, transaction

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_repository import append_receipt
from cya.purchasing import allocations, lists
from cya.purchasing.models import (
    PurchaseAllocation,
    PurchaseAllocationPart,
    PurchasingListValue,
    PurchasingListValueVersion,
)
from cya.purchasing.tests.support import ADDRESS, PurchasingCase


class DatabaseRuleTests(PurchasingCase):
    def receipt(self, command_type=lists.VALUE_CHANGE, organization=None):
        return append_receipt(
            organization=organization or self.org,
            operation_id=new_id(),
            actor_user=self.admin,
            command_type=command_type,
            request_digest="0" * 64,
            response_status=200,
            response_body={"code": "SYNTHETIC"},
            correlation_id=new_id(),
        )

    def said(self, receipt, **changes):
        return {
            "organization_id": self.org.pk,
            "command_id": receipt.pk,
            "actor_user_id": self.admin.pk,
            "recorded_at": receipt.recorded_at,
            **changes,
        }

    def version(self, value_id, command_type=lists.VALUE_CHANGE, said=None, **values):
        """A forged next revision, from a receipt of its own."""
        prior = (
            PurchasingListValueVersion.objects.filter(value_id=value_id)
            .order_by("-revision")
            .first()
        )
        row = {
            "value_id": value_id,
            "revision": prior.revision + 1,
            "event": "CHANGED",
            "active": True,
            "name": prior.name,
            "parent_id": prior.parent_id,
            "address": prior.address,
            **values,
        }
        with transaction.atomic():
            PurchasingListValueVersion.objects.create(
                **row, **self.said(self.receipt(command_type), **(said or {}))
            )

    def refuses(self, message, write, *args, **values):
        with self.assertRaisesRegex(DatabaseError, message), transaction.atomic():
            write(*args, **values)

    def test_rows_are_never_changed_or_deleted(self):
        value = self.add("CATEGORY", "Fuel")
        with transaction.atomic():
            receipt = self.receipt("PURCHASE_ALLOCATION_SET")
            self.allocation(receipt, D(100), D(100))
        for model in (
            PurchasingListValue,
            PurchasingListValueVersion,
            PurchaseAllocation,
            PurchaseAllocationPart,
        ):
            table = model._meta.db_table
            self.assertTrue(model.objects.exists(), table)
            for statement in (
                f"UPDATE `{table}` SET organization_id=organization_id",
                f"DELETE FROM `{table}`",
            ):
                with self.subTest(statement=statement):
                    self.refuses("append-only table", self.execute, statement)
        self.assertEqual(self.values()[value].name, "Fuel")

    @staticmethod
    def execute(statement):
        with connection.cursor() as cursor:
            cursor.execute(statement)

    def test_a_revision_follows_the_last_one_and_its_state(self):
        value = self.add("CATEGORY", "Fuel")
        self.version(value, name="Gas")
        self.refuses("revision mismatch", self.version, value, revision=2)
        self.refuses("revision mismatch", self.version, value, revision=4)
        for event, active, command_type in (
            ("RESTORED", True, lists.VALUE_RESTORE),
            ("RETIRED", True, lists.VALUE_RETIRE),
            ("CHANGED", False, lists.VALUE_CHANGE),
            ("CREATED", True, lists.VALUE_CREATE),
            ("DELETED", False, lists.VALUE_CHANGE),
        ):
            with self.subTest(event=event, active=active):
                self.refuses("purch", self.version, value, command_type, event=event, active=active)
        self.refuses("changes nothing else", self.retired, value, name="Diesel")
        self.retired(value)
        self.refuses("cannot change that way", self.version, value, name="Diesel")
        self.refuses(
            "changes nothing else",
            self.version,
            value,
            lists.VALUE_RESTORE,
            event="RESTORED",
            name="Diesel",
        )

    def retired(self, value_id, **values):
        self.version(value_id, lists.VALUE_RETIRE, event="RETIRED", active=False, **values)

    def test_a_revision_needs_the_receipt_of_its_own_command(self):
        value = self.add("CATEGORY", "Fuel")
        self.refuses("attribution mismatch", self.version, value, lists.VALUE_RETIRE)
        self.refuses("attribution mismatch", self.version, value, "PURCHASE_ALLOCATION_SET")
        for said in (
            {"actor_user_id": self.crew.pk},
            {"recorded_at": self.now - timedelta(days=1)},
        ):
            with self.subTest(said=said):
                self.refuses("attribution mismatch", self.version, value, said=said)

    def test_a_value_stands_under_one_in_use_in_its_own_list(self):
        project, category = self.add("PROJECT", "Grant"), self.add("CATEGORY", "Fuel")
        under = self.add("PROJECT", "Year 1", project)
        for parent in (category, project):
            with self.subTest(parent=parent):
                self.refuses("of its own list", self.version, project, parent_id=parent)
        self.refuses("under this one are in use", self.retired, project)
        self.retire(under)
        self.retire(project)
        other = self.add("PROJECT", "Year 2")
        self.refuses("stands under one in use", self.version, other, parent_id=project)
        self.refuses(
            "stands under one in use",
            self.version,
            under,
            lists.VALUE_RESTORE,
            event="RESTORED",
        )

    def test_only_a_purchasing_location_has_an_address(self):
        category, place = self.add("CATEGORY", "Fuel"), self.add("LOCATION", "Station 2")
        self.refuses("only a purchasing location", self.version, category, address=ADDRESS)
        for address in ("", "  "):
            self.refuses("only a purchasing location", self.version, place, address=address)
        self.refuses(
            "only a purchasing location", self.version, category, storage_location_id=new_id()
        )

    def allocation(self, receipt, total, *shares, count=None, basis="PERCENT", **values):
        row = PurchaseAllocation.objects.create(
            basis=basis, total=total, part_count=count or len(shares), **self.said(receipt)
        )
        for ordinal, share in enumerate(shares, start=1):
            PurchaseAllocationPart.objects.create(
                organization_id=self.org.pk,
                allocation=row,
                ordinal=ordinal,
                share=share,
                **values,
            )
        return row

    def forged(self, *args, command_type="PURCHASE_ALLOCATION_SET", **values):
        return self.allocation(self.receipt(command_type), *args, **values)

    def test_the_parts_of_an_allocation_add_up_to_its_total(self):
        with transaction.atomic():
            self.forged(D(100), D(60), D(40))
            self.forged(D("8.50"), D("8.50"), basis="AMOUNT")
        self.refuses("do not add up", self.forged, D(100), D(60), D("40.01"))
        self.refuses("do not add up", self.forged, D(100), D(60), D(30))
        self.refuses("do not add up", self.forged, D("8.50"), D("8.49"), basis="AMOUNT")
        self.refuses(
            "the parts it was written with",
            self.forged,
            D(60),
            D(60),
            D(40),
            count=1,
            basis="AMOUNT",
        )
        for total, shares, basis in (
            (D(90), (D(90),), "PERCENT"),
            (D(0), (D(0),), "AMOUNT"),
            (D(100), (D(110), D(-10)), "PERCENT"),
            (D(100), (D(100),), "HALF"),
        ):
            with self.subTest(total=total, shares=shares, basis=basis):
                self.refuses("purch", self.forged, total, *shares, basis=basis)
        self.refuses(
            "attribution mismatch",
            self.forged,
            D(100),
            D(100),
            command_type="INVENTORY_RECEIPT_POST",
        )

    def test_parts_are_written_in_order_and_none_is_added_later(self):
        with transaction.atomic():
            row = self.forged(D(100), D(60), D(40))
        part = {"organization_id": self.org.pk, "allocation": row, "share": D(1)}
        create = PurchaseAllocationPart.objects.create
        self.refuses("the parts it was written with", create, ordinal=3, **part)

        def skipping():
            row = PurchaseAllocation.objects.create(
                basis="PERCENT",
                total=D(100),
                part_count=2,
                **self.said(self.receipt("PURCHASE_ALLOCATION_SET")),
            )
            create(**{**part, "allocation": row}, ordinal=2)

        self.refuses("written in order", skipping)

    def test_a_part_names_values_of_the_right_list_with_their_names(self):
        category = self.add("CATEGORY", "Fuel")
        with transaction.atomic():
            self.forged(D(100), D(100), category_id=category, category_name="Fuel")
        self.refuses(
            "another list", self.forged, D(100), D(100), project_id=category, project_name="Fuel"
        )
        self.refuses("purch_part_category", self.forged, D(100), D(100), category_id=category)
        self.refuses("purch_part_category", self.forged, D(100), D(100), category_name="Fuel")

    def test_a_row_and_what_it_names_are_of_one_agency(self):
        category = self.add("CATEGORY", "Fuel")
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")

        def foreign_version():
            receipt = self.receipt(organization=self.org)
            PurchasingListValueVersion.objects.create(
                value_id=category,
                revision=1,
                event="CREATED",
                active=True,
                name="Fuel",
                **self.said(receipt, organization_id=other.pk),
            )

        self.refuses("purch", foreign_version)
        with transaction.atomic():
            row = self.forged(D(100), D(100))
        self.refuses(
            "purch",
            PurchaseAllocationPart.objects.create,
            organization_id=other.pk,
            allocation=row,
            ordinal=1,
            share=D(100),
        )
        self.assertEqual(allocations.load(str(other.pk), [str(row.pk)]), {})
