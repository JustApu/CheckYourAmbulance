"""Agency receipt types (SPEC 10.8 MOV-1, 10.5 IAZ-2, AC-50 item 8; issue #668)."""

import importlib
from io import StringIO
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.apps import apps
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.utils import timezone

from cya.accounts.models import Organization
from cya.checklists.tests.support import ids
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import receipt_types, receiving
from cya.inventory.models import (
    InventoryReceipt,
    InventoryReceiptEvent,
    ReceiptType,
    ReceiptTypeEvent,
)
from cya.inventory.receipt_type_views import receipt_type_list
from cya.inventory.receiving_views import receipt_detail, receipt_list, receipt_new
from cya.inventory.tests.test_receiving import ReceivingCase
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.tests.test_cross_organization_isolation import other_agency

SEEDED = [
    ("PURCHASE", "Purchase", 10, True),
    ("DONATION", "Donation", 20, True),
    ("OTHER", "Other", 30, True),
]
TYPES_MIGRATION = importlib.import_module("cya.inventory.migrations.0026_receipt_types")
RULES_MIGRATION = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
RECEIPT_RULES = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")
# The audit target list and guard as accountable property (#611) left them.
PROPERTY_RULES = importlib.import_module("cya.inventory.migrations.0025_property_rules")


def seeded(organization_id):
    return list(
        ReceiptType.objects.filter(organization_id=organization_id)
        .order_by("sort_order", "name")
        .values_list("seed_key", "name", "sort_order", "active")
    )


