"""Remove the content of contact tickets past their retention period (SPEC 12.1.0 TEN-16; #425).

    manage.py contact_ticket_retention [--dry-run]

Run daily by cya-contact-retention.timer as the runtime role. Each classification has its own
retention period, and an unclassified ticket uses the default (cya.routing.tickets); the period
runs from the ticket's last event. Once it has passed, the ticket's message, sender details and
entries are removed, as deleting does; its id, received instant and routing audit
events stay, and the removal is recorded as an event with the system as actor
(CONTACT_TICKET_RETENTION_REMOVED, operator label contact-ticket-retention). Each removal has a
deterministic operation id and is re-checked under the ticket's lock, so reruns and overlapping
runs are safe. It reads and writes only the routing database, so it is not wrapped in
for_agencies. It prints one line of counts.

--dry-run reads only and prints how many tickets would have their content removed.
"""

from django.core.management.base import BaseCommand

from cya.routing.tickets import remove_expired


class Command(BaseCommand):
    help = "Remove the content of contact tickets past their retention period."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count only; change nothing.")

    def handle(self, *args, dry_run, **options):
        count = remove_expired(dry_run=dry_run)
        if dry_run:
            self.stdout.write(f"expired={count} (dry run; nothing removed)")
            return
        self.stdout.write(f"removed={count}")
