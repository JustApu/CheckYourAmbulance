"""Copy the synthetic database into a marked synthetic test agency (SPEC 10.0.0 TEN-12; #371).

    manage.py copy_synthetic_database --source <database> --source-organization <uuid> \\
        --name "Synthetic test agency …" --runtime-host <host> [--service-user <user>] [--dry-run]

Operator only, schema-owner role, with the application's writes stopped. Dumps the source into a
new TEN-4 database, checks the copy, gives it a new runtime account of its own (checked as
TEN-10 requires), writes its credentials file and last its routing entry, marked synthetic. The
source and its runtime account are never changed. See cya.routing.synthetic_copy and the runbook,
"Copying the synthetic database into a synthetic test agency".
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing import provisioning, synthetic_copy


class Command(BaseCommand):
    help = "Copy the synthetic database into a new, marked synthetic test agency (TEN-12)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source", required=True, help="The database the previous release used."
        )
        parser.add_argument(
            "--source-organization",
            required=True,
            help="The id of the source's one organization, as the owner designated it (#371).",
        )
        parser.add_argument(
            "--name",
            required=True,
            help=f"The agency's name; it must start with {provisioning.SYNTHETIC_NAME_PREFIX!r}.",
        )
        parser.add_argument(
            "--runtime-host",
            required=True,
            help="Host part of the copy's runtime account, as the application connects.",
        )
        parser.add_argument(
            "--service-user",
            help="When run as root: the service user who must own the credentials file.",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Check and report; write nothing."
        )

    def handle(
        self,
        *args,
        source,
        source_organization,
        name,
        runtime_host,
        service_user,
        dry_run,
        **options,
    ):
        request = synthetic_copy.Request(
            source=source,
            source_organization=source_organization,
            name=name,
            runtime_host=runtime_host,
            service_user=service_user,
        )
        try:
            if dry_run:
                ready = synthetic_copy.check_ready(request)
                self.stdout.write(
                    f"Dry run: would copy {ready.tables} tables ({ready.rows} rows) into database "
                    f"{ready.plan.database_name} as synthetic agency {ready.plan.agency_id}, with "
                    f"runtime account {ready.plan.runtime_user}; nothing was written."
                )
                return
            the_plan = synthetic_copy.copy(request, stdout=self.stdout)
        except synthetic_copy.AlreadyCopied as done:
            self.stdout.write(
                f"Already done: synthetic agency {done.agency.pk} (database "
                f"{done.agency.database_name}) exists. Nothing was changed."
            )
            return
        except provisioning.ProvisioningRefused as error:
            raise CommandError(
                f"Refused: {error}. Nothing was created; the source is unchanged."
            ) from None
        except provisioning.ProvisioningFailed as error:
            if error.leftovers:
                left = ", ".join(error.leftovers)
                raise CommandError(
                    f"{error}. Cleanup could not remove: {left}. Remove them by hand before "
                    "retrying. The source is unchanged; keep the previous release running."
                ) from None
            raise CommandError(
                f"{error}. Everything this run created was removed. The source is unchanged; "
                "keep the previous release running."
            ) from None
        self.stdout.write(
            f"Copied into synthetic agency {the_plan.agency_id} (database "
            f"{the_plan.database_name}, runtime account {the_plan.runtime_user}). Row counts, "
            "checksums and the projection comparison matched, and the source is unchanged."
        )
