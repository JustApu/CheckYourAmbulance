"""Provision a new agency (SPEC 9.0.0 TEN-10; issue #364). Operator only, schema-owner role.

    manage.py provision_agency --name "Example Agency" --time-zone America/New_York \\
        --runtime-host localhost --admin-email admin@agency.example \\
        [--service-user <user>] [--synthetic] [--dry-run]

Creates the agency's database, migrations, organization row and first administrator (an unbound
account), its own runtime account with
grants on that database only (checked), its credentials file, and last its routing entry. See
cya.routing.provisioning and the runbook, "Provisioning an agency".
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing import provisioning


class Command(BaseCommand):
    help = "Provision a new agency: database, runtime account, credentials and routing entry."

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True, help="The agency's name.")
        parser.add_argument("--time-zone", required=True, help="IANA zone of the agency.")
        parser.add_argument(
            "--runtime-host",
            required=True,
            help="Host part of the agency's runtime account, as the application connects.",
        )
        parser.add_argument(
            "--admin-email",
            required=True,
            help="The first agency administrator's email; the account binds at first sign-in.",
        )
        parser.add_argument(
            "--service-user",
            help="When run as root: the service user who must own the credentials file.",
        )
        parser.add_argument(
            "--synthetic",
            action="store_true",
            help=f"A synthetic test agency; its name must start with "
            f"{provisioning.SYNTHETIC_NAME_PREFIX!r}.",
        )
        parser.add_argument(
            "--module",
            dest="modules",
            action="append",
            default=[],
            help=(
                "A module the agency subscribes to (SPEC 16.0.0 TEN-7): vehicle_checks. "
                "Give at least one; there is no default."
            ),
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Check and report; write nothing."
        )

    def handle(
        self,
        *args,
        name,
        time_zone,
        runtime_host,
        admin_email,
        service_user,
        synthetic,
        dry_run,
        modules,
        **options,
    ):
        request = provisioning.Request(
            name=name,
            time_zone=time_zone,
            runtime_host=runtime_host,
            admin_email=admin_email,
            synthetic=synthetic,
            service_user=service_user,
            modules=tuple(modules),
        )
        try:
            if dry_run:
                provisioning.check_request(request)
                the_plan = provisioning.plan(request)
                provisioning.check_limits(synthetic=synthetic)
                self.stdout.write(
                    f"Dry run: would provision database {the_plan.database_name} with runtime "
                    f"account {the_plan.runtime_user}; nothing was written."
                )
                return
            the_plan = provisioning.provision(request, stdout=self.stdout)
        except provisioning.ProvisioningRefused as error:
            raise CommandError(f"Refused: {error}. Nothing was created.") from None
        except provisioning.ProvisioningFailed as error:
            if error.leftovers:
                left = ", ".join(error.leftovers)
                raise CommandError(
                    f"{error}. Cleanup could not remove: {left}. Remove them by hand before "
                    f"retrying. The log has why, under correlation id {error.correlation_id}."
                ) from None
            raise CommandError(f"{error}. Everything this run created was removed.") from None
        self.stdout.write(
            f"Provisioned agency {the_plan.agency_id} (database {the_plan.database_name}, "
            f"runtime account {the_plan.runtime_user}). Its first administrator, {admin_email}, "
            "can sign in once agency sign-in binds the account (#365)."
        )
