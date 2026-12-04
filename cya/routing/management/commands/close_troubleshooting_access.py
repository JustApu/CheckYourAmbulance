"""Record the end of troubleshooting access that has expired (SPEC TEN-8, TEN-9; issue #369).

    manage.py close_troubleshooting_access [--dry-run]

Run every 5 minutes by cya-troubleshooting.timer as the runtime role. Access already stops working
at its expiry; this job writes the TROUBLESHOOT_ACCESS_ENDED event (how EXPIRED) for every open
access past its expiry, so the agency's audit log shows when it ended even if the administrator
never returned. Each end has a deterministic operation id and is recorded once, whichever path
records it first (this job, or a request that finds its own access expired), so reruns and
overlapping runs are safe. It prints one line of counts.

--dry-run reads only and lists the accesses that would be closed.
"""

from django.core.management.base import BaseCommand

from cya.routing.troubleshoot import close_expired


class Command(BaseCommand):
    help = "Record the end of expired troubleshooting access."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="List only; write nothing.")

    def handle(self, *args, dry_run, **options):
        results = close_expired(dry_run=dry_run)
        if dry_run:
            self.stdout.write(f"expired={len(results)} (dry run; nothing recorded)")
            for access, _recorded in results:
                self.stdout.write(
                    f"  access {access.pk} agency {access.agency_id} expired {access.expires_at}"
                )
            return
        closed = sum(1 for _access, recorded in results if recorded)
        self.stdout.write(f"closed={closed} already_ended={len(results) - closed}")
