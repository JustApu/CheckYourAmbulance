"""Change an agency's IANA time zone (SPEC 15.1.0 TIME-5 "Changing the zone"; issue #481).

    manage.py change_agency_zone --agency <id> --zone <IANA zone> --effective-at now|<ISO 8601>
        --reason <text> [--dry-run]
    manage.py change_agency_zone --agency <id> --cancel --reason <text>

Schema-owner role only. --dry-run makes every check and prints each schedule's new revision
and each obligation that would be retired, as things stand now; it writes nothing. Without it the
change is recorded Pending in the routing database (cya.routing.zone_changes). A change effective
now is applied at once: the agency is unavailable to its users for those minutes, under its
maintenance fence. A change effective later (an ISO 8601 instant with a UTC offset) is applied by
apply_zone_changes once it is due, and until its fence is raised --cancel cancels it. Every step
is recorded in the routing audit log and copied to the agency's own audit log.

Recording or cancelling a change emails the agency's Administrators (cya.routing.zone_notices).
A notice that could not be sent to everyone is reported on standard error and does not make the
command fail; apply_zone_changes retries it.
"""

from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cya.routing import zone_changes, zone_notices
from cya.routing.models import AgencyZoneChangeNotice


def _instant(text):
    if text == "now":
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise CommandError("--effective-at is now or an ISO 8601 instant") from None
    if value.utcoffset() is None:
        raise CommandError("--effective-at needs a UTC offset, for example 2027-03-14T08:00:00Z")
    return value


class Command(BaseCommand):
    help = "Change an agency's time zone, now or at a later instant, or cancel a pending change."

    def add_arguments(self, parser):
        parser.add_argument("--agency", required=True)
        parser.add_argument("--zone", help="The new IANA time zone, for example America/Chicago.")
        parser.add_argument(
            "--effective-at",
            default=None,
            help="now, or an ISO 8601 instant with a UTC offset.",
        )
        parser.add_argument(
            "--reason",
            required=True,
            help="Why, for the audit logs (at most 500 characters; never a secret).",
        )
        parser.add_argument("--dry-run", action="store_true", help="Check and show; write nothing.")
        parser.add_argument(
            "--cancel", action="store_true", help="Cancel the agency's pending change."
        )

    def handle(self, *args, agency, zone, effective_at, reason, dry_run, cancel, **options):
        try:
            if cancel:
                if zone or effective_at or dry_run:
                    raise CommandError("--cancel takes only --agency and --reason")
                change = zone_changes.cancel_zone_change(agency, reason=reason)
                self.stdout.write(
                    f"agency {agency}: zone change {change.operation_id} to {change.new_zone} "
                    "cancelled"
                )
                self._notify(change, AgencyZoneChangeNotice.CANCELLED)
                return
            if not zone or not effective_at:
                raise CommandError("--zone and --effective-at are required")
            when = _instant(effective_at)
            if dry_run:
                self._show(zone_changes.preview(agency, new_zone=zone, effective_at=when))
                return
            change = zone_changes.record_zone_change(
                agency, new_zone=zone, effective_at=when, reason=reason
            )
        except zone_changes.ZoneChangeRefused as refused:
            raise CommandError(f"refused ({refused.code}): {refused}") from None
        self.stdout.write(
            f"agency {agency}: zone change {change.operation_id} from {change.old_zone} to "
            f"{change.new_zone}, effective {change.effective_at.isoformat()}, recorded pending"
        )
        # Before applying: the notice reads the Administrators while the agency is unfenced.
        self._notify(change, AgencyZoneChangeNotice.RECORDED)
        if when is not None:
            self.stdout.write("apply_zone_changes applies it once it is due")
            return
        self._apply_now(change)

    def _notify(self, change, event):
        """Email the agency's Administrators (TIME-5 "Notice"). A failure is reported and blocks
        nothing: apply_zone_changes retries the notice, and alerts while it is not sent."""
        try:
            with zone_changes.job_lock():
                problems = zone_notices.send_notice(change, event)
        except zone_changes.ZoneJobBusy:
            problems = ["the notice was not sent now (a zone-change run is in progress)"]
        except Exception as error:
            problems = [f"the notice failed ({type(error).__name__})"]
        if not problems:
            self.stdout.write(f"{event.lower()} notice sent to the agency's Administrators")
        for line in problems:
            self.stderr.write(f"{line}; apply_zone_changes retries it")

    def _apply_now(self, change):
        label = f"change_agency_zone by {zone_changes.who()}"
        try:
            with zone_changes.job_lock():
                outcome = zone_changes.apply_change(change, label=label)
        except zone_changes.ZoneJobBusy:
            self.stdout.write("a zone-change run is in progress; apply_zone_changes applies it")
            return
        except zone_changes.ZoneChangeBlocked as blocked:
            raise CommandError(
                f"not applied ({blocked.code}): {blocked}; it stays pending, and "
                "apply_zone_changes applies it when it can"
            ) from None
        except Exception as error:
            raise CommandError(
                f"applying failed ({type(error).__name__}); it stays pending, and "
                "apply_zone_changes resumes it"
            ) from error
        self.stdout.write(f"applied at {timezone.now().isoformat()} ({outcome.lower()})")

    def _show(self, preview):
        self.stdout.write(
            f"dry run: agency {preview.agency_id} from {preview.old_zone} to {preview.new_zone}, "
            f"effective {preview.effective_at.isoformat()}; nothing was written"
        )
        for revision in preview.revisions:
            interval = (
                f" every {revision['interval_days']} days from {revision['anchor_date']}"
                if revision["interval_days"]
                else ""
            )
            self.stdout.write(
                f"revision: slot {revision['slot']} revision {revision['revision']}: "
                f"{revision['wall_time']} {revision['recurrence']}{interval} in {revision['zone']}"
            )
        for line in preview.other_revisions:
            self.stdout.write(f"revision: {line}")
        for retired in preview.retirements:
            self.stdout.write(
                f"retire: obligation {retired['obligation_id']} vehicle {retired['vehicle_id']} "
                f"item {retired['item_id']} due {retired['due_at']}"
            )
        self.stdout.write(
            f"{len(preview.revisions) + len(preview.other_revisions)} revision(s), "
            f"{len(preview.retirements)} obligation(s) "
            "would be retired (as of now)"
        )
