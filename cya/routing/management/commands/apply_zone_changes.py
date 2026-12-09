"""Apply agencies' due time-zone changes and resume stopped ones (SPEC 15.1.0 TIME-5; issue #481).

    manage.py apply_zone_changes

The recurring job, in the schema-owner role (cya.routing.zone_changes). Each run looks for every
agency whose fence is held for a zone change, and for every Pending change now due, and applies
or resumes each. One line of counts per run. It exits non-zero, so the unit fails and an
operations alert is raised, when a due change could not be applied (its fence is held by someone
else, a job held the agency's lock too long, or a step failed) or a fence is held for a zone
change that is not pending. It also sends each email notice of a recorded or cancelled change
that has not reached every Administrator yet (cya.routing.zone_notices), and a notice not sent is
an alert too, though it never holds a change back. The lines name agencies and operations by id. Another run in progress
is not an error: it does nothing and says so.
"""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.zone_changes import ZoneChangeRefused, ZoneJobBusy, run


class Command(BaseCommand):
    help = "Apply due agency time-zone changes and resume stopped ones."

    def handle(self, *args, **options):
        try:
            result = run()
        except ZoneJobBusy:
            self.stdout.write("another zone-change run is in progress; nothing done")
            return
        except ZoneChangeRefused as refused:
            raise CommandError(str(refused)) from None
        alerts = result.alerts + result.notice_alerts
        self.stdout.write(f"applied={result.applied} pending={result.pending} alerts={len(alerts)}")
        for line in alerts:
            self.stderr.write(line)
        if alerts:
            raise CommandError(f"{len(alerts)} zone change condition(s) need attention")
