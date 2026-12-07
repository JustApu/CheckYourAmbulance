"""Recover an agency's Administrator access from the server (issue #453).

    manage.py recover_agency_administrator --agency <id> --email <address> --reason '<why>'
        [--operation-id <uuid>] [--dry-run]
    manage.py recover_agency_administrator --agency <id> --complete-operation <uuid> \
        --reason '<why>'

For an agency whose own Administrators cannot act. The email must be on a domain verified for the
agency. A new email gets an unbound account with Crew and Administrator, which binds at its first
verified sign-in; an existing active account is granted Administrator. The operator's name and the
reason are recorded in the routing audit log, which is copied into the agency's audit log; the
agency's Administrators see it under Administration -> System administrator access. To retry after
a failure, run the same command again, as the same user, with the operation id the failed run
printed: the retry changes nothing twice.

--complete-operation records the routing event of a recovery the agency committed but the routing
log lost, when the original actor cannot retry (for example, a deactivated system administrator).
It changes nothing in the agency and grants nothing; the event names the original actor, and who
repaired it and why.
"""

import getpass
import os

from django.core.management.base import BaseCommand, CommandError

from cya.accounts.fields import new_id
from cya.routing.agency_admin_recovery import (
    MAX_REASON,
    RecoveryRefused,
    clean_reason,
    complete_recovery,
    recover_agency_administrator,
)
from cya.routing.audit import RoutingActor

MESSAGES = {
    "account_inactive": "Only inactive accounts have that email; reactivate one instead.",
    "agency_not_active": "The agency is not active.",
    "agency_unavailable": "The agency is under maintenance or behind on migrations; try later.",
    "already_administrator": "That account is already an Administrator.",
    "domain_not_verified": "The email is not on a domain verified for this agency.",
    "email_ambiguous": "More than one active account has that email.",
    "invalid_email": "Enter a valid email address.",
    "invalid_operation": "--agency and the operation id must be canonical UUIDs.",
    "invalid_reason": f"--reason must contain 1 to {MAX_REASON} printable characters.",
    "no_committed_request": "The agency has no committed recovery with that operation id.",
    "operation_id_conflict": "That operation id was used for a different request.",
}


class Command(BaseCommand):
    help = "Add an Administrator to an agency whose Administrators cannot; audited, with a reason."

    def add_arguments(self, parser):
        parser.add_argument("--agency", required=True)
        parser.add_argument("--email")
        parser.add_argument("--reason", required=True)
        parser.add_argument("--operation-id", help="Retry an earlier run with its operation id.")
        parser.add_argument("--dry-run", action="store_true", help="Check and preview only.")
        parser.add_argument(
            "--complete-operation",
            help="Record the lost routing event of a recovery the agency committed.",
        )

    def handle(
        self, *args, agency, email, reason, operation_id, dry_run, complete_operation, **options
    ):
        reason = clean_reason(reason)
        if not reason or len(reason) > MAX_REASON:
            raise CommandError(MESSAGES["invalid_reason"])
        name = os.environ.get("SUDO_USER") or os.environ.get("USER") or getpass.getuser()
        name = clean_reason(name)[:38] or "unknown operator"
        label = f"recover_agency_administrator by {name}"
        if complete_operation is not None:
            if email or operation_id or dry_run:
                raise CommandError("--complete-operation takes only --agency and --reason.")
            self._complete(agency, complete_operation, reason, label)
            return
        if not email:
            raise CommandError("--email is required.")
        operation_id = operation_id or new_id()
        if not dry_run:
            self.stdout.write(
                f"Operation id {operation_id} (pass it with --operation-id to retry)."
            )
        try:
            recovery = recover_agency_administrator(
                agency_id=agency,
                email=email,
                reason=reason,
                actor=RoutingActor.operator(label),
                operation_id=operation_id,
                dry_run=dry_run,
            )
        except RecoveryRefused as exc:
            raise CommandError(MESSAGES.get(exc.args[0], exc.args[0])) from None
        except Exception:
            # No raw adapter or database text: it can hold credentials or personal data.
            raise CommandError(
                "Recovery unavailable; retry with the operation id above."
                if not dry_run
                else "Recovery check unavailable."
            ) from None
        if dry_run:
            what = (
                "create an unbound account with Crew and Administrator"
                if recovery.created
                else f"grant Administrator to account {recovery.user_id}"
            )
            self.stdout.write(f"Dry run: would {what}; nothing was written.")
            return
        what = (
            f"created unbound Administrator account {recovery.user_id}; it binds at first sign-in"
            if recovery.created
            else f"granted Administrator to account {recovery.user_id}"
        )
        if recovery.replayed:
            what = f"already done by this operation ({what})"
        self.stdout.write(self.style.SUCCESS(f"Recovery recorded: {what}."))

    def _complete(self, agency, operation_id, reason, label):
        try:
            done = complete_recovery(
                agency_id=agency, operation_id=operation_id, reason=reason, repaired_by=label
            )
        except RecoveryRefused as exc:
            raise CommandError(MESSAGES.get(exc.args[0], exc.args[0])) from None
        except Exception:
            raise CommandError("Completion unavailable; run it again.") from None
        if done.restored:
            self.stdout.write(
                self.style.SUCCESS(f"Routing record restored for account {done.user_id}.")
            )
        else:
            self.stdout.write(f"Already recorded for account {done.user_id}; nothing changed.")
