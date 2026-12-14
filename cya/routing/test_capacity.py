"""The supported agency cap at provisioning (issue #370; cya.routing.capacity).

Only the routing database is written here: the steps that create the agency's database, account
and credentials file are replaced by no-ops, so the tests need no DBA principal. The cap is
checked in the dry run, under the provisioning lock before anything is created, and again in the
routing write.
"""

import io
import os
import shutil
import tempfile
import threading
import uuid
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cya.routing import capacity, launch_gate, names, provisioning
from cya.routing.models import SYNTHETIC_NAME_PREFIX, Agency
from cya.routing.tests import RoutingAuditCleanup

CAP = capacity.MAX_SUPPORTED_AGENCIES
SIDE_EFFECTS = (
    "create_database",
    "migrate_database",
    "write_organization",
    "create_runtime_account",
    "grant_runtime_privileges",
    "check_declared_grants",
    "check_effective_access",
    "write_credentials",
)


class ConstantTests(SimpleTestCase):
    def test_the_owner_approved_limits(self):
        self.assertEqual(capacity.MAX_SUPPORTED_AGENCIES, 50)
        self.assertEqual(capacity.MAX_BINLOG_GIB_PER_DAY, 50)


class CapacityTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        directory = tempfile.mkdtemp()
        os.chmod(directory, 0o711 if os.geteuid() == 0 else 0o700)
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        settings = override_settings(
            CYA_DATABASE_ROLE="schema_owner", CYA_AGENCY_CREDENTIALS_DIR=directory
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.service_user = "nobody" if os.geteuid() == 0 else None
        self.steps = {}
        for name in SIDE_EFFECTS:
            patcher = mock.patch.object(provisioning, name)
            self.steps[name] = patcher.start()
            self.addCleanup(patcher.stop)
        # No agency database is created here, so the routing entry records no applied migrations
        # (issue #392; the record itself is tested in test_schema_record and test_provisioning).
        record = mock.patch.object(provisioning.schema, "database_migrations", return_value=[])
        record.start()
        self.addCleanup(record.stop)
        # The launch gate (#372) is a separate rule, tested in test_provisioning.
        gate = mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", True)
        gate.start()
        self.addCleanup(gate.stop)

    def fill(self, count, *, state=Agency.ACTIVE, synthetic=True):
        agencies = []
        for _ in range(count):
            agency_id = uuid.uuid4()
            agencies.append(
                Agency(
                    id=str(agency_id),
                    name=(SYNTHETIC_NAME_PREFIX + " filler") if synthetic else "Filler",
                    state=state,
                    database_name=names.database_name(agency_id),
                    synthetic=synthetic,
                )
            )
        Agency.objects.bulk_create(agencies)

    def request(self, **changes):
        values = dict(
            name="Example Agency",
            time_zone="UTC",
            runtime_host="localhost",
            admin_email="admin@agency.example",
            service_user=self.service_user,
            modules=("vehicle_checks",),
        )
        values.update(changes)
        return provisioning.Request(**values)

    def dry_run(self):
        options = {"service_user": self.service_user} if self.service_user else {}
        out = io.StringIO()
        call_command(
            "provision_agency",
            name="Example Agency",
            time_zone="UTC",
            runtime_host="localhost",
            admin_email="admin@agency.example",
            modules=["vehicle_checks"],
            dry_run=True,
            stdout=out,
            **options,
        )
        return out.getvalue()

    def test_the_dry_run_refuses_at_the_cap(self):
        self.fill(CAP - 1)
        self.assertIn("Dry run", self.dry_run())
        self.fill(1)
        with self.assertRaisesRegex(
            CommandError, "Refused: .*supported maximum.*#370.*Nothing was created"
        ):
            self.dry_run()
        self.assertEqual(Agency.objects.count(), CAP)

    def test_provisioning_refuses_at_the_cap_before_anything_is_created(self):
        self.fill(CAP)
        with self.assertRaisesRegex(provisioning.ProvisioningRefused, "supported maximum"):
            provisioning.provision(self.request())
        for name, step in self.steps.items():
            with self.subTest(name):
                step.assert_not_called()
        self.assertEqual(Agency.objects.count(), CAP)

    def test_synthetic_and_suspended_agencies_count(self):
        self.fill(CAP - 1)
        self.fill(1, state=Agency.SUSPENDED, synthetic=False)
        for request in (self.request(), self.request(name=SYNTHETIC_NAME_PREFIX, synthetic=True)):
            with (
                self.subTest(synthetic=request.synthetic),
                self.assertRaises(provisioning.ProvisioningRefused),
            ):
                provisioning.provision(request)

    def test_closed_agencies_do_not_count(self):
        self.fill(CAP - 1)
        self.fill(5, state=Agency.CLOSED)
        the_plan = provisioning.provision(self.request())
        self.assertTrue(Agency.objects.filter(pk=the_plan.agency_id, synthetic=False).exists())
        self.assertEqual(capacity.counted_agencies(), CAP)
        with self.assertRaises(provisioning.ProvisioningRefused):
            provisioning.provision(self.request())

    def test_the_routing_write_checks_again(self):
        # Something adds the 50th agency after the first check (the lock makes this impossible
        # for provisioning itself): the routing write refuses, and the run undoes its work.
        self.fill(CAP - 1)
        self.steps["write_credentials"].side_effect = lambda *args, **kwargs: self.fill(1)
        with self.assertRaises(provisioning.ProvisioningFailed) as caught:
            provisioning.provision(self.request())
        self.assertEqual(caught.exception.step, "routing entry")
        self.assertIsInstance(caught.exception.cause, capacity.CapacityReached)
        self.assertEqual(caught.exception.leftovers, [])
        self.assertEqual(Agency.objects.filter(synthetic=False).count(), 0)
        self.assertEqual(Agency.objects.count(), CAP)

    def test_two_runs_at_49_let_exactly_one_through(self):
        self.fill(CAP - 1)
        start = threading.Barrier(2)
        results = []

        def run():
            try:
                start.wait(timeout=30)
                provisioning.provision(self.request())
                results.append("provisioned")
            except provisioning.ProvisioningRefused as error:
                results.append(f"refused: {error}")
            except Exception as error:  # reported by the assertion below
                results.append(f"unexpected: {type(error).__name__}")
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        self.assertEqual(sorted(r.split(":")[0] for r in results), ["provisioned", "refused"])
        self.assertIn("supported maximum", next(r for r in results if r.startswith("refused")))
        self.assertEqual(capacity.counted_agencies(), CAP)
        self.assertEqual(Agency.objects.filter(synthetic=False).count(), 1)
