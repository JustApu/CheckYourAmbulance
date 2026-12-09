"""Approve a provisioning request made in the console (SPEC 15.3.0 TEN-10).

    manage.py approve_provisioning_request --list
    manage.py approve_provisioning_request --request <request id> --show
    manage.py approve_provisioning_request --request <request id> --operator "<who>: <why>"

Run on the server as root in the schema-owner role, like the provisioning job. The job runs a
queued request only once an operator has approved it here; the web application's database login
can read an approval but never record one. --list shows the queued requests awaiting approval,
and --show one request, without changing anything. Approving records the approval with its
routing audit event; it applies to that request only, and a retried request keeps it.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing import provisioning_job


def _describe(row):
    kind = "synthetic test agency" if row.synthetic else "production agency"
    return (
        f"{row.pk}  {row.get_state_display()}  {row.name} ({kind}, {row.time_zone})\n"
        f"    first administrator {row.admin_email}; requested {row.requested_at:%Y-%m-%d %H:%M} "
        f"UTC by system administrator {row.requested_by_id}"
    )


class Command(BaseCommand):
    help = "Approve a queued provisioning request so the provisioning job runs it."

    def add_arguments(self, parser):
        parser.add_argument("--request", help="The provisioning request's id.")
        parser.add_argument(
            "--operator",
            help="Who approves it and why, for the routing audit log (never a secret).",
        )
        parser.add_argument(
            "--list",
            action="store_true",
            dest="pending",
            help="List the requests awaiting approval.",
        )
        parser.add_argument(
            "--show", action="store_true", help="Show the request without approving it."
        )

    def handle(self, *args, request, operator, pending, show, **options):
        if pending:
            if request or operator or show:
                raise CommandError("--list takes no other option.")
            rows = provisioning_job.pending_approval()
            for row in rows:
                self.stdout.write(_describe(row))
            if not rows:
                self.stdout.write("No request is awaiting approval.")
            return
        if not request:
            raise CommandError("Give --request, or --list.")
        try:
            if show:
                if operator:
                    raise CommandError("--show changes nothing; it takes no --operator.")
                self.stdout.write(_describe(provisioning_job.find_request(request)))
                return
            if not operator or not operator.strip():
                raise CommandError("Give --operator: who approves it and why.")
            approval = provisioning_job.approve(request, label=operator)
        except provisioning_job.ApprovalRefused as error:
            raise CommandError(f"Refused: {error}.") from None
        self.stdout.write(
            f"Approved provisioning request {approval.request_id}; "
            "the provisioning job runs it at its next start."
        )
