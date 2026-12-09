"""Run the system administrators' provisioning requests (SPEC 15.0.0 TEN-10; issue #478).

    manage.py run_provisioning --runtime-host localhost [--service-user <user>]

Run by cya-provisioning.timer, as root in the schema-owner role: root, because it writes the
agency's credentials file in the root-owned credentials directory for the service user; the schema
owner, because it creates the database and the runtime account. The web application never runs it.
cya.routing.provisioning_job describes one pass. One line of counts per run. It exits non-zero, so
the unit fails and DEP-13 alerts, when a request was marked Needs operator or a cleanup removal
failed in this run. Lines name requests by id, never an email.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing import provisioning_job


class Command(BaseCommand):
    help = "Run queued provisioning requests, after reconciling any a stop interrupted."

    def add_arguments(self, parser):
        parser.add_argument(
            "--runtime-host",
            required=True,
            help="Host part of each new agency's runtime account, as the application connects.",
        )
        parser.add_argument(
            "--service-user",
            help="When run as root: the service user who must own the credentials files.",
        )

    def handle(self, *args, runtime_host, service_user, **options):
        try:
            result = provisioning_job.run(
                runtime_host=runtime_host, service_user=service_user, stdout=self.stdout
            )
        except provisioning_job.JobBusy:
            self.stdout.write("another provisioning run is in progress; nothing done")
            return
        self.stdout.write(
            " ".join(f"{key.lower()}={value}" for key, value in sorted(result.counts.items()))
            or "no requests"
        )
        for line in result.alerts:
            self.stderr.write(line)
        if result.alerts:
            raise CommandError(f"{len(result.alerts)} provisioning condition(s) need an operator")
