"""Record a backup-deletion receipt against a dropped agency (SPEC 14.0.0 TEN-14; issues #335,
#336).

    manage.py record_backup_deletion --receipt <file> --operator '<who>'

Run by an operator in the schema-owner role with the receipt (schema
cya.backup-deletion-receipt/2) that the backup-deletion process wrote. The receipt must name the
database, drop instant and marker of an agency whose drop is done. A partial receipt (something
uncertain, remaining or left out) is recorded too, and the 31-day check keeps alerting until a
complete one is recorded. Recording the same receipt again changes nothing; a different receipt
with the same id is refused. The receipt is read from the file only; nothing is printed from it
but its id and counts.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from cya.routing.models import BACKUP_DELETION_DAYS
from cya.routing.offboarding_jobs import RECEIPT_MAX_BYTES, ReceiptRefused, record_receipt


class Command(BaseCommand):
    help = "Record a backup-deletion receipt against a dropped agency."

    def add_arguments(self, parser):
        parser.add_argument("--receipt", required=True, help="The receipt file (JSON).")
        parser.add_argument(
            "--operator", required=True, help="Who records it (a name, never a secret)."
        )

    def handle(self, *args, receipt, operator, **options):
        operator = " ".join(operator.split())
        if not 1 <= len(operator) <= 120:
            raise CommandError("--operator is 1 to 120 characters")
        try:
            with open(receipt, "rb") as handle:
                raw = handle.read(RECEIPT_MAX_BYTES + 1)
        except OSError as error:
            raise CommandError(f"cannot read the receipt ({type(error).__name__})") from None
        try:
            row, created = record_receipt(raw, operator_label=operator)
        except ReceiptRefused as refusal:
            raise CommandError(f"receipt refused: {refusal}") from None
        state = "complete" if row.complete else "partial"
        if row.finished_at > row.drop.dropped_at + timedelta(days=BACKUP_DELETION_DAYS):
            # Recorded all the same; the 31-day check alerts (TEN-14 allows 30 days).
            state += f", late: finished more than {BACKUP_DELETION_DAYS} days after the drop"
        verb = "recorded" if created else "already recorded"
        self.stdout.write(f"receipt {row.receipt_id} {verb}: {state}, deleted={row.deleted}")