class ReceiptTypeCase(ReceivingCase):
    """ReceivingCase seeds the agency's types; ``type_ids`` maps seed keys to their ids."""

    def create_type(self, name, actor=None, **extra):
        return self.invoke(
            receipt_types.create_receipt_type, actor, values={"name": name, **extra}
        ).body["receipt_type_id"]

    def type_row(self, receipt_type_id):
        return ReceiptType.objects.get(pk=receipt_type_id)

    def set_active(self, receipt_type_id, active, actor=None):
        return self.invoke(
            receipt_types.set_receipt_type_active,
            actor,
            receipt_type_id=receipt_type_id,
            revision=self.type_row(receipt_type_id).revision,
            active=active,
        )

    def rename(self, receipt_type_id, name, sort_order=None, actor=None):
        row = self.type_row(receipt_type_id)
        return self.invoke(
            receipt_types.update_receipt_type,
            actor,
            receipt_type_id=receipt_type_id,
            revision=row.revision,
            values={
                "name": name,
                "sort_order": row.sort_order if sort_order is None else sort_order,
            },
        )

    def foreign_type(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        receipt_types.ensure_default_receipt_types(other.pk)
        return other, ReceiptType.objects.get(organization=other, seed_key="DONATION")

    def foreign_added_type(self, name):
        """A type another agency added with its own create command (the database refuses a
        raw insert); catalog access and the selected agency's modules are not what these tests
        are about, so both checks are skipped."""
        other, user = other_agency()
        with (
            test_agency_modules({INVENTORY}, agency_id=str(other.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(receipt_types, "_require_catalog"),
        ):
            body = receipt_types.create_receipt_type(
                values={"name": name},
                organization_id=str(other.pk),
                actor_id=str(user.pk),
                **ids(),
            ).body
        return other, self.type_row(body["receipt_type_id"])


class ReceiptTypeSeedTests(ReceiptTypeCase):
    def test_every_agency_starts_with_purchase_donation_and_other_once(self):
        self.assertEqual(seeded(self.org.pk), SEEDED)
        self.assertEqual(receipt_types.ensure_default_receipt_types(self.org.pk), 0)
        self.assertEqual(ReceiptType.objects.filter(organization=self.org).count(), 3)
        # Seeding writes no history: the types come with the agency.
        self.assertFalse(ReceiptTypeEvent.objects.exists())

    def test_seeding_again_neither_duplicates_nor_overwrites(self):
        self.rename(self.type_ids["PURCHASE"], "Bought", 50)
        self.set_active(self.type_ids["OTHER"], False)
        self.create_type("Grant")
        self.assertEqual(receipt_types.ensure_default_receipt_types(self.org.pk), 0)
        purchase = self.type_row(self.type_ids["PURCHASE"])
        self.assertEqual((purchase.name, purchase.sort_order), ("Bought", 50))
        self.assertFalse(self.type_row(self.type_ids["OTHER"]).active)
        self.assertEqual(ReceiptType.objects.filter(organization=self.org).count(), 4)

    def test_seeding_one_agency_never_touches_another(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.assertEqual(receipt_types.ensure_default_receipt_types(other.pk), 3)
        self.assertEqual(seeded(other.pk), SEEDED)
        self.assertEqual(seeded(self.org.pk), SEEDED)

    def test_the_migration_seeds_by_key_and_keeps_its_own_copy(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.rename(self.type_ids["DONATION"], "Gift")
        editor = SimpleNamespace(connection=connection)
        TYPES_MIGRATION.seed_receipt_types(apps, editor)
        TYPES_MIGRATION.seed_receipt_types(apps, editor)  # a second run changes nothing
        self.assertEqual(seeded(other.pk), SEEDED)
        self.assertEqual(self.type_row(self.type_ids["DONATION"]).name, "Gift")
        self.assertEqual(ReceiptType.objects.count(), 6)
        self.assertEqual(
            [(key, name, order) for key, name, _name_key, order in TYPES_MIGRATION.SEEDS],
            [(key, name, order) for key, name, order, _active in SEEDED],
        )


class CreateOrganizationReceiptTypeTests(TransactionTestCase):
    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_create_organization_starts_with_the_seeded_types(self):
        call_command(
            "create_organization", name="Sample Agency", time_zone="UTC", stdout=StringIO()
        )
        organization = Organization.objects.get()
        self.assertEqual(seeded(organization.pk), SEEDED)
        call_command(
            "create_organization", name="Sample Agency", time_zone="UTC", stdout=StringIO()
        )
        self.assertEqual(ReceiptType.objects.count(), 3)


class ReceiptTypeMigrationTextTests(SimpleTestCase):
    """0027 rewrites 0023's receipt triggers for the new column, and 0025_property_rules's audit
    target list and guard for the new target; reversing restores both exactly."""

    def test_the_rewritten_triggers_read_the_new_column(self):
        for sql in (
            RULES_MIGRATION.RECEIPT_INSERT_TRIGGER,
            RULES_MIGRATION.RECEIPT_UPDATE_TRIGGER,
            RULES_MIGRATION.RECEIPT_EVENT_TRIGGER,
        ):
            with self.subTest(sql=sql[:40]):
                self.assertIn("receipt_type_id", sql)
                self.assertNotIn("h.receipt_type,", sql)
                self.assertNotIn("OLD.receipt_type)", sql)
                self.assertIn(sql, RULES_MIGRATION.SQL)

    def test_reversing_restores_the_receipt_triggers_of_0023_exactly(self):
        for name, sql in TYPES_MIGRATION.OLD_TRIGGER_SQL.items():
            with self.subTest(name=name):
                self.assertIn(sql, RECEIPT_RULES.SQL)

    def test_the_audit_target_keeps_property_and_adds_receipt_types(self):
        for name in ("AUDIT_TARGET_CHECK", "CREATE_AUDIT_TARGET_GUARD"):
            sql = getattr(RULES_MIGRATION, name)
            with self.subTest(name=name):
                self.assertEqual(sql.count("'PROPERTY_ASSET'"), 1)
                self.assertEqual(sql.count("'RECEIPT_TYPE'"), 1)
                self.assertEqual(sql.count("'INVENTORY_RECEIPT'"), 1)
        self.assertEqual(
            RULES_MIGRATION.AUDIT_TARGET_CHECK.replace(",'RECEIPT_TYPE'", ""),
            PROPERTY_RULES.AUDIT_TARGET_CHECK,
        )
        # Reversing puts back 0025_property_rules's list and guard, not 0023's.
        self.assertIn(PROPERTY_RULES.CREATE_AUDIT_TARGET_GUARD, RULES_MIGRATION.AUDIT_REVERSE_SQL)
        self.assertIn(
            f"CHECK ({PROPERTY_RULES.AUDIT_TARGET_CHECK})",
            "".join(RULES_MIGRATION.AUDIT_REVERSE_SQL),
        )
        self.assertNotIn(RECEIPT_RULES.CREATE_AUDIT_TARGET_GUARD, RULES_MIGRATION.AUDIT_REVERSE_SQL)

    def test_the_insert_trigger_admits_exactly_the_seeding_defaults(self):
        # Seeding (receipt_types) and the frozen copy the 0024 seeding and 0025 trigger use agree.
        self.assertEqual(
            [
                (key, name, receipt_types.name_key(name), order)
                for key, name, order in receipt_types.DEFAULT_RECEIPT_TYPES
            ],
            list(TYPES_MIGRATION.SEEDS),
        )
        trigger = RULES_MIGRATION.TYPE_INSERT_TRIGGER
        self.assertIn(trigger, RULES_MIGRATION.SQL)
        for key, name, name_key, order in TYPES_MIGRATION.SEEDS:
            with self.subTest(key=key):
                self.assertIn(
                    f"(BINARY NEW.seed_key = BINARY '{key}' AND BINARY NEW.name = BINARY '{name}'"
                    f" AND BINARY NEW.name_key = BINARY '{name_key}'"
                    f" AND NEW.sort_order = {order})",
                    trigger,
                )


class ReceiptTypeCommandTests(ReceiptTypeCase):
    def test_each_change_appends_one_event_and_one_audit(self):
        type_id = self.create_type("Transfer in")
        row = self.type_row(type_id)
        # Without an order a new type goes after the last one.
        self.assertEqual(
            (row.name, row.sort_order, row.active, row.seed_key), ("Transfer in", 40, True, None)
        )
        self.rename(type_id, "Transfer from another agency", 5)
        self.set_active(type_id, False)
        self.set_active(type_id, True)

        events = list(ReceiptTypeEvent.objects.filter(receipt_type_id=type_id).order_by("sequence"))
        self.assertEqual(
            [(event.sequence, event.event_type) for event in events],
            [(1, "CREATED"), (2, "UPDATED"), (3, "DEACTIVATED"), (4, "REACTIVATED")],
        )
        self.assertEqual(
            events[1].snapshot,
            {
                "name": "Transfer from another agency",
                "sort_order": 5,
                "active": True,
                "revision": 2,
            },
        )
        commands = CommandReceipt.objects.filter(command_type__startswith="RECEIPT_TYPE_")
        self.assertEqual(commands.count(), 4)
        for command in commands:
            with self.subTest(command=command.command_type):
                self.assertEqual(ReceiptTypeEvent.objects.filter(command=command).count(), 1)
                audit = AuditEvent.objects.get(command=command, outcome="SUCCEEDED")
                self.assertEqual(
                    (audit.target_type, str(audit.target_id)), ("RECEIPT_TYPE", type_id)
                )
        update = AuditEvent.objects.get(action="RECEIPT_TYPE_UPDATE", outcome="SUCCEEDED")
        self.assertEqual(update.prior_snapshot["values"]["name"], "Transfer in")
        self.assertEqual(update.new_snapshot["values"]["sort_order"], 5)

    def test_a_seeded_type_is_renamed_reordered_and_deactivated_but_stays_seeded(self):
        purchase = self.type_ids["PURCHASE"]
        self.rename(purchase, "Bought", 99)
        self.set_active(purchase, False)
        row = self.type_row(purchase)
        self.assertEqual(
            (row.name, row.sort_order, row.active, row.seed_key, row.revision),
            ("Bought", 99, False, "PURCHASE", 3),
        )
        self.assertEqual(
            [event.event_type for event in row.events.order_by("sequence")],
            ["UPDATED", "DEACTIVATED"],
        )

    def test_managing_types_needs_catalog_at_the_agency_root(self):
        # Manage stock alone (here at a location, as a receiver has it) is not enough.
        self.allow("manage_stock", self.shelf)
        purchase = self.type_ids["PURCHASE"]
        for command, kwargs in (
            (receipt_types.create_receipt_type, {"values": {"name": "Grant"}}),
            (
                receipt_types.update_receipt_type,
                {
                    "receipt_type_id": purchase,
                    "revision": 1,
                    "values": {"name": "X", "sort_order": 1},
                },
            ),
            (
                receipt_types.set_receipt_type_active,
                {"receipt_type_id": purchase, "revision": 1, "active": False},
            ),
        ):
            with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                self.invoke(command, self.supervisor, **kwargs)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="RECEIPT_TYPE_CREATE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertFalse(ReceiptTypeEvent.objects.exists())
        self.assertEqual(self.type_row(purchase).revision, 1)
        self.allow("catalog")
        self.create_type("Grant", actor=self.supervisor)
        self.set_active(purchase, False, actor=self.supervisor)

    def test_invalid_input_is_refused_with_a_reason(self):
        for values, reason in (
            ({"name": " "}, "INVALID_RECEIPT_TYPE_NAME"),
            ({"name": "x" * 101}, "INVALID_RECEIPT_TYPE_NAME"),
            ({"name": "Bad\x00name"}, "INVALID_RECEIPT_TYPE_NAME"),
            ({"name": 7}, "INVALID_RECEIPT_TYPE_NAME"),
            ({"name": "PURCHASE"}, "RECEIPT_TYPE_NAME_EXISTS"),
            ({"name": "  purchase "}, "RECEIPT_TYPE_NAME_EXISTS"),
            ({"name": "Grant", "colour": "red"}, "INVALID_RECEIPT_TYPE"),
            ({"sort_order": 1}, "INVALID_RECEIPT_TYPE"),
            ({"name": "Grant", "sort_order": -1}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
            ({"name": "Grant", "sort_order": 1000001}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
            ({"name": "Grant", "sort_order": "first"}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
            ({"name": "Grant", "sort_order": True}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
            ({"name": "Grant", "sort_order": 1.5}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
        ):
            with self.subTest(values=values):
                self.assertEqual(
                    self.refusal(receipt_types.create_receipt_type, values=values), reason
                )
        self.assertEqual(
            self.refusal(receipt_types.create_receipt_type, values=["Grant"]),
            "INVALID_RECEIPT_TYPE",
        )
        purchase = self.type_ids["PURCHASE"]
        for kwargs, reason in (
            ({"revision": 1, "values": {"name": "Bought"}}, "INVALID_RECEIPT_TYPE_SORT_ORDER"),
            (
                {"revision": 1, "values": {"name": "Bought", "sort_order": ""}},
                "INVALID_RECEIPT_TYPE_SORT_ORDER",
            ),
            (
                {"revision": 0, "values": {"name": "Bought", "sort_order": 1}},
                "INVALID_REVISION",
            ),
            (
                {"revision": 1, "values": {"name": "donation", "sort_order": 1}},
                "RECEIPT_TYPE_NAME_EXISTS",
            ),
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(
                    self.refusal(
                        receipt_types.update_receipt_type, receipt_type_id=purchase, **kwargs
                    ),
                    reason,
                )
        self.assertEqual(
            self.refusal(
                receipt_types.set_receipt_type_active,
                receipt_type_id=purchase,
                revision=1,
                active="no",
            ),
            "INVALID_ACTIVE_STATE",
        )
        self.assertEqual(seeded(self.org.pk), SEEDED)
        self.assertFalse(ReceiptTypeEvent.objects.exists())

    def test_a_sort_order_may_be_given_as_text_and_a_name_is_tidied(self):
        type_id = self.create_type("  Grant   in   kind ", sort_order=" 15 ")
        row = self.type_row(type_id)
        self.assertEqual(
            (row.name, row.name_key, row.sort_order), ("Grant in kind", "grant in kind", 15)
        )

    def test_stale_revisions_and_empty_changes_are_refused(self):
        purchase = self.type_ids["PURCHASE"]
        self.rename(purchase, "Bought")
        self.assertEqual(
            self.refusal(
                receipt_types.update_receipt_type,
                receipt_type_id=purchase,
                revision=1,
                values={"name": "Again", "sort_order": 10},
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                receipt_types.update_receipt_type,
                receipt_type_id=purchase,
                revision=2,
                values={"name": "Bought", "sort_order": 10},
            ),
            "NO_CHANGE",
        )
        self.assertEqual(
            self.refusal(
                receipt_types.set_receipt_type_active,
                receipt_type_id=purchase,
                revision=1,
                active=False,
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                receipt_types.set_receipt_type_active,
                receipt_type_id=purchase,
                revision=2,
                active=True,
            ),
            "NO_CHANGE",
        )
        self.assertEqual(ReceiptTypeEvent.objects.count(), 1)

    def test_another_agencys_type_is_not_found_and_names_are_per_agency(self):
        _other, foreign = self.foreign_type()
        for command, kwargs in (
            (
                receipt_types.update_receipt_type,
                {"values": {"name": "Taken", "sort_order": 1}},
            ),
            (receipt_types.set_receipt_type_active, {"active": False}),
        ):
            with self.subTest(command=command.__name__):
                self.assertEqual(
                    self.refusal(command, receipt_type_id=str(foreign.pk), revision=1, **kwargs),
                    "RECEIPT_TYPE_NOT_FOUND",
                )
        foreign.refresh_from_db()
        self.assertEqual((foreign.name, foreign.active), ("Donation", True))
        # The other agency's Donation does not keep this agency from naming a type Donation.
        self.rename(self.type_ids["DONATION"], "Gift")
        self.create_type("Donation")
        self.assertEqual(ReceiptType.objects.filter(name_key="donation").count(), 2)

    def test_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()):
            with self.assertRaises(CommandDenied):
                receipt_types.create_receipt_type(
                    values={"name": "Grant"}, **self.context(self.admin)
                )
        self.assertEqual(ReceiptType.objects.filter(organization=self.org).count(), 3)


class ReceiptTypeDatabaseTests(ReceiptTypeCase):
    def execute_refused(self, sql, params, message=None):
        if message is None:
            context = self.assertRaises(DatabaseError)
        else:
            context = self.assertRaisesRegex(DatabaseError, message)
        with context, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def test_types_are_never_deleted_and_keep_their_agency_and_seed(self):
        purchase = self.type_ids["PURCHASE"]
        other, _foreign = self.foreign_type()
        for sql, params, message in (
            ("DELETE FROM receipt_type WHERE id=%s", [purchase], "never deleted"),
            ("UPDATE receipt_type SET seed_key=NULL WHERE id=%s", [purchase], "identity is fixed"),
            (
                "UPDATE receipt_type SET seed_key='purchase' WHERE id=%s",
                [purchase],
                "identity is fixed",
            ),
            (
                "UPDATE receipt_type SET seed_key='OTHER' WHERE id=%s",
                [purchase],
                "identity is fixed|receipt_type_seed|Duplicate",
            ),
            (
                "UPDATE receipt_type SET organization_id=%s WHERE id=%s",
                [str(other.pk), purchase],
                None,
            ),
        ):
            with self.subTest(sql=sql[:40]):
                self.execute_refused(sql, params, message)
        self.assertEqual(self.type_row(purchase).seed_key, "PURCHASE")

    INSERT = (
        "INSERT INTO receipt_type (id, organization_id, name, name_key, sort_order, active, "
        "seed_key, revision) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    )

    def raw_type(self, organization_id, **overrides):
        """Parameters for INSERT: an agency-added type "Grant" unless overridden."""
        row = {
            "id": str(uuid4()),
            "name": "Grant",
            "name_key": "grant",
            "sort_order": 40,
            "active": True,
            "seed_key": None,
            "revision": 1,
            **overrides,
        }
        return [
            row["id"],
            str(organization_id),
            row["name"],
            row["name_key"],
            row["sort_order"],
            row["active"],
            row["seed_key"],
            row["revision"],
        ]

    def insert_raw(self, params):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(self.INSERT, params)

    def test_an_added_type_is_inserted_only_by_its_create_command(self):
        refused = "needs its create command"
        self.execute_refused(self.INSERT, self.raw_type(self.org.pk), refused)
        # A receipt of another command type naming the id does not stand in: the seeded
        # Purchase, renamed, has only an update receipt (the trigger refuses before the key).
        purchase = self.type_ids["PURCHASE"]
        self.rename(purchase, "Bought")
        self.execute_refused(self.INSERT, self.raw_type(self.org.pk, id=purchase), refused)

        # A create command whose row insert, event and audit (whose guard needs the row) are
        # withheld leaves its receipt.
        with (
            mock.patch.object(receipt_types, "_write_event"),
            mock.patch.object(ReceiptType, "save"),
            mock.patch("cya.core.audit_commands.append_audit"),
        ):
            type_id = self.create_type("Grant")
        self.assertFalse(ReceiptType.objects.filter(pk=type_id).exists())
        other, _foreign = self.foreign_type()
        for label, params in (
            ("another id", self.raw_type(self.org.pk)),
            ("another agency", self.raw_type(other.pk, id=type_id)),
            ("a later revision", self.raw_type(self.org.pk, id=type_id, revision=2)),
            ("inactive", self.raw_type(self.org.pk, id=type_id, active=False)),
        ):
            with self.subTest(label):
                self.execute_refused(self.INSERT, params, refused)
        self.insert_raw(self.raw_type(self.org.pk, id=type_id))
        self.assertEqual(self.type_row(type_id).name, "Grant")

        # The command itself still adds a type.
        added = self.create_type("Transfer in")
        self.assertEqual(self.type_row(added).revision, 1)
        self.assertEqual(ReceiptTypeEvent.objects.filter(receipt_type_id=added).count(), 1)

    def test_a_seeded_type_is_inserted_only_as_its_default(self):
        fresh = Organization.objects.create(name="Fresh Agency", station_zone="UTC")
        purchase = {"seed_key": "PURCHASE", "name": "Purchase", "name_key": "purchase"}
        purchase["sort_order"] = 10
        for label, overrides in (
            ("another name", {**purchase, "name": "Bought", "name_key": "bought"}),
            ("another case", {**purchase, "name": "PURCHASE"}),
            ("another name key", {**purchase, "name_key": "bought"}),
            ("another sort order", {**purchase, "sort_order": 11}),
            ("inactive", {**purchase, "active": False}),
            ("a later revision", {**purchase, "revision": 2}),
            ("another key's default", {**purchase, "seed_key": "DONATION"}),
            ("an unknown key", {**purchase, "seed_key": "LOAN"}),
            ("a lowercase key", {**purchase, "seed_key": "purchase"}),
        ):
            with self.subTest(label):
                self.execute_refused(
                    self.INSERT,
                    self.raw_type(fresh.pk, **overrides),
                    "must be its default",
                )
        self.assertFalse(ReceiptType.objects.filter(organization=fresh).exists())
        # The exact default goes in once; a second copy fails the unique key.
        self.insert_raw(self.raw_type(fresh.pk, **purchase))
        with self.assertRaisesRegex(DatabaseError, "receipt_type_seed|Duplicate"):
            self.insert_raw(self.raw_type(fresh.pk, **purchase))
        # Seeding fills in the rest, and a fresh agency is seeded whole.
        self.assertEqual(receipt_types.ensure_default_receipt_types(fresh.pk), 2)
        self.assertEqual(seeded(fresh.pk), SEEDED)
        newer = Organization.objects.create(name="Newer Agency", station_zone="UTC")
        self.assertEqual(receipt_types.ensure_default_receipt_types(newer.pk), 3)
        self.assertEqual(seeded(newer.pk), SEEDED)

    def test_events_are_append_only_and_bound_to_their_command(self):
        type_id = self.create_type("Grant")
        [created] = ReceiptTypeEvent.objects.filter(receipt_type_id=type_id)
        for sql in (
            "UPDATE receipt_type_event SET snapshot='{}' WHERE receipt_type_id=%s",
            "UPDATE receipt_type_event SET sequence=9 WHERE receipt_type_id=%s",
            "DELETE FROM receipt_type_event WHERE receipt_type_id=%s",
        ):
            with self.subTest(sql=sql[:40]):
                self.execute_refused(sql, [type_id], "append-only")

        command = self.withheld_rename(type_id, "Grant in kind")
        row = self.type_row(type_id)
        self.assertEqual((row.name, row.revision), ("Grant", 1))
        renamed = {**receipt_types.snapshot(row), "name": "Grant in kind", "revision": 2}

        def insert(
            event_type="UPDATED", sequence=2, target=type_id, source=command, snapshot=renamed
        ):
            self.insert_event(event_type, sequence, target, source, snapshot)

        for label, kwargs, message in (
            ("wrong event type", {"event_type": "DEACTIVATED"}, "attribution mismatch"),
            (
                "another type",
                {"target": self.type_ids["OTHER"], "sequence": 1},
                "attribution mismatch",
            ),
            ("another command", {"source": created.command}, "attribution mismatch"),
            ("sequence gap", {"sequence": 3}, "sequence mismatch"),
            ("CREATED again", {"event_type": "CREATED"}, "attribution mismatch"),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, message):
                insert(**kwargs)
        insert()
        # The row takes that event's snapshot (as the command would have), and then the same
        # command cannot write a second event: it passes the trigger and fails the unique key.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE receipt_type SET name='Grant in kind', name_key='grant in kind', "
                "revision=2 WHERE id=%s",
                [type_id],
            )
        with self.assertRaisesRegex(DatabaseError, "receipt_type_evt_command|Duplicate"):
            insert(sequence=3, snapshot={**renamed, "revision": 3})
        self.assertEqual(ReceiptTypeEvent.objects.filter(receipt_type_id=type_id).count(), 2)

    def withheld_rename(self, receipt_type_id, name):
        """Run a rename with its event and row write withheld; returns its command receipt."""
        known = set(CommandReceipt.objects.values_list("pk", flat=True))
        with (
            mock.patch.object(receipt_types, "_write_event"),
            mock.patch.object(ReceiptType, "save"),
        ):
            self.rename(receipt_type_id, name)
        return CommandReceipt.objects.exclude(pk__in=known).get(command_type="RECEIPT_TYPE_UPDATE")

    def insert_event(self, event_type, sequence, target, source, snapshot):
        with transaction.atomic():
            ReceiptTypeEvent.objects.create(
                organization=self.org,
                receipt_type_id=target,
                command=source,
                actor_user=self.admin,
                actor_roles_at_time=[],
                sequence=sequence,
                event_type=event_type,
                snapshot=snapshot,
                recorded_at=source.recorded_at,
            )

    def test_a_type_changes_only_to_its_latest_events_snapshot(self):
        purchase = self.type_ids["PURCHASE"]
        raw = (
            "UPDATE receipt_type SET name='Bought', name_key='bought' WHERE id=%s",
            "UPDATE receipt_type SET name='PURCHASE' WHERE id=%s",  # a change of case only
            "UPDATE receipt_type SET name_key='bought' WHERE id=%s",
            "UPDATE receipt_type SET sort_order=99 WHERE id=%s",
            "UPDATE receipt_type SET active=0 WHERE id=%s",
            "UPDATE receipt_type SET revision=revision+1 WHERE id=%s",
            "UPDATE receipt_type SET sort_order=99, revision=revision+1 WHERE id=%s",
            "UPDATE receipt_type SET active=0, revision=revision+1 WHERE id=%s",
        )
        for sql in raw:
            with self.subTest(sql=sql[24:70]):
                self.execute_refused(sql, [purchase], "needs its event")
        row = self.type_row(purchase)
        self.assertEqual(
            (row.name, row.name_key, row.sort_order, row.active, row.revision),
            ("Purchase", "purchase", 10, True, 1),
        )

        # The commands still change it, one event each, and the row is its latest snapshot.
        self.rename(purchase, "Bought", 15)
        self.set_active(purchase, False)
        row = self.type_row(purchase)
        events = list(row.events.order_by("sequence"))
        self.assertEqual(
            [(e.sequence, e.event_type, e.snapshot["revision"]) for e in events],
            [(1, "UPDATED", 2), (2, "DEACTIVATED", 3)],
        )
        self.assertEqual(receipt_types.snapshot(row), events[-1].snapshot)
        # An earlier event cannot be replayed, and the latest one is spent.
        for sql in (
            "UPDATE receipt_type SET active=1, revision=2 WHERE id=%s",
            "UPDATE receipt_type SET active=1, revision=revision+1 WHERE id=%s",
            "UPDATE receipt_type SET name='Purchase', name_key='purchase', revision=4 WHERE id=%s",
        ):
            with self.subTest(sql=sql[24:70]):
                self.execute_refused(sql, [purchase], "needs its event")
        self.assertEqual(self.type_row(purchase).revision, 3)

    def test_a_forged_event_binds_the_row_to_its_snapshot(self):
        type_id = self.create_type("Grant")
        command = self.withheld_rename(type_id, "Grant in kind")
        live = receipt_types.snapshot(self.type_row(type_id))
        renamed = {**live, "name": "Grant in kind", "revision": 2}
        without_active = {key: value for key, value in renamed.items() if key != "active"}
        for label, snapshot in (
            ("the live revision", {**renamed, "revision": 1}),
            ("a skipped revision", {**renamed, "revision": 3}),
            ("revision as text", {**renamed, "revision": "2"}),
            ("an update that deactivates", {**renamed, "active": False}),
            ("active as a number", {**renamed, "active": 1}),
            ("name not text", {**renamed, "name": 5}),
            ("sort order as text", {**renamed, "sort_order": "40"}),
            ("a missing field", without_active),
            ("an extra field", {**renamed, "seed_key": None}),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "snapshot mismatch"):
                self.insert_event("UPDATED", 2, type_id, command, snapshot)
        self.insert_event("UPDATED", 2, type_id, command, renamed)
        # The row may take that snapshot and nothing else: not another name, order or state.
        for sql in (
            "UPDATE receipt_type SET name='Grant in cash', name_key='grant in cash', "
            "revision=2 WHERE id=%s",
            "UPDATE receipt_type SET name='Grant in kind', name_key='grant in kind', "
            "sort_order=1, revision=2 WHERE id=%s",
            "UPDATE receipt_type SET name='Grant in kind', name_key='grant in kind', "
            "active=0, revision=2 WHERE id=%s",
            "UPDATE receipt_type SET name='Grant in kind', name_key='grant in kind', "
            "revision=3 WHERE id=%s",
            "UPDATE receipt_type SET name='Grant in kind', name_key='grant in kind' WHERE id=%s",
        ):
            with self.subTest(sql=sql[24:90]):
                self.execute_refused(sql, [type_id], "needs its event")
        self.assertEqual(self.type_row(type_id).name, "Grant")

        # While the row has not taken that event, the type's next event is refused.
        second = self.withheld_rename(type_id, "Grant in cash")
        with self.assertRaisesRegex(DatabaseError, "never took"):
            self.insert_event(
                "UPDATED", 3, type_id, second, {**live, "name": "Grant in cash", "revision": 2}
            )
        self.assertEqual(ReceiptTypeEvent.objects.filter(receipt_type_id=type_id).count(), 2)

    def test_a_created_event_is_the_row_as_inserted(self):
        with mock.patch.object(receipt_types, "_write_event"):
            type_id = self.create_type("Grant", sort_order=40)
        command = CommandReceipt.objects.get(command_type="RECEIPT_TYPE_CREATE")
        live = receipt_types.snapshot(self.type_row(type_id))
        self.assertEqual(live, {"name": "Grant", "sort_order": 40, "active": True, "revision": 1})
        for label, snapshot in (
            ("another name", {**live, "name": "Gift"}),
            ("another case", {**live, "name": "GRANT"}),
            ("another sort order", {**live, "sort_order": 41}),
            ("inactive", {**live, "active": False}),
            ("the next revision", {**live, "revision": 2}),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "snapshot mismatch"):
                self.insert_event("CREATED", 1, type_id, command, snapshot)
        self.insert_event("CREATED", 1, type_id, command, live)
        self.assertEqual(ReceiptTypeEvent.objects.filter(receipt_type_id=type_id).count(), 1)

    def test_a_seeded_types_first_change_is_event_one_at_revision_two(self):
        donation = self.type_ids["DONATION"]
        self.assertFalse(ReceiptTypeEvent.objects.filter(receipt_type_id=donation).exists())
        self.rename(donation, "Gift")
        [event] = ReceiptTypeEvent.objects.filter(receipt_type_id=donation)
        self.assertEqual((event.sequence, event.event_type), (1, "UPDATED"))
        self.assertEqual(
            event.snapshot, {"name": "Gift", "sort_order": 20, "active": True, "revision": 2}
        )
        self.set_active(donation, False)
        self.set_active(donation, True)
        row = self.type_row(donation)
        events = list(row.events.order_by("sequence"))
        self.assertEqual(
            [
                (e.sequence, e.event_type, e.snapshot["revision"], e.snapshot["active"])
                for e in events
            ],
            [(1, "UPDATED", 2, True), (2, "DEACTIVATED", 3, False), (3, "REACTIVATED", 4, True)],
        )
        self.assertEqual((row.name, row.seed_key, row.revision), ("Gift", "DONATION", 4))
        self.assertEqual(receipt_types.snapshot(row), events[-1].snapshot)

    def test_a_receipt_names_an_active_type_of_its_own_agency(self):
        _other, foreign = self.foreign_type()
        self.set_active(self.type_ids["DONATION"], False)

        def create(receipt_type_id):
            with transaction.atomic():
                InventoryReceipt.objects.create(
                    organization=self.org,
                    source_type="OTHER",
                    source_text="Synthetic",
                    receipt_type_id=receipt_type_id,
                    received_on=self.today(),
                    receiver=self.admin,
                    created_by=self.admin,
                    created_at=timezone.now(),
                )

        with self.assertRaises(DatabaseError):
            create(str(foreign.pk))
        with self.assertRaisesRegex(DatabaseError, "needs an active receipt type"):
            create(self.type_ids["DONATION"])
        self.assertFalse(InventoryReceipt.objects.exists())

    def test_a_draft_changes_only_to_an_active_type(self):
        receipt_id = self.create([self.line(self.shelf, 1)], receipt_type=self.type_ids["DONATION"])
        self.set_active(self.type_ids["OTHER"], False)
        self.execute_refused(
            "UPDATE inventory_receipt SET receipt_type_id=%s, revision=revision+1 WHERE id=%s",
            [self.type_ids["OTHER"], receipt_id],
            "changed receipt type must be active",
        )
        _other, foreign = self.foreign_type()
        self.execute_refused(
            "UPDATE inventory_receipt SET receipt_type_id=%s, revision=revision+1 WHERE id=%s",
            [str(foreign.pk), receipt_id],
        )
        self.assertEqual(str(self.row(receipt_id).receipt_type_id), self.type_ids["DONATION"])


class ReceiptTypeReverseGuardTests(ReceiptTypeCase):
    """Reversing 0027/0026 must not orphan history that names a receipt type by id (#674 review
    7775279209, 7775334636)."""

    def guard(self):
        RULES_MIGRATION.refuse_reverse_with_receipt_type_changes(
            apps, SimpleNamespace(connection=connection)
        )

    def test_seeded_types_without_receipts_may_reverse(self):
        self.guard()

    def test_a_receipt_written_since_0026_blocks_the_reverse(self):
        receipt_id = self.create([self.line(self.shelf, 2)])
        snapshots = {
            "events": list(
                InventoryReceiptEvent.objects.filter(receipt_id=receipt_id).values_list(
                    "snapshot", flat=True
                )
            ),
            "audit": list(
                AuditEvent.objects.filter(target_id=receipt_id).values_list(
                    "prior_snapshot", "new_snapshot"
                )
            ),
        }
        # The history really does name the type by id.
        type_id = str(self.row(receipt_id).receipt_type_id)
        self.assertIn(type_id, str(snapshots["events"]))
        self.assertIn(type_id, str(snapshots["audit"]))
        with self.assertRaisesRegex(RuntimeError, "history names a receipt type by id"):
            self.guard()
        # The refusal changes nothing.
        self.assertEqual(
            list(
                InventoryReceiptEvent.objects.filter(receipt_id=receipt_id).values_list(
                    "snapshot", flat=True
                )
            ),
            snapshots["events"],
        )
        self.assertEqual(str(self.row(receipt_id).receipt_type_id), type_id)

    def test_each_kind_of_history_is_checked(self):
        """The guard reads every table and column that can carry a type id."""
        self.assertEqual(
            {table for table, _column in RULES_MIGRATION.HISTORY_NAMING_A_TYPE},
            {"inventory_receipt_event", "audit_event", "command_receipt"},
        )
        self.assertRegex(
            '{"receipt_type": "0123abcd-0000-4000-8000-000000000001"}',
            RULES_MIGRATION.TYPE_ID_IN_JSON,
        )
        self.assertNotRegex('{"receipt_type": "DONATION"}', RULES_MIGRATION.TYPE_ID_IN_JSON)


class ReceivingWithReceiptTypesTests(ReceiptTypeCase):
    def test_a_new_receipt_takes_an_active_type_of_its_agency(self):
        _other, foreign = self.foreign_type()
        self.set_active(self.type_ids["DONATION"], False)
        for receipt_type, reason in (
            (self.type_ids["DONATION"], "RECEIPT_TYPE_INACTIVE"),
            (str(foreign.pk), "INVALID_RECEIPT_TYPE"),
            (str(uuid4()), "INVALID_RECEIPT_TYPE"),
            (None, "INVALID_RECEIPT_TYPE"),
            ("", "INVALID_RECEIPT_TYPE"),
            ("PURCHASE", "INVALID_RECEIPT_TYPE"),
        ):
            with self.subTest(receipt_type=receipt_type):
                self.assertEqual(
                    self.create_refusal([self.line(self.shelf, 1)], receipt_type=receipt_type),
                    reason,
                )
        self.assertFalse(InventoryReceipt.objects.exists())
        grant = self.create_type("Grant")
        receipt_id = self.create([self.line(self.shelf, 1)], receipt_type=grant)
        self.assertEqual(str(self.row(receipt_id).receipt_type_id), grant)
        [event] = InventoryReceiptEvent.objects.filter(receipt_id=receipt_id)
        self.assertEqual(event.snapshot["receipt_type"], grant)

    def test_a_draft_keeps_saves_and_posts_a_type_deactivated_since(self):
        donation = self.type_ids["DONATION"]
        receipt_id = self.create([self.line(self.shelf, 2)], receipt_type=donation)
        self.set_active(donation, False)
        self.update(receipt_id, [self.line(self.shelf, 3)], receipt_type=donation, reference="PO-9")
        row = self.row(receipt_id)
        self.assertEqual((str(row.receipt_type_id), row.reference), (donation, "PO-9"))
        self.post_receipt(receipt_id)
        posted = self.row(receipt_id)
        self.assertEqual((posted.status, str(posted.receipt_type_id)), ("POSTED", donation))
        self.assertEqual(
            [
                event.snapshot["receipt_type"]
                for event in InventoryReceiptEvent.objects.filter(receipt_id=receipt_id)
            ],
            [donation, donation, donation],
        )

    def test_a_changed_type_on_a_draft_must_be_active(self):
        donation, other = self.type_ids["DONATION"], self.type_ids["OTHER"]
        receipt_id = self.create([self.line(self.shelf, 2)], receipt_type=donation)
        self.set_active(donation, False)
        self.set_active(other, False)
        _agency, foreign = self.foreign_type()
        for receipt_type, reason in (
            (other, "RECEIPT_TYPE_INACTIVE"),
            (str(foreign.pk), "INVALID_RECEIPT_TYPE"),
        ):
            with self.subTest(receipt_type=receipt_type):
                self.assertEqual(
                    self.refusal(
                        receiving.update_receipt,
                        receipt_id=receipt_id,
                        revision=1,
                        header=self.header(receipt_type=receipt_type),
                        lines=[self.line(self.shelf, 2)],
                    ),
                    reason,
                )
        self.update(receipt_id, [self.line(self.shelf, 2)], receipt_type=self.type_ids["PURCHASE"])
        self.assertEqual(str(self.row(receipt_id).receipt_type_id), self.type_ids["PURCHASE"])
        # Once switched away, the deactivated type is no longer the draft's own.
        self.assertEqual(
            self.refusal(
                receiving.update_receipt,
                receipt_id=receipt_id,
                revision=2,
                header=self.header(receipt_type=donation),
                lines=[self.line(self.shelf, 2)],
            ),
            "RECEIPT_TYPE_INACTIVE",
        )

    def test_a_posted_receipt_keeps_its_type(self):
        purchase = self.type_ids["PURCHASE"]
        receipt_id = self.create([self.line(self.shelf, 2)])
        self.post_receipt(receipt_id)
        self.rename(purchase, "Bought")
        self.set_active(purchase, False)
        self.assertEqual(str(self.row(receipt_id).receipt_type_id), purchase)
        with test_agency_modules({INVENTORY}):
            request = RequestFactory().get("/inventory/receipts/", {"show": "posted"})
            request.cya_user = self.admin
            self.assertContains(receipt_list(request), "<td>Bought</td>", html=False)


class ReceiptTypePageTests(ReceiptTypeCase):
    path = "/inventory/receipt-types/"

    def call(self, user, method="get", data=None, view=receipt_type_list, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(self.path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(self.path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_catalog_manager_adds_renames_reorders_and_deactivates(self):
        page = self.call(self.admin)
        for name in ("Purchase", "Donation", "Other"):
            self.assertContains(page, f'value="{name}"')
        added = self.call(self.admin, "post", {"action": "add", "name": "Grant", "sort_order": ""})
        self.assertEqual(added.status_code, 302)
        self.assertEqual(added["Location"], "/inventory/receipt-types/?saved=1")
        grant = ReceiptType.objects.get(organization=self.org, name="Grant")
        self.assertEqual(grant.sort_order, 40)
        self.assertContains(
            self.call(self.admin, "post", {"action": "add", "name": "grant"}),
            "Another receipt type already has that name.",
            status_code=409,
        )
        changed = self.call(
            self.admin,
            "post",
            {
                "action": "update",
                "receipt_type_id": str(grant.pk),
                "revision": "1",
                "name": "Grant in kind",
                "sort_order": "5",
            },
        )
        self.assertEqual(changed.status_code, 302)
        self.call(
            self.admin,
            "post",
            {
                "action": "set_active",
                "receipt_type_id": str(grant.pk),
                "revision": "2",
                "active": "0",
            },
        )
        grant.refresh_from_db()
        self.assertEqual((grant.name, grant.sort_order, grant.active), ("Grant in kind", 5, False))
        page = self.call(self.admin)
        self.assertContains(page, "Receipt type made inactive")
        self.assertContains(page, "Make Grant in kind active")

    def test_a_stock_only_user_is_denied_and_audited(self):
        self.allow("manage_stock", self.shelf)
        self.assertEqual(self.call(self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_RECEIPT_TYPES",
                outcome="DENIED",
                actor_user=self.supervisor,
            ).exists()
        )
        response = self.call(self.supervisor, "post", {"action": "add", "name": "Grant"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ReceiptType.objects.filter(name="Grant").exists())

    def test_malformed_requests_change_nothing(self):
        purchase = self.type_ids["PURCHASE"]
        for data in (
            {"action": "unknown", "name": "Grant"},
            {"action": "set_active", "receipt_type_id": purchase, "revision": "1"},
            {"action": "set_active", "receipt_type_id": purchase, "revision": "1", "active": "no"},
            {
                "action": "set_active",
                "receipt_type_id": "not-an-id",
                "revision": "1",
                "active": "0",
            },
            {"action": "update", "receipt_type_id": purchase, "revision": "x", "name": "Bought"},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.call(self.admin, "post", data).status_code, 400)
        self.assertEqual(seeded(self.org.pk), SEEDED)

    def test_another_agencys_types_are_not_listed(self):
        self.foreign_added_type("Synthetic foreign type")
        self.assertNotContains(self.call(self.admin), "Synthetic foreign type")

    def test_the_receipt_editor_offers_active_types_and_a_drafts_own_inactive_type(self):
        donation = self.type_ids["DONATION"]
        receipt_id = self.create([self.line(self.shelf, 1)], receipt_type=donation)
        self.set_active(donation, False)
        new = self.call(self.admin, view=receipt_new)
        self.assertContains(
            new,
            f'<option value="{self.type_ids["PURCHASE"]}" selected>Purchase</option>',
            html=False,
        )
        self.assertNotContains(new, donation)
        editor = self.call(self.admin, view=receipt_detail, receipt_id=receipt_id)
        self.assertContains(
            editor, f'<option value="{donation}" selected>Donation (inactive)</option>', html=False
        )
        self.assertContains(editor, "<dt>Type</dt><dd>Donation</dd>", html=False)
