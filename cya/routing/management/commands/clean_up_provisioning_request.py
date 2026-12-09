"""Complete the cleanup of a provisioning request marked Needs operator (SPEC 15.0.0 TEN-10).

    manage.py clean_up_provisioning_request --request <request id> --operator "<who>: <why>"

Run on the server as root in the schema-owner role, like the provisioning job, once the cause of
the failed removal is fixed. It first completes any cleanup intent a stop left without an outcome,
then removes what the request's run left (its credentials file, runtime account and database, each
only if present), recording each removal as an intent and an outcome in the routing audit log.
When nothing remains, it marks the request Failed, so a system administrator can retry it; if
something still remains, the request stays Needs operator and the command exits non-zero.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing import provisioning_job


class Command(BaseCommand):
    help = "Remove what a provisioning request left and mark it Failed (Needs operator only)."

    def add_arguments(self, parser):
        parser.add_argument("--request", required=True, help="The provisioning request's id.")
        parser.add_argument(
            "--operator",
            required=True,
            help="Who runs this and why, for the routing audit log (never a secret).",
        )

    def handle(self, *args, request, operator, **options):
        try:
            remaining = provisioning_job.operator_cleanup(request, label=operator)
        except provisioning_job.CleanupRefused as error:
            raise CommandError(f"Refused: {error}.") from None
        except provisioning_job.JobBusy:
            raise CommandError("The provisioning job is running; try again shortly.") from None
        if remaining:
            raise CommandError(
                "Cleanup could not remove: " + ", ".join(remaining) + ". The request stays "
                "Needs operator; the log has why."
            )
        self.stdout.write("Nothing remains; the request is marked Failed and may be retried.")
