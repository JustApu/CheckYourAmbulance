"""Send offboarding warnings, drop due agencies and check backup deletion (SPEC 14.0.0 TEN-14;
issue #335 part C).

    manage.py run_offboarding

Run hourly by cya-offboarding.timer, as root in the schema-owner role (cya.routing.offboarding_jobs
says why). One line of counts per run. It exits non-zero, so the unit fails and DEP-13 alerts,
when a warning could not be sent, a drop is waiting on its 1-day warning, is more than 30 days
late or failed at any step, or a dropped agency has no complete backup-deletion receipt 31 days
after its drop instant. The lines name agencies by id, never an address.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.offboarding_jobs import DropRefused, OffboardingJobBusy, run


class Command(BaseCommand):
    help = "Send offboarding warnings, drop due agencies and check backup deletion."

    def handle(self, *args, **options):
        try:
            result = run()
        except OffboardingJobBusy:
            self.stdout.write("another offboarding run is in progress; nothing done")
            return
        except DropRefused as refusal:
            raise CommandError(str(refusal)) from None
        self.stdout.write(
            f"warnings_sent={result.warnings_sent} dropped={result.dropped} "
            f"backup_checks={result.checked} alerts={len(result.alerts)}"
        )
        for line in result.alerts:
            self.stderr.write(line)
        if result.alerts:
            raise CommandError(f"{len(result.alerts)} offboarding condition(s) need attention")
