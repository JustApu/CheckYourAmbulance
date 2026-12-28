"""An agency with users, for the tests of any module (issue #720: it needs no module's tables)."""

import io
from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.db import connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.commands import change_role
from cya.authorization.roles import grant_initial_crew
from cya.testing.installed import test_modules_default
from cya.testing.truncation import TEST_TRUNCATE_TABLES


def ids():
    """Fresh operation, correlation and attempt ids for one command call."""
    return {
        "operation_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "request_attempt_id": str(uuid4()),
    }


def other_agency(name="Synthetic other agency", subject="other-agency-admin"):
    """A second organization and its one user, who holds every role: (organization, user)."""
    other = Organization.objects.create(name=name, station_zone="UTC")
    user = User.objects.create(
        organization=other,
        idp_issuer="https://accounts.google.com",
        idp_subject=subject,
        email=f"{subject}@example.test",
        display_name="Other agency admin",
    )
    with transaction.atomic():
        grant_initial_crew(user=user, command_id=str(uuid4()))
    call_command("bootstrap_administrator", organization=other.pk, user=user.pk, stdout=StringIO())
    for role in ("SUPERVISOR", "SUPPLY_OFFICER"):
        change_role(
            organization_id=str(other.pk),
            actor_id=str(user.pk),
            target_id=str(user.pk),
            role=role,
            action="GRANT",
            operation_id=str(uuid4()),
            correlation_id=str(uuid4()),
            request_attempt_id=str(uuid4()),
        )
    return other, user


class AgencyCase(TransactionTestCase):
    """One agency with an administrator, a crew member and a supervisor. Commits for real."""

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)
        super().tearDown()

    def make_org(self):
        """Subclasses that sign in over HTTP supply the one organization sign-in will find."""
        return Organization.objects.create(name="Sample Agency", station_zone="UTC")

    def setUp(self):
        self.org = self.make_org()
        from cya.routing.modules import test_agency_modules

        self.enterContext(test_agency_modules(test_modules_default(), agency_id=str(self.org.pk)))
        self.admin = self.make_user("admin")
        call_command(
            "bootstrap_administrator",
            organization=self.org.pk,
            user=self.admin.pk,
            stdout=io.StringIO(),
        )
        self.crew = self.make_user("crew")
        self.supervisor = self.make_user("supervisor")
        self.grant(self.supervisor, "SUPERVISOR")
        self.now = timezone.now()

    def make_user(self, subject):
        user = User.objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject=subject,
            email=f"{subject}@example.test",
            display_name=f"User {subject}",
        )
        with transaction.atomic():
            grant_initial_crew(user=user, command_id=str(uuid4()))
        return user

    def grant(self, user, role):
        change_role(
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            target_id=str(user.pk),
            role=role,
            action="GRANT",
            **ids(),
        )

    def context(self, actor=None):
        return {
            "organization_id": str(self.org.pk),
            "actor_id": str((actor or self.admin).pk),
            **ids(),
        }


class InventoryAuditCleanup:
    """Clear append-only Inventory/role rows before AgencyCase flushes fixtures."""

    def tearDown(self):
        with connections["default"].cursor() as cursor:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            try:
                for table in (
                    # The inventory module lists its own tables (issue #692).
                    *TEST_TRUNCATE_TABLES,
                    "maintenance_grant",
                    "maintenance_alert",
                    "maintenance_alert_event",
                    "maintenance_contract_alert",
                    "maintenance_contract_alert_event",
                    "maintenance_contract_link",
                    "maintenance_contract_subject",
                    "maintenance_contract_coverage",
                    "maintenance_contract_cost",
                    "maintenance_contract_term",
                    "maintenance_contract_reason",
                    "maintenance_contract_version",
                    "maintenance_contract",
                    "maintenance_file_event",
                    "maintenance_file",
                    "maintenance_work_draft",
                    "maintenance_problem_link",
                    "maintenance_completion",
                    "maintenance_work_line",
                    "maintenance_work_version",
                    "maintenance_work",
                    "maintenance_rule_version",
                    "maintenance_rule",
                    "maintenance_template",
                    "maintenance_setting",
                    "custom_role_assignment",
                    "custom_role_event",
                    "custom_role",
                ):
                    cursor.execute(f"TRUNCATE TABLE `{table}`")
            finally:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        super().tearDown()
